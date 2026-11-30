"""Downloads no modo anônimo (``uc=True`` + ``incognito=True``): o problema e o contorno (roda DENTRO da imagem).

Problema conhecido (docs/DOWNLOADS.md): no modo anônimo, ``Browser.setDownloadBehavior`` não vale; o Chrome abre
"Salvar arquivo" ou perde o download. O contorno é ``liberar_downloads()``
(``Page.setDownloadBehavior``), lido do próprio guia. Ele precisa ser reaplicado depois que o UC reconecta e
depois de fechar a aba em que foi chamado.

Vermelho aqui quer dizer uma de duas coisas (a mensagem diz qual):
- "o problema sumiu": boa notícia, atualize o guia e este teste;
- "o contorno parou de funcionar": scripts que baixam no modo anônimo vão travar.
"""

import http.server
import os
import re
import subprocess
import threading
import time
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.trixie]

GUIDE = Path(__file__).resolve().parents[2] / "docs" / "DOWNLOADS.md"
PROBLEM_GONE = ("O PROBLEMA SUMIU ({what}): o download foi para a pasta. Boa notícia: confira a mudança, atualize "
                "docs/DOWNLOADS.md e ajuste tests/image/test_downloads.py.")
WORKAROUND_BROKEN = ("O CONTORNO PAROU DE FUNCIONAR ({what}): {result}. Scripts que baixam com uc=True + "
                     "incognito=True vão travar; veja docs/DOWNLOADS.md.")
SAVE_WAIT = 20  # o download que deve funcionar tem até 20 s (runner lento)
MISS_WAIT = 8  # o que não deve funcionar: a janela aparece em ~1 s; o sumiço é a espera inteira

PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj 2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj "
       b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n")
PAGE = b"""<!doctype html><html><head><meta charset="utf-8"><title>downloads</title></head><body>
<a id="pdf" href="/doc.pdf">PDF</a>
<a id="anexo" href="/anexo.pdf">PDF anexo</a>
<a id="zip" href="/arquivo.zip" download>zip</a>
<a id="aba" href="/aba.pdf" target="_blank">PDF em aba nova</a>
<button id="blob" onclick="const b = new Blob(['a;b\\n1;2'], {type: 'text/csv'});
  const a = document.createElement('a'); a.href = window.URL.createObjectURL(b); a.download = 'planilha.csv';
  document.body.appendChild(a); a.click();">CSV</button>
</body></html>"""
FILES = {  # caminho -> (corpo, Content-Type, Content-Disposition)
    "/doc.pdf": (PDF, "application/pdf", None),
    "/aba.pdf": (PDF, "application/pdf", None),
    "/direto.pdf": (PDF, "application/pdf", None),
    "/anexo.pdf": (PDF, "application/pdf", 'attachment; filename="anexo.pdf"'),
    "/arquivo.zip": (b"PK\x05\x06" + b"\0" * 18, "application/zip", None),
}


def _snippet():
    """``liberar_downloads`` exatamente como está no guia (o que os scripts copiam)."""
    blocks = re.findall(r"```python\n(.*?)```", GUIDE.read_text(encoding="utf-8"), re.DOTALL)
    code = next(b for b in blocks if "def liberar_downloads" in b)
    namespace = {}
    exec(compile(code, str(GUIDE), "exec"), namespace)  # noqa: S102 - código do próprio repositório
    return namespace["liberar_downloads"]


liberar_downloads = _snippet()


@pytest.fixture(scope="module")
def site():
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body, ctype, disposition = FILES.get(self.path.split("?")[0], (PAGE, "text/html; charset=utf-8", None))
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            if disposition:
                self.send_header("Content-Disposition", disposition)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()


def _windows() -> dict:
    """Janelas visíveis de todos os Xvfb vivos (o "Salvar arquivo" do GTK aparece como uma nova)."""
    found = {}
    for sock in Path("/tmp/.X11-unix").glob("X*"):
        env = {**os.environ, "DISPLAY": ":" + sock.name[1:]}
        ids = subprocess.run(["xdotool", "search", "--onlyvisible", "--name", "."], capture_output=True, text=True,
                             env=env, timeout=10).stdout.split()
        for wid in ids:
            found[(env["DISPLAY"], wid)] = subprocess.run(["xdotool", "getwindowname", wid], capture_output=True,
                                                          text=True, env=env, timeout=10).stdout.strip()
    return found


def _download(driver, folder: Path, action, name: str, wait: float) -> str:
    """Faz o download e diz o que aconteceu: "pasta", "janela 'Salvar arquivo'" ou "sumiu"."""
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        old.unlink()
    original, handles = driver.current_window_handle, set(driver.window_handles)
    before = _windows()
    action()
    result, deadline = "sumiu", time.monotonic() + wait
    while time.monotonic() < deadline:
        if (folder / name).exists():
            result = "pasta"
            break
        new = sorted({title for key, title in _windows().items() if key not in before})
        if new:
            result = f"janela {new!r}"
            break
        time.sleep(0.5)
    for handle in driver.window_handles:  # aba nova do PDF: fecha e volta
        if handle not in handles:
            driver.switch_to.window(handle)
            driver.close()
    driver.switch_to.window(original)
    return result


