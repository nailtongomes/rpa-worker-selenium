"""Script sintético do teste de carga: imita um robô de tribunal dentro da imagem.

Abre o browser (Chrome UC ou Firefox, com tela no Xvfb), carrega uma página pesada
(tabela grande, ordenação, filtro no clique) e espera um tempo aleatório entre os passos,
como quem aguarda o sistema do tribunal. Também segura memória no Python, como os scripts
reais que importam pandas e guardam dados.

Cada passo imprime uma linha `LOAD_STEP {json}` com a duração; o `scripts/load-test.py`
junta essas linhas de todos os containers para ver quanto o passo fica mais lento quando
há mais containers na mesma máquina.

Variáveis (o load-test.py define por perfil):
    LOAD_BASE         URL da pasta com page.html (servida pelo host)
    LOAD_PROFILE      nome do perfil (só para o relatório)
    LOAD_BROWSER      chrome | firefox
    LOAD_DURATION     segundos de trabalho (padrão 360)
    LOAD_ROWS         linhas da tabela: o peso de cada passo (padrão 3000)
    LOAD_WAIT_MEAN    espera média entre passos, em segundos (padrão 4)
    LOAD_BALLAST_MB   memória extra segurada pelo script (padrão 150)
"""
import json
import os
import random
import sys
import time

import numpy  # noqa: F401  (peso de import típico dos scripts reais)
import pandas  # noqa: F401

PROFILE = os.getenv("LOAD_PROFILE", "?")


def report(kind: str, secs: float, **extra) -> None:
    """Uma linha por evento, lida pelo scripts/load-test.py."""
    data = {"perfil": PROFILE, "tipo": kind, "s": round(secs, 3), **extra}
    print("LOAD_STEP " + json.dumps(data), flush=True)


def start_browser(kind: str):
    """Chrome no modo UC (como os robôs de tribunal) ou Firefox, os dois com tela (Xvfb :99)."""
    if kind == "chrome":
        from seleniumbase import Driver

        return Driver(uc=True, headed=True)
    from selenium import webdriver

    opts = webdriver.FirefoxOptions()
    opts.binary_location = "/opt/firefox/firefox"
    opts.add_argument("--width=1366")
    opts.add_argument("--height=768")
    return webdriver.Firefox(options=opts)


def step(driver, base: str, rows: int, seed: int) -> None:
    """Um passo: abre a tela, espera montar, filtra e lê o resultado."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as ec
    from selenium.webdriver.support.ui import WebDriverWait

    driver.get(f"{base}/page.html?rows={rows}&seed={seed}")
    wait = WebDriverWait(driver, 120)
    wait.until(ec.presence_of_element_located((By.ID, "pronto")))
    driver.find_element(By.ID, "filtrar").click()
    wait.until(ec.presence_of_element_located((By.CSS_SELECTOR, "#estado[data-filtro]")))
    cells = driver.find_elements(By.CSS_SELECTOR, "td.urgente")
    if not cells:
        raise RuntimeError("filtro sem resultado")


def main() -> int:
    base = os.environ["LOAD_BASE"].rstrip("/")
    kind = os.getenv("LOAD_BROWSER", "chrome")
    duration = float(os.getenv("LOAD_DURATION", "360"))
    rows = int(os.getenv("LOAD_ROWS", "3000"))
    wait_mean = float(os.getenv("LOAD_WAIT_MEAN", "4"))
    ballast = bytearray(int(os.getenv("LOAD_BALLAST_MB", "150")) * 1024 * 1024)
    for i in range(0, len(ballast), 4096):  # páginas tocadas: memória de verdade, não só reservada
        ballast[i] = 1
    rng = random.Random(os.getenv("WORKER_ID", "0"))

    t0 = time.monotonic()
    try:
        driver = start_browser(kind)
    except Exception as exc:  # noqa: BLE001
        report("erro", time.monotonic() - t0, etapa="browser", erro=type(exc).__name__, msg=str(exc)[:200])
        return 1
    report("browser", time.monotonic() - t0, browser=kind)

    errors = steps = 0
    end = time.monotonic() + duration
    try:
        while time.monotonic() < end:
            t = time.monotonic()
            try:
                step(driver, base, rows, rng.randrange(1, 10**6))
                steps += 1
                report("passo", time.monotonic() - t)
            except Exception as exc:  # noqa: BLE001
                errors += 1
                report("erro", time.monotonic() - t, etapa="passo", erro=type(exc).__name__, msg=str(exc)[:200])
                if errors >= 3:
                    break
            # espera pelo "tribunal": exponencial, sem passar de 4x a média
            time.sleep(min(rng.expovariate(1 / wait_mean), 4 * wait_mean) if wait_mean > 0 else 0)
    finally:
        t = time.monotonic()
        try:
            driver.quit()
        except Exception:  # noqa: BLE001
            pass
        report("fim", time.monotonic() - t, passos=steps, erros=errors, ballast=len(ballast) // 2**20)
    return 1 if errors >= 3 or steps == 0 else 0


if __name__ == "__main__":
    sys.exit(main())
