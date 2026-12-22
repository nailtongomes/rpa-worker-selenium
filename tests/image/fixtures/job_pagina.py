"""Script de teste da página da falha. MODO: ok | seletor (padrão) | preso (segura o browser até o prazo)."""
import json
import os
import pathlib
import time

from seleniumbase import Driver

page = pathlib.Path("/tmp/formulario.html")
page.write_text("<title>Consulta de teste</title><h1>Pauta</h1><input id='numero' value='valor-digitado'>"
                "<button id='pesquisar'>Pesquisar</button>", encoding="utf-8")
mode = os.getenv("MODO", "seletor")
driver = Driver(uc=True, headless=os.getenv("USE_XVFB") != "1")
try:
    driver.get(page.as_uri())
    print(f"JOB-PAGINA {mode}", flush=True)
    with open(os.environ["WORKER_RESULT_FILE"], "w", encoding="utf-8") as fh:
        json.dump({"modo": mode}, fh)
    if mode == "preso":
        time.sleep(600)
    if mode != "ok":
        driver.find_element("id", "botao-antigo").click()
finally:
    driver.quit()
