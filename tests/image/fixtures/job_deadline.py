"""Script de teste do prazo e da parada graciosa (cenários do portão).

Imprime o que o worker conta da execução (worker_time.py). Com JOB_MODE=longo, trabalha até receber o
SIGTERM e então "salva o progresso" conferindo se o display ainda está de pé.
"""
import os
import signal
import subprocess
import sys
import time

from worker_time import execucao_id, inicio, iteracao, prazo, restante

deadline, left = prazo(), restante()
print(f"JOB-DEADLINE iteracao={iteracao()} id={execucao_id()} inicio={int(inicio() or 0)} "
      f"prazo={int(deadline) if deadline else ''} restante={int(left) if left is not None else ''}", flush=True)
if os.getenv("JOB_MODE") != "longo":
    sys.exit(0)


def on_term(*_):
    tela = subprocess.run(["xdpyinfo", "-display", os.environ.get("DISPLAY", ":99")],
                          capture_output=True).returncode == 0
    print(f"JOB-GRACEFUL salvando progresso, tela={'ok' if tela else 'caiu'}", flush=True)
    time.sleep(2)
    print("JOB-GRACEFUL salvo", flush=True)
    sys.exit(0)


signal.signal(signal.SIGTERM, on_term)
print("JOB-LONGO trabalhando", flush=True)
while True:
    time.sleep(0.2)
