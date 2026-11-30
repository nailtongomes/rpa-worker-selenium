#!/usr/bin/env python3
"""
Serviços iniciados pelo entrypoint (roda DENTRO da imagem).

Cada teste só roda quando o serviço foi pedido via variável de ambiente
(USE_XVFB, USE_OPENBOX, USE_PJEOFFICE, USE_VNC, USE_NOVNC, USE_SCREEN_RECORDING);
caso contrário é pulado. scripts/test-image.sh liga todos os da imagem publicada.
"""

import os
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.trixie]

DISPLAY = os.getenv("DISPLAY", ":99")


def _enabled(var: str) -> bool:
    return os.getenv(var, "0") == "1"


def _needs(var: str):
    return pytest.mark.skipif(not _enabled(var), reason=f"{var}!=1")


def _wait_process(pattern: str, timeout: float = 20) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if subprocess.run(["pgrep", "-f", pattern], capture_output=True).returncode == 0:
            return True
        time.sleep(0.5)
    return False


def _wait_port(port: int, timeout: float = 20) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket() as s:
            s.settimeout(1)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.5)
    return False


@_needs("USE_XVFB")
def test_xvfb_display_accessible():
    assert _wait_process("Xvfb"), "Xvfb não está rodando"
    result = subprocess.run(["xdpyinfo", "-display", DISPLAY], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    width, height = os.getenv("SCREEN_WIDTH", "1600"), os.getenv("SCREEN_HEIGHT", "900")
    assert f"{width}x{height}" in result.stdout, "resolução do Xvfb diferente de SCREEN_WIDTHxSCREEN_HEIGHT"


@_needs("USE_OPENBOX")
def test_openbox_running():
    assert _wait_process("openbox"), "OpenBox não está rodando"


@_needs("USE_PJEOFFICE")
@pytest.mark.skipif(not os.getenv("PJEOFFICE_JAVA_XMX"), reason="PJEOFFICE_JAVA_XMX não definido")
def test_pjeoffice_java_uses_configured_xmx():
    """PJEOFFICE_JAVA_XMX troca só o -Xmx do launcher (o teste de assinatura abaixo roda com ele)."""
    xmx = os.environ["PJEOFFICE_JAVA_XMX"]
    deadline = time.time() + 30
    args = ""
    while time.time() < deadline and "pjeoffice-pro.jar" not in args:
        args = subprocess.run(["pgrep", "-af", "pjeoffice-pro.jar"], capture_output=True, text=True).stdout
        time.sleep(0.5)
    assert f"-Xmx{xmx}" in args and "-Xmx2048m" not in args, args


@_needs("USE_PJEOFFICE")
def test_pjeoffice_running():
    assert _wait_process("pjeoffice", timeout=30), "PJeOffice não está rodando"


@_needs("USE_PJEOFFICE")
@_needs("USE_XVFB")
def test_pjeoffice_signs_from_its_test_page(tmp_path):
    """Processo vivo não basta: o Chrome clica em "Testar" na página local do PJeOffice
    (127.0.0.1:8800), o PJeOffice pede a senha, assina com o A1 de teste e devolve os dados."""
    import sys

    sys.path.insert(0, "/app")
    import a1_testkit
    import pjeoffice_check

    assert pjeoffice_check.responding() or _wait_port(8800, timeout=30), "PJeOffice não escuta em 8800"
    pki = a1_testkit.make_test_pki(tmp_path / "pki", "Senha-PJe-1")
    result = pjeoffice_check.signature_test(pki["pfx"], pki["password"])
    assert result["cpf"] == "12345678909" and "FULANO" in result["titular"], result
    assert result["janelas_de_senha"] >= 1
    # o teste devolve o PJeOffice como estava: rodando e sem o A1 de teste na configuração
    assert pjeoffice_check.running_pids() and pjeoffice_check.responding()
    assert str(pki["pfx"]) not in pjeoffice_check.config_file().read_text(encoding="utf-8")

    with pytest.raises(pjeoffice_check.PJeOfficeError, match="recusou a senha"):
        pjeoffice_check.signature_test(pki["pfx"], "senha-errada")


@_needs("USE_VNC")
def test_vnc_listening():
    port = int(os.getenv("VNC_PORT", "5900"))
    assert _wait_process("x11vnc"), "x11vnc não está rodando"
    assert _wait_port(port), f"VNC não escuta na porta {port}"


@_needs("USE_NOVNC")
def test_novnc_serves_web_client():
    port = int(os.getenv("NOVNC_PORT", "6080"))
    assert _wait_port(port), f"noVNC não escuta na porta {port}"
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/vnc.html", timeout=10) as resp:
        assert resp.status == 200
        assert b"noVNC" in resp.read()


@_needs("USE_SCREEN_RECORDING")
def test_screen_recording_writes_file():
    assert _wait_process("ffmpeg"), "FFmpeg não está gravando"
    recordings = Path(os.getenv("RECORDING_DIR", "/app/recordings"))
    deadline = time.time() + 20
    while time.time() < deadline:
        files = [f for f in recordings.glob("*.mp4") if f.stat().st_size > 0]
        if files:
            return
        time.sleep(1)
    pytest.fail(f"nenhum .mp4 com conteúdo em {recordings}")


@_needs("USE_XVFB")
def test_pyautogui_sees_the_screen(tmp_path):
    """pyautogui.screenshot()/locateOnScreen() (clique por imagem) precisam do scrot + XDG_SESSION_TYPE=x11."""
    code = (
        "import pyautogui, sys\n"
        "shot = pyautogui.screenshot()\n"
        "print(shot.size)\n"
        "shot.crop((0, 0, 40, 40)).save(sys.argv[1])\n"
        "print(pyautogui.locateOnScreen(sys.argv[1]))\n"
    )
    result = subprocess.run(["python", "-c", code, str(tmp_path / "canto.png")], capture_output=True,
                            text=True, timeout=60)
    assert result.returncode == 0, result.stderr[-1500:]
    width, height = os.getenv("SCREEN_WIDTH", "1600"), os.getenv("SCREEN_HEIGHT", "900")
    assert result.stdout.splitlines()[0] == f"({width}, {height})", result.stdout
    assert "left=" in result.stdout, result.stdout


@_needs("USE_XVFB")
def test_failure_screens_include_the_seleniumbase_display(tmp_path):
    """SB(uc=True) headful sem headed=True abre um Xvfb próprio: a tela da falha precisa pegá-lo."""
    page = tmp_path / "pagina.html"
    page.write_text("<body style='background:#1565c0;color:#fff;font:64px sans-serif'>TELA-DO-SB</body>")
    code = (
        "import os, sys, time\n"
        "from seleniumbase import SB\n"
        "with SB(uc=True) as sb:\n"
        "    sb.open(sys.argv[1])\n"
        "    print('DISPLAY', os.environ['DISPLAY'], flush=True)\n"
        "    time.sleep(25)\n"
    )
    sb = subprocess.Popen(["python", "-c", code, page.as_uri()], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, cwd=tmp_path)
    try:
        line = ""
        deadline = time.time() + 90
        while time.time() < deadline and not line.startswith("DISPLAY"):
            line = sb.stdout.readline()
            if not line and sb.poll() is not None:
                break
        assert line.startswith("DISPLAY"), f"SB não abriu: {line}"
        sb_display = line.split()[1]
        assert sb_display != DISPLAY, "o SB passou a usar o display do worker: este teste perdeu o sentido"
        time.sleep(2)
        to = tmp_path / "falhas"
        result = subprocess.run(["python", "/app/worker_events.py", "screens", "keep", "--dir",
                                 str(tmp_path / "telas"), "--to", str(to), "--display", DISPLAY],
                                capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
        (saved,) = list(to.iterdir())
        number = sb_display.rpartition(":")[2]
        shot = saved / next(p.name for p in saved.iterdir() if p.name.endswith(f"-d{number}-fim.jpg"))
        from PIL import Image  # noqa: PLC0415

        colors = Image.open(shot).convert("RGB").getcolors(1 << 20)
        blue = sum(n for n, (r, g, b) in colors if b > 150 and r < 60)
        assert blue > 50_000, f"a tela {shot.name} não mostra a página do SB ({blue} px azuis)"
    finally:
        sb.kill()
        sb.wait(timeout=30)


@_needs("USE_XVFB")
def test_handoff_window_and_notice(tmp_path):
    """/app/handoff.py: aviso no HANDOFF_URL, janela no display do VNC, "Concluí" pelo teclado."""
    import json  # noqa: PLC0415
    import threading  # noqa: PLC0415
    from http.server import BaseHTTPRequestHandler, HTTPServer  # noqa: PLC0415

    got = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - API do http.server
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {**os.environ, "HANDOFF_URL": f"http://127.0.0.1:{server.server_port}/hook/SEGREDO",
           "HANDOFF_VNC_URL": "https://vnc.example.com/vnc.html", "HANDOFF_DONE_FILE": str(tmp_path / "ok")}
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        env.pop(name, None)
    helper = subprocess.Popen(["python", "/app/handoff.py", "2FA de teste", "--prazo", "60"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        window = ""
        deadline = time.time() + 30
        while time.time() < deadline and not window:
            found = subprocess.run(["xdotool", "search", "--name", "Ajuda para o worker"], capture_output=True,
                                   text=True, env={**os.environ, "DISPLAY": DISPLAY})
            window = found.stdout.split()[-1] if found.stdout.split() else ""
            time.sleep(0.5)
        assert window, "a janela de ajuda não apareceu no display do VNC"
        time.sleep(1)
        x11 = {**os.environ, "DISPLAY": DISPLAY}
        subprocess.run(["xdotool", "windowactivate", "--sync", window], env=x11, capture_output=True, timeout=10)
        subprocess.run(["xdotool", "key", "Return"], env=x11, check=True, timeout=10)  # "Concluí" é o padrão
        out, _ = helper.communicate(timeout=30)
    finally:
        if helper.poll() is None:
            helper.kill()
        server.shutdown()
    assert helper.returncode == 0, out
    assert [g["evento"] for g in got] == ["ajuda_pedida", "ajuda_concluida"], got
    assert got[0]["motivo"] == "2FA de teste" and "https://vnc.example.com/vnc.html" in got[0]["text"]
    assert got[1]["como"] == "botao"
    assert "SEGREDO" not in out and "✅ Ajuda concluída (botao" in out, out
