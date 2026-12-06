#!/usr/bin/env python3
"""
HTTP(S)_PROXY definidos à mão, sem EGRESS_PROXY_URL (roda DENTRO da imagem, sem internet).

O caso de produção: o worker recebeu ``HTTP_PROXY``/``HTTPS_PROXY`` apontando para o relay de um
PC e o primeiro ``webdriver.Chrome()`` falhou com "localhost:35585 is on this PC's own network,
which is not lent": o Selenium mandava a conexão com o ChromeDriver (``http://localhost:<porta>``)
para o relay, porque o localhost não estava em ``no_proxy``. O entrypoint agora acrescenta o
loopback ao ``NO_PROXY``/``no_proxy`` e confere o proxy na partida.

O cenário do portão (scripts/test-image.sh) sobe o relay HTTP de teste do egress_testkit antes do
entrypoint: ele responde a QUALQUER host (inclusive localhost) com uma página falsa, então uma
conexão com o ChromeDriver que passasse por ele quebraria a sessão.
"""

import os
import sys

import pytest

sys.path.insert(0, "/app")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.trixie,
    pytest.mark.skipif(not os.getenv("MANUAL_PROXY_TEST"), reason="rode pelo cenário de proxy à mão do test-image.sh"),
]

FAKE_IP = os.getenv("EGRESS_EXPECTED_IP", "203.0.113.7")


def test_entrypoint_added_loopback_to_no_proxy():
    for name in ("NO_PROXY", "no_proxy"):
        entries = os.environ.get(name, "").split(",")
        assert {"localhost", "127.0.0.1", "::1"} <= set(entries), f"{name}={os.environ.get(name)!r}"


def test_selenium_does_not_send_chromedriver_traffic_to_the_proxy():
    from selenium.webdriver.remote.client_config import ClientConfig

    for remote in ("http://localhost:35585", "http://127.0.0.1:9515"):
        assert ClientConfig(remote_server_addr=remote).get_proxy_url() is None, remote


def test_chrome_webdriver_opens():
    """Sem a correção, NEW_SESSION ia para o relay e o webdriver nem abria."""
    import egress_check

    driver = egress_check._chrome(True, False)
    try:
        driver.get("data:text/html,<title>MANUAL-PROXY-OK</title>")
        assert driver.title == "MANUAL-PROXY-OK"
    finally:
        driver.quit()


def test_external_traffic_still_uses_the_manual_proxy():
    import requests

    assert requests.get("http://manual.egress-test.invalid/ip", timeout=20).text == FAKE_IP
