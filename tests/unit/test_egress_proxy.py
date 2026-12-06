"""
Testes rápidos (host) do relay de saída: image/app/egress_proxy.py com o relay de
referência de image/app/egress_testkit.py ("internet falsa", sem rede externa).
"""

import asyncio
import json
import re
import threading
import time
import warnings

import pytest

import egress_proxy as ep
import egress_testkit as tk

requests = pytest.importorskip("requests")
FAKE_IP = "203.0.113.7"


# --- EGRESS_PROXY_URL -------------------------------------------------------------------

@pytest.mark.parametrize(
    "url, expected",
    [
        ("socks5://u:p@relay:1080", ("socks5", "relay", 1080, "u", "p")),
        ("socks5h://relay", ("socks5", "relay", 1080, "", "")),
        ("http://user:s%40nh%3Aa@10.0.0.5:8080", ("http", "10.0.0.5", 8080, "user", "s@nh:a")),
        ("https://relay.exemplo.com.br", ("https", "relay.exemplo.com.br", 443, "", "")),
        ("HTTP://relay", ("http", "relay", 3128, "", "")),
    ],
)
def test_parse_upstream(url, expected):
    up = ep.parse_upstream(url)
    assert (up.scheme, up.host, up.port, up.username, up.password) == expected


@pytest.mark.parametrize("url, message", [("ftp://relay:21", "não suportado"), ("socks5://:1080", "host"),
                                          ("socks5://relay:abc", "porta")])
def test_parse_upstream_invalid(url, message):
    with pytest.raises(ep.EgressError, match=message):
        ep.parse_upstream(url)


def test_password_never_in_masked_or_repr():
    up = ep.parse_upstream("socks5://rpa:segredo-123@relay:1080")
    assert "segredo-123" not in up.masked and "segredo-123" not in repr(up)
    assert up.masked == "socks5://***@relay:1080"


def test_url_file_has_priority(tmp_path, monkeypatch):
    f = tmp_path / "relay"
    f.write_text("http://a:b@do-arquivo:3128\n")
    monkeypatch.setenv("EGRESS_PROXY_URL", "socks5://da-variavel:1080")
    monkeypatch.setenv("EGRESS_PROXY_URL_FILE", str(f))
    assert ep.upstream_from_env().host == "do-arquivo"


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("EGRESS_PROXY_URL", raising=False)
    monkeypatch.delenv("EGRESS_PROXY_URL_FILE", raising=False)
    assert ep.upstream_from_env() is None


# --- configuração dos clientes ------------------------------------------------------------

def test_proxy_env_and_bypass(monkeypatch):
    monkeypatch.setenv("EGRESS_BYPASS", ".interno.com.br, 10.0.0.0/8;storage.local")
    monkeypatch.setenv("JAVA_TOOL_OPTIONS", "-Xmx512m")
    env = ep.proxy_env(3128)
    assert env["HTTPS_PROXY"] == env["http_proxy"] == "http://127.0.0.1:3128"
    assert env["NO_PROXY"] == "localhost,127.0.0.1,::1,.interno.com.br,10.0.0.0/8,storage.local"
    java = env["JAVA_TOOL_OPTIONS"]
    assert java.startswith("-Xmx512m ")
    assert "-Dhttp.nonProxyHosts=localhost|127.0.0.1|[::1]|*.interno.com.br|10.*|storage.local" in java


def test_chrome_policy_blocks_leaks(monkeypatch):
    monkeypatch.delenv("EGRESS_BYPASS", raising=False)
    policy = ep.chrome_policy(3128)
    assert policy["ProxySettings"] == {"ProxyMode": "fixed_servers", "ProxyServer": "http://127.0.0.1:3128",
                                       "ProxyBypassList": "localhost;127.0.0.1;::1"}
    assert policy["WebRtcIPHandlingPolicy"] == "disable_non_proxied_udp" and policy["QuicAllowed"] is False


def test_configure_merges_firefox_policies_and_unconfigure_restores(tmp_path):
    chrome = [tmp_path / "chrome", tmp_path / "cft"]
    firefox = tmp_path / "distribution" / "policies.json"
    firefox.parent.mkdir()
    firefox.write_text(json.dumps({"policies": {"DisableAppUpdate": True}}))
    written = ep.configure(3128, chrome, firefox)
    assert len(written) == 3
    data = json.loads(firefox.read_text())["policies"]
    assert data["DisableAppUpdate"] is True and data["Proxy"]["HTTPProxy"] == "127.0.0.1:3128"
    ep.unconfigure(chrome, firefox)
    assert not any((d / ep.CHROME_POLICY_FILE).exists() for d in chrome)
    assert json.loads(firefox.read_text()) == {"policies": {"DisableAppUpdate": True}}


# --- repassador + relay de referência ----------------------------------------------------

