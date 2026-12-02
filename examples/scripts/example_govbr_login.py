#!/usr/bin/env python3
"""
Exemplo: entrar num serviço com a conta gov.br, por certificado A1 ou por CPF + senha (com o código
da verificação em duas etapas digitado por uma pessoa pelo noVNC). Guia: docs/GOVBR.md.

Com certificado A1 (sem senha do gov.br, sem código):

    docker run --rm --shm-size=2g -e USE_XVFB=1 -e USE_OPENBOX=1 \
      -e A1_PFX_URL=https://exemplo.com/a1.pfx \
      -e A1_PFX_PASSWORD_FILE=/run/secrets/a1 -v "$PWD/a1-senha.txt:/run/secrets/a1:ro" \
      -e SERVICO_URL=https://servico.example.com/ \
      -v "$PWD/example_govbr_login.py:/tmp/job.py:ro" \
      ghcr.io/nailtongomes/rpa-worker-selenium:latest python /tmp/job.py

Com CPF + senha: GOVBR_CPF e GOVBR_SENHA_FILE (arquivo, fora do docker inspect) no lugar do A1, e
USE_NOVNC=1 + HANDOFF_URL para alguém digitar o código do app gov.br quando ele for pedido.

Variáveis:
    SERVICO_URL         página do serviço que manda para o login gov.br (obrigatória)
    A1_PFX_URL / A1_PFX_PATH + A1_PFX_PASSWORD_FILE    certificado (login por certificado)
    GOVBR_CPF + GOVBR_SENHA_FILE                       login por CPF + senha
    GOVBR_LOGADO        texto da URL depois do login (padrão: sai de acesso.gov.br)

Os seletores da página de login do gov.br mudam de tempos em tempos: confira-os antes de usar em
produção. O exemplo nunca imprime a senha nem o código.
"""

import logging
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

import a1cert  # /app está no PYTHONPATH (entrypoint)
from handoff import pedir_ajuda

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("govbr")

LOGIN_HOST = "acesso.gov.br"


def logado(driver) -> bool:
    marca = os.getenv("GOVBR_LOGADO", "")
    url = driver.current_url
    return marca in url if marca else LOGIN_HOST not in (urlsplit(url).hostname or "")


def clicar_texto(driver, texto: str, espera: float = 20) -> None:
    """Clica no primeiro botão/link com o texto (o gov.br troca ids com mais frequência que textos)."""
    xpath = (f"//*[self::button or self::a][contains(translate(normalize-space(.), "
             f"'ABCDEFGHIJKLMNOPQRSTUVWXYZÇÃÁÉÍÓÚ', 'abcdefghijklmnopqrstuvwxyzçãáéíóú'), '{texto}')]")
    driver.click(xpath, by="xpath", timeout=espera)


def por_certificado(driver) -> None:
    clicar_texto(driver, "certificado digital")
    # A policy AutoSelectCertificateForUrls escolhe o certificado sozinha (sem diálogo)
    driver.sleep(5)


def por_senha(driver) -> None:
    cpf = os.environ["GOVBR_CPF"]
    senha = Path(os.environ["GOVBR_SENHA_FILE"]).read_text(encoding="utf-8").strip()
    driver.type("#accountId", cpf, timeout=20)
    driver.click("#enter-account-id")
    driver.type("#password", senha, timeout=20)
    driver.click("#submit-button")
    driver.sleep(3)
    if not logado(driver):
        # Verificação em duas etapas (código do app gov.br) ou captcha: uma pessoa resolve pelo noVNC
        if not pedir_ajuda("código da verificação em duas etapas do gov.br", concluido=lambda: logado(driver)):
            raise SystemExit("login gov.br não concluído (sem ajuda no prazo)")


def main() -> int:
    servico = os.environ["SERVICO_URL"]
    cert = None
    if os.getenv("A1_PFX_URL") or os.getenv("A1_PFX_PATH"):
        cert = a1cert.load_from_env()
        if not cert.is_valid_now:
            log.error("certificado fora da validade")
            return 1
        # Seleção automática só no login gov.br e no serviço
        servico_origem = "{0.scheme}://{0.netloc}".format(urlsplit(servico))
        a1cert.install_chrome(cert, [*a1cert.GOVBR_URL_PATTERNS, servico_origem])

    from seleniumbase import Driver

    driver = Driver(uc=True, headless=False)  # janela no Xvfb (:99), a mesma que o noVNC mostra
    try:
        driver.get(servico)
        driver.sleep(3)
        if LOGIN_HOST in (urlsplit(driver.current_url).hostname or ""):
            if cert:
                por_certificado(driver)
            else:
                por_senha(driver)
        if not logado(driver):
            log.error("ainda na página de login: confira os seletores e o certificado (python /app/a1_check.py)")
            return 1
        log.info("logado: %s", driver.title)
        # ... automação do serviço ...
        return 0
    finally:
        driver.quit()
        if cert:
            a1cert.uninstall(cert)


if __name__ == "__main__":
    sys.exit(main())
