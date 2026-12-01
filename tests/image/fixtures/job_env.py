"""Script de teste das variáveis por JSON, do retorno e da máscara de segredos (cenário env_json do portão).

Mostra de onde vieram as variáveis, usa (e imprime) um segredo, grava o retorno em WORKER_RESULT_FILE e
sai com JOB_EXIT (padrão 0).
"""
import json
import os
import sys

from worker_time import prazo

secret = os.getenv("CLIENTE_SENHA", "")
print(f"JOB-ENV xvfb={os.getenv('USE_XVFB')} lote={os.getenv('LOTE')} nota={os.getenv('NOTA', '').replace(chr(10), '|')} "
      f"prazo={'sim' if prazo() else 'nao'} json_no_ambiente={'sim' if os.getenv('WORKER_ENV_JSON') else 'nao'}",
      flush=True)
print(f"JOB-ENV entrando no portal com a senha {secret}", flush=True)
with open(os.environ["WORKER_RESULT_FILE"], "w", encoding="utf-8") as fh:
    json.dump({"processos": 3, "lote": os.getenv("LOTE"), "obs": f"senha usada: {secret}"}, fh)
sys.exit(int(os.getenv("JOB_EXIT", "0")))