@pytest.fixture
def forwarder():
    """Sobe o repassador local para um relay; devolve a porta."""
    started = []

    def start(up):
        loop = asyncio.new_event_loop()
        holder = {}

        def run():
            asyncio.set_event_loop(loop)
            loop.run_until_complete(ep.serve(up, "127.0.0.1", 0, ready=lambda s: holder.update(
                port=s.sockets[0].getsockname()[1])))

        threading.Thread(target=run, daemon=True).start()
        for _ in range(100):
            if "port" in holder:
                break
            time.sleep(0.05)
        started.append(loop)
        return holder["port"]

    yield start
    for loop in started:
        loop.call_soon_threadsafe(loop.stop)


def _get(port, url, **kw):
    proxies = {"http": f"http://127.0.0.1:{port}", "https": f"http://127.0.0.1:{port}"}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return requests.get(url, proxies=proxies, timeout=10, verify=False, **kw)


@pytest.mark.parametrize("protocol", ["socks5", "http"])
def test_http_and_https_through_relay(protocol, forwarder):
    with tk.TestRelay(protocol, "rpa", "s@nh:a", fake_ip=FAKE_IP) as relay:
        port = forwarder(ep.parse_upstream(f"{protocol}://rpa:s%40nh%3Aa@127.0.0.1:{relay.port}"))
        assert _get(port, "http://plain.egress-test.invalid/ip").text == FAKE_IP
        assert _get(port, "https://tls.egress-test.invalid/json").json() == {"ip": FAKE_IP,
                                                                            "host": "tls.egress-test.invalid"}
        # o nome chega ao relay sem ser resolvido localmente
        assert relay.hosts() == ["plain.egress-test.invalid", "tls.egress-test.invalid"]
        assert relay.auth_failures == 0


@pytest.mark.parametrize("protocol, message", [("socks5", "usuário ou senha incorretos"),
                                               ("http", "usuário ou senha incorretos (407)")])
def test_wrong_password_is_reported_clearly(protocol, message, forwarder, monkeypatch):
    with tk.TestRelay(protocol, "rpa", "certa", fake_ip=FAKE_IP) as relay:
        monkeypatch.setenv("EGRESS_PROXY_URL", f"{protocol}://rpa:errada@127.0.0.1:{relay.port}")
        monkeypatch.delenv("EGRESS_PROXY_URL_FILE", raising=False)
        port = forwarder(ep.upstream_from_env())
        # verificação do boot (URL https, como o padrão): motivo explícito e sem a senha
        with pytest.raises(ep.EgressError, match=re.escape(message)) as err:
            ep.check(port, "https://check.egress-test.invalid/ip")
        assert "errada" not in str(err.value)
        # clientes: https falha no túnel; http:// simples recebe 502 explicado (SOCKS) ou o 407 do relay
        with pytest.raises(requests.exceptions.ProxyError):
            _get(port, "https://x.egress-test.invalid/ip")
        resp = _get(port, "http://x.egress-test.invalid/ip")
        if protocol == "socks5":
            assert resp.status_code == 502 and message in resp.text and "errada" not in resp.text
        else:
            assert resp.status_code == 407
        assert relay.auth_failures >= 1


def test_relay_down_returns_502(forwarder):
    port = forwarder(ep.parse_upstream("socks5://127.0.0.1:9"))
    resp = _get(port, "http://x.egress-test.invalid/")
    assert resp.status_code == 502 and "inacessível" in resp.text


def test_check_reports_ip_and_expected_mismatch(forwarder, monkeypatch):
    with tk.TestRelay("socks5", fake_ip=FAKE_IP) as relay:
        monkeypatch.setenv("EGRESS_PROXY_URL", f"socks5://127.0.0.1:{relay.port}")
        monkeypatch.delenv("EGRESS_PROXY_URL_FILE", raising=False)
        port = forwarder(ep.upstream_from_env())
        monkeypatch.delenv("EGRESS_EXPECTED_IP", raising=False)
        assert ep.check(port, "http://check.egress-test.invalid/ip") == FAKE_IP
        monkeypatch.setenv("EGRESS_EXPECTED_IP", "198.51.100.1")
        with pytest.raises(ep.EgressError, match="diferente do esperado"):
            ep.check(port, "http://check.egress-test.invalid/ip")
        assert ep.check(port, "off") == "ok"


def test_split_host_port():
    assert ep._split_host_port("exemplo.com:8443", 443) == ("exemplo.com", 8443)
    assert ep._split_host_port("[::1]:443", 80) == ("::1", 443)
    assert ep._split_host_port("exemplo.com", 443) == ("exemplo.com", 443)


# --- HTTP(S)_PROXY definidos à mão ------------------------------------------------------

RELAY_URL = "https://win11-01:SEGREDO-RELAY@relay.example.com:8080"


def test_manual_proxies_ignore_the_local_forwarder():
    env = {"HTTPS_PROXY": RELAY_URL, "HTTP_PROXY": "http://127.0.0.1:3128", "http_proxy": " ", "ALL_PROXY": ""}
    assert ep.manual_proxies(env, port=3128) == {"HTTPS_PROXY": RELAY_URL}
    assert ep.manual_proxies({"HTTP_PROXY": "http://127.0.0.1:3128/"}, port=3128) == {}


