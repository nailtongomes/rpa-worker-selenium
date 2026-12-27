"""Script de teste da autorrecuperação: diz se a tela e os serviços que dependem dela respondem e, na primeira
iteração, mata o Xvfb. O loop precisa subir tudo de novo antes da próxima."""
import os
import subprocess


def alive(*command):
    return "ok" if subprocess.run(command, capture_output=True).returncode == 0 else "MORTO"


iteration = os.environ.get("WORKER_ITERATION")
print(f"JOB-DISPLAY {iteration} tela={alive('xdpyinfo', '-display', os.environ['DISPLAY'])}",
      f"openbox={alive('pgrep', '-x', 'openbox')} vnc={alive('pgrep', '-x', 'x11vnc')}",
      f"novnc={alive('curl', '-s', '--noproxy', '*', '-m', '5', '-o', '/dev/null', 'http://127.0.0.1:6080/')}",
      f"pjeoffice={alive('curl', '-s', '--noproxy', '*', '-m', '5', '-o', '/dev/null', 'http://127.0.0.1:8800/')}",
      f"senha={'VNC_PASSWORD' in os.environ or 'VNC_PASSWORD_KEPT' in os.environ}", flush=True)
if iteration == "1":
    subprocess.run(["pkill", "-KILL", "-x", "Xvfb"])