def _click(driver, selector):
    return lambda: driver.find_element("css selector", selector).click()


def _driver(headless: bool):
    from seleniumbase import Driver

    return Driver(uc=True, incognito=True, external_pdf=True, headless2=headless)


MODES = [pytest.param(False, id="com_tela", marks=pytest.mark.requires_display), pytest.param(True, id="headless2")]


@pytest.mark.parametrize("headless", MODES)
def test_problema_browser_setdownloadbehavior_nao_vale_no_anonimo(site, tmp_path, headless):
    """O comando de sempre não leva o download para a pasta no modo anônimo (janela ou sumiço)."""
    driver = _driver(headless)
    try:
        driver.get(site)
        driver.execute_cdp_cmd("Browser.setDownloadBehavior",
                               {"behavior": "allow", "downloadPath": str(tmp_path), "eventsEnabled": True})
        result = _download(driver, tmp_path, _click(driver, "#pdf"), "doc.pdf", MISS_WAIT)
    finally:
        driver.quit()
    assert result != "pasta", PROBLEM_GONE.format(what="Browser.setDownloadBehavior com uc+incognito")


@pytest.mark.parametrize("headless", MODES)
def test_contorno_baixa_tudo_na_pasta(site, tmp_path, headless):
    """``liberar_downloads()`` leva todo tipo de download para a pasta, inclusive a aba nova."""
    driver = _driver(headless)
    results = {}
    try:
        driver.get(site)
        liberar_downloads(driver, tmp_path)
        cases = {
            "link para PDF": (_click(driver, "#pdf"), "doc.pdf"),
            "PDF com Content-Disposition: attachment": (_click(driver, "#anexo"), "anexo.pdf"),
            "link com download": (_click(driver, "#zip"), "arquivo.zip"),
            "blob do JavaScript": (_click(driver, "#blob"), "planilha.csv"),
            "PDF em aba nova": (_click(driver, "#aba"), "aba.pdf"),
            "driver.get() no arquivo": (lambda: driver.get(site + "direto.pdf"), "direto.pdf"),
        }
        for what, (action, name) in cases.items():
            results[what] = _download(driver, tmp_path, action, name, SAVE_WAIT)
            if driver.current_url != site:
                driver.get(site)
    finally:
        driver.quit()
    broken = {what: result for what, result in results.items() if result != "pasta"}
    assert not broken, WORKAROUND_BROKEN.format(what=", ".join(broken), result=broken)


def _reconnect(driver, site, folder):
    driver.uc_open_with_reconnect(site, 1)


def _disconnect_connect(driver, site, folder):
    driver.disconnect()  # o que uc_click/uc_gui_* fazem por baixo
    time.sleep(1)
    driver.connect()


def _close_the_tab_where_it_was_applied(driver, site, folder):
    driver.execute_script("window.open(arguments[0], '_blank')", site)
    time.sleep(1)
    driver.switch_to.window(driver.window_handles[-1])
    liberar_downloads(driver, folder)
    driver.close()
    driver.switch_to.window(driver.window_handles[0])


@pytest.mark.requires_display
@pytest.mark.parametrize("label, event", [
    pytest.param("uc_open_with_reconnect", _reconnect, id="uc_open_with_reconnect"),
    pytest.param("disconnect()/connect() (uc_click, uc_gui_*)", _disconnect_connect, id="disconnect_connect"),
    pytest.param("fechar a aba em que foi chamado", _close_the_tab_where_it_was_applied, id="fechar_aba"),
])
def test_contorno_precisa_ser_reaplicado(site, tmp_path, label, event):
    """Depois do evento, chamar de novo funciona; sem chamar de novo, volta o problema (por último: a janela fica)."""
    driver = _driver(False)
    try:
        driver.get(site)
        liberar_downloads(driver, tmp_path)
        event(driver, site, tmp_path)
        liberar_downloads(driver, tmp_path)
        again = _download(driver, tmp_path, _click(driver, "#pdf"), "doc.pdf", SAVE_WAIT)
        event(driver, site, tmp_path)
        without = _download(driver, tmp_path, _click(driver, "#pdf"), "doc.pdf", MISS_WAIT)
    finally:
        driver.quit()
    assert again == "pasta", WORKAROUND_BROKEN.format(what=f"reaplicado depois de {label}", result=again)
    assert without != "pasta", PROBLEM_GONE.format(what=f"configuração mantida depois de {label}, sem reaplicar")