@pytest.mark.parametrize("env, expected", [
    # o caso de produção: HTTP(S)_PROXY do relay sem NO_PROXY -> Selenium mandava localhost:<porta> ao relay
    ({"HTTP_PROXY": RELAY_URL, "HTTPS_PROXY": RELAY_URL},
     {"NO_PROXY": "localhost,127.0.0.1,::1", "no_proxy": "localhost,127.0.0.1,::1"}),
    # o que já estava fica, nas duas grafias (o Selenium lê no_proxy primeiro)
    ({"https_proxy": RELAY_URL, "NO_PROXY": ".tjsp.jus.br, 10.0.0.0/8"},
     {"NO_PROXY": ".tjsp.jus.br,10.0.0.0/8,localhost,127.0.0.1,::1",
      "no_proxy": ".tjsp.jus.br,10.0.0.0/8,localhost,127.0.0.1,::1"}),
    ({"ALL_PROXY": RELAY_URL, "NO_PROXY": "localhost,127.0.0.1,::1", "no_proxy": "localhost,127.0.0.1,::1"}, {}),
    ({"NO_PROXY": "x"}, {}),  # sem proxy: nada muda
    ({}, {}),
])
def test_loopback_no_proxy(env, expected):
    assert ep.loopback_no_proxy(env) == expected


def _selenium_proxy_for(env: dict, remote: str = "http://localhost:35585"):
    """Mesma regra do selenium.webdriver.remote.client_config.ClientConfig.get_proxy_url (ProxyType.SYSTEM)."""
    from urllib import parse

    remote_add = parse.urlparse(remote)
    no_proxy = env.get("no_proxy", env.get("NO_PROXY"))
    if no_proxy:
        for entry in map(str.strip, no_proxy.split(",")):
            n_url = parse.urlparse(entry)
            if entry == "*" or (n_url.netloc and remote_add.netloc == n_url.netloc) or n_url.path in remote_add.netloc:
                return None
    return env.get("http_proxy", env.get("HTTP_PROXY"))


def test_chromedriver_connection_bypasses_the_proxy_after_the_guard():
    env = {"HTTP_PROXY": RELAY_URL, "HTTPS_PROXY": RELAY_URL}
    assert _selenium_proxy_for(env) == RELAY_URL  # o erro "localhost:35585 is on this PC's own network"
    env.update(ep.loopback_no_proxy(env))
    assert _selenium_proxy_for(env) is None
    assert _selenium_proxy_for(env, "http://127.0.0.1:9515") is None


def _manual_env(monkeypatch, **values):
    for name in (*ep.PROXY_VARS, "EGRESS_PROXY_URL", "EGRESS_PROXY_URL_FILE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize("protocol", ["http", "socks5"])
def test_check_manual_ok(protocol, monkeypatch):
    with tk.TestRelay(protocol, "rpa", "s3nh@", fake_ip=FAKE_IP) as relay:
        url = f"{protocol}://rpa:s3nh%40@127.0.0.1:{relay.port}"
        _manual_env(monkeypatch, HTTP_PROXY=url, HTTPS_PROXY=url)
        assert ep.check_manual("https://check.egress-test.invalid/ip") == f"{protocol}://***@127.0.0.1:{relay.port}"
        assert relay.hosts() == ["check.egress-test.invalid"]
        assert ep.check_manual("off") == f"{protocol}://***@127.0.0.1:{relay.port}"


def test_check_manual_reports_failures_without_the_password(monkeypatch):
    with tk.TestRelay("http", "rpa", "certa", fake_ip=FAKE_IP) as relay:
        _manual_env(monkeypatch, HTTPS_PROXY=f"http://rpa:SEGREDO-ERRADA@127.0.0.1:{relay.port}")
        with pytest.raises(ep.EgressError, match=r"HTTPS_PROXY .*usuário ou senha incorretos") as err:
            ep.check_manual("https://check.egress-test.invalid/ip")
        assert "SEGREDO" not in str(err.value)
    # relay fora do alcance do servidor (rede privada): para na partida, não no webdriver
    _manual_env(monkeypatch, HTTP_PROXY="http://rpa:SEGREDO@127.0.0.1:9")
    with pytest.raises(ep.EgressError, match="HTTP_PROXY .*inacessível") as err:
        ep.check_manual("off")
    assert "SEGREDO" not in str(err.value)
    _manual_env(monkeypatch, HTTP_PROXY="ftp://relay:21")
    with pytest.raises(ep.EgressError, match="HTTP_PROXY: esquema 'ftp' não suportado"):
        ep.check_manual("off")
    _manual_env(monkeypatch)
    assert ep.check_manual("off") == "nenhum"


def test_manual_env_cli(monkeypatch, capsys):
    _manual_env(monkeypatch, HTTPS_PROXY=RELAY_URL, http_proxy=RELAY_URL)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    assert ep.main(["manual-env", "--port", "3128"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "HTTPS_PROXY http_proxy"  # só nomes, nunca valores
    assert lines[1:] == ["export NO_PROXY=localhost,127.0.0.1,::1", "export no_proxy=localhost,127.0.0.1,::1"]
