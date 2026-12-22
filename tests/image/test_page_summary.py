"""Página da falha em texto (/app/page_summary.py + /app/hooks): cada script roda como o worker roda (hook no
PYTHONPATH, WORKER_PAGE_FILE) e o exit code, a saída e o quit() continuam os do script."""

import functools
import http.server
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures"
APP = "/app"
START = {
    "selenium": """
from selenium import webdriver
o = webdriver.ChromeOptions()
for a in ("--headless=new", "--no-sandbox"): o.add_argument(a)
driver = webdriver.Chrome(options=o)
""",
    "uc": "from seleniumbase import Driver\ndriver = Driver(uc=True, headless=True)\n",
    "sb": "from seleniumbase import Driver\ndriver = Driver(headless=True)\n",
    "firefox": """
from selenium import webdriver
o = webdriver.FirefoxOptions(); o.add_argument("-headless")
driver = webdriver.Firefox(options=o)
""",
}


@pytest.fixture(scope="module")
def site():
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):  # noqa: N802
            if self.path.startswith("/devagar"):
                time.sleep(20)
            super().do_GET()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(FIXTURES)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def run(tmp_path, code, timeout=60, **env):
    script = tmp_path / "tarefa.py"
    script.write_text(code, encoding="utf-8")
    page = tmp_path / "pagina.json"
    page.unlink(missing_ok=True)
    # saída em arquivo: um chromedriver deixado vivo seguraria um pipe aberto
    out, err = tmp_path / "saida.txt", tmp_path / "erros.txt"
    with out.open("w") as stdout, err.open("w") as stderr:
        done = subprocess.run([sys.executable, str(script)], stdout=stdout, stderr=stderr, timeout=timeout,
                              cwd=tmp_path, env={**os.environ, "PYTHONPATH": f"{APP}/hooks:{APP}",
                                                 "WORKER_PAGE_FILE": str(page), **env})
    result = SimpleNamespace(returncode=done.returncode, stdout=out.read_text(encoding="utf-8"),
                             stderr=err.read_text(encoding="utf-8"))
    return result, json.loads(page.read_text(encoding="utf-8")) if page.exists() else None


@pytest.mark.parametrize("mode", ["selenium", "uc", "sb", "firefox"])
def test_failure_with_quit_in_finally(tmp_path, site, mode):
    result, data = run(tmp_path, START[mode] + f"""
try:
    driver.get("{site}/formulario.html")
    __import__("time").sleep(1)  # o fetch da página responder 404
    driver.find_element("id", "botao-que-mudou").click()
finally:
    driver.quit()
""", API_TOKEN="Sessão expirada")
    assert result.returncode == 1 and "NoSuchElementException" in result.stderr
    assert data["erro"]["tipo"] == "NoSuchElementException"
    assert data["erro"]["arquivo"].endswith("tarefa.py") and data["erro"]["linha"]
    assert "Stacktrace" not in data["erro"]["mensagem"]
    page = data["paginas"][-1]
    assert page["titulo"] == "Consulta de teste" and page["url"].endswith("/formulario.html")
    assert "Consulta processual" in page["texto"]
    raw = json.dumps(data, ensure_ascii=False)
    assert "valor-digitado" not in raw and "abc123" not in raw and "xyz" not in raw
    assert "Sessão expirada" not in raw, "segredo do ambiente mascarado"
    assert any("Entre novamente" in m for m in page["mensagens"])
    items = {e["seletor"]: e for e in page["elementos"]}
    assert items["#usuario"]["texto"] == "CPF" and items["#usuario"]["preenchido"] is True
    assert items['input[id="fPP:numeroProcesso:numero"]']["preenchido"] is False
    assert items['select[name="orgao"]']["opcoes"] == ["1ª Vara", "2ª Vara"]
    assert items["#entrar"]["desabilitado"] is True and items["#escondido"]["oculto"] is True
    assert items["#rodape"]["coberto_por"] == "#aviso-cookies"
    assert items["#assinar"]["frame"] == "#ngFrame"
    assert items["#no-shadow"]["shadow"] == "#host"
    if mode != "firefox":
        assert any("nao-existe.json" in m for m in page["erros_do_console"]), page.get("erros_do_console")


