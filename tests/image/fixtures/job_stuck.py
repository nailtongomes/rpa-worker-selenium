"""Script de teste do loop: abre um Chrome comum, um UC e um Chrome esquecido fora do grupo de processos, e depois
trava ignorando o SIGTERM. O entrypoint precisa matá-lo com SIGKILL (WORKER_KILL_AFTER), fechar os browsers e apagar
os perfis temporários deles antes da próxima iteração."""
import signal
import subprocess
import time

signal.signal(signal.SIGTERM, lambda *_: print("JOB-STUCK ignorando SIGTERM", flush=True))
subprocess.Popen(
    ["/opt/chrome/chrome", "--headless=new", "--no-sandbox", "--disable-gpu",
     "--user-data-dir=/tmp/.org.chromium.Chromium.job-stuck", "about:blank"],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
)

from selenium import webdriver  # noqa: E402
from seleniumbase import Driver  # noqa: E402

options = webdriver.ChromeOptions()
options.add_argument("--headless=new")
options.add_argument("--no-sandbox")
common = webdriver.Chrome(options=options)
uc = Driver(uc=True, headless=False)
print("JOB-STUCK travado", flush=True)
while True:
    time.sleep(0.5)