def test_selectors_find_the_element(tmp_path, site):
    """Os seletores do resumo servem no find_element."""
    result, _ = run(tmp_path, START["selenium"] + f"""
from page_summary import resumo
driver.get("{site}/formulario.html")
for item in resumo(driver)["elementos"]:
    if "frame" not in item and "shadow" not in item:
        assert len(driver.find_elements("css selector", item["seletor"])) == 1, item
print("CONFERIDO")
driver.quit()
""")
    assert "CONFERIDO" in result.stdout, result.stderr


def test_caught_error_and_no_quit(tmp_path, site):
    result, data = run(tmp_path, START["selenium"] + f"""
import sys
driver.get("{site}/formulario.html")
try:
    driver.find_element("id", "x")
except Exception:
    print("tratei")
driver.quit()
sys.exit(3)
""")
    assert result.returncode == 3 and "erro" not in data
    assert data["paginas"][-1]["titulo"] == "Consulta de teste"

    result, data = run(tmp_path, START["uc"] + f"""
driver.get("{site}/formulario.html")
raise RuntimeError("quebrou")
""")
    assert result.returncode == 1
    assert data["erro"]["mensagem"] == "quebrou" and data["paginas"][-1]["titulo"] == "Consulta de teste"


def test_sb_context_manager(tmp_path, site):
    result, data = run(tmp_path, f"""
from seleniumbase import SB
with SB(uc=True, headless=True) as sb:
    sb.open("{site}/formulario.html")
    raise ValueError("no meio")
""")
    assert result.returncode == 1
    assert data["paginas"][-1]["titulo"] == "Consulta de teste" and data["erro"]["tipo"] == "ValueError"


def test_open_alert_is_reported(tmp_path, site):
    _, data = run(tmp_path, START["selenium"] + f"""
driver.get("{site}/formulario.html")
driver.execute_script("setTimeout(() => alert('Certificado não selecionado'), 0)")
import time; time.sleep(1)
driver.quit()
""")
    page = data["paginas"][-1]
    assert "alerta aberto" in page["observacao"] and page["titulo"] == "Consulta de teste"


@pytest.mark.parametrize("state", [
    'driver.execute_script("setTimeout(() => { while (true) {} }, 700)")',
    'driver.execute_script("location.href = \'/devagar\'")',
])
def test_stuck_page_does_not_hold_the_script(tmp_path, site, state):
    result, data = run(tmp_path, START["selenium"] + f"""
import time
from page_summary import before_quit
driver.get("{site}/formulario.html")
{state}
time.sleep(2)
began = time.monotonic()
before_quit(driver)
print("RESUMO", time.monotonic() - began)
import os; os._exit(5)
""")
    assert result.returncode == 5, result.stderr
    assert float(result.stdout.split("RESUMO")[1]) < 5
    assert data["paginas"][-1]["url"]
    subprocess.run(["pkill", "-9", "-f", "chromedriver|/opt/chrome/chrome"], check=False)


def test_script_without_browser(tmp_path):
    result, data = run(tmp_path, "import json\nprint('ok')\n")
    assert (result.returncode, result.stdout, data) == (0, "ok\n", None)
    result, data = run(tmp_path, "def f():\n    raise KeyError('numero')\nf()\n")
    assert result.returncode == 1 and data["paginas"] == [] and data["erro"]["linha"] == 2


def test_browser_left_open_is_read_at_the_end(tmp_path, site):
    """Prazo esgotado: o script morre no SIGKILL e o entrypoint lê o Chrome que ficou."""
    script = tmp_path / "preso.py"
    script.write_text(START["uc"] + f"driver.get('{site}/formulario.html')\nprint('PRONTO', flush=True)\n"
                      "import time; time.sleep(120)\n", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True, cwd=tmp_path)
    try:
        while "PRONTO" not in proc.stdout.readline():
            assert proc.poll() is None
        proc.kill()
        kept = subprocess.run([sys.executable, f"{APP}/page_summary.py", "keep", "--to", str(tmp_path / "falhas"),
                               "--stamp", "agora"], capture_output=True, text=True, timeout=60)
        assert "📄 Página da falha" in kept.stdout, kept.stderr
        assert "Consulta de teste" not in kept.stdout, "o título não vai para o log"
        data = json.loads((tmp_path / "falhas/agora/pagina.json").read_text(encoding="utf-8"))
        assert data["paginas"][0]["titulo"] == "Consulta de teste"
    finally:
        proc.kill()
        subprocess.run(["pkill", "-9", "-f", "uc_driver|chromedriver|/opt/chrome/chrome"], check=False)
