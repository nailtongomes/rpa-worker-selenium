#!/usr/bin/env python3
"""Ajuda humana pelo noVNC: 2FA, captcha difícil ou qualquer desafio que a automação não resolve.

Desligado sem ``HANDOFF_URL`` (ou ``HANDOFF_URL_FILE``): ``pedir_ajuda`` devolve False na hora.

No script::

    from handoff import pedir_ajuda, exigir_ajuda

    ok = pedir_ajuda("2FA do gov.br", concluido=lambda: "painel" in driver.current_url)
    exigir_ajuda("captcha do e-SAJ")          # sem ajuda no prazo: sai com HANDOFF_EXIT_CODE

Pela linha de comando (sem ``concluido``: só o botão ou o arquivo)::

    python /app/handoff.py "2FA do gov.br" --prazo 600 && echo concluído

O que acontece:

1. POST JSON em ``HANDOFF_URL`` (evento ``ajuda_pedida``) com o motivo, o container, o prazo e o
   link do noVNC (``HANDOFF_VNC_URL``). O campo ``text`` já vem pronto para Slack, Google Chat,
   Mattermost e Rocket.Chat; n8n/Make recebem o JSON inteiro.
2. Uma janela com os botões "Concluí" e "Não consigo" aparece no display que o VNC mostra.
3. Espera até: ``concluido()`` dar verdadeiro (o script confere a página), o botão "Concluí", o
   arquivo ``HANDOFF_DONE_FILE`` (``docker exec <container> touch /app/tmp/ajuda-concluida``),
   o botão "Não consigo" ou o prazo (``HANDOFF_TIMEOUT``, padrão 600 s).
4. Novo POST com o desfecho (``ajuda_concluida``, ``ajuda_recusada`` ou ``ajuda_expirada``).

O browser precisa estar no display do VNC: ``Driver(uc=True)`` ou ``SB(uc=True, headed=True)``.
``SB(uc=True)`` sem ``headed=True`` abre um Xvfb próprio, que o VNC não mostra (fica um aviso no log).

A URL nunca aparece no log (só esquema e host) e, com o relay de saída configurado, nada sai direto.
Com ``WORKER_STATUS=1``, o status.json fica em ``fase=aguardando_ajuda`` durante a espera.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import worker_events as we  # noqa: E402

DEFAULT_TIMEOUT = 600
DEFAULT_EXIT_CODE = 69  # EX_UNAVAILABLE; não colide com 124/137 (timeout) nem com o 75 usual de "sem trabalho"
DEFAULT_DONE_FILE = "/app/tmp/ajuda-concluida"
POST_TIMEOUT = 10
BUTTON_DONE, BUTTON_GIVE_UP = 10, 11
TITLE = "Ajuda para o worker"


def _int_env(name: str, default: int, minimum: int = 1, maximum: int = 10 ** 7) -> int:
    try:
        value = int(os.getenv(name, ""))
    except ValueError:
        return default
    return value if minimum <= value <= maximum else default


def exit_code() -> int:
    """HANDOFF_EXIT_CODE (1-255, fora 124/137) ou 69."""
    code = _int_env("HANDOFF_EXIT_CODE", DEFAULT_EXIT_CODE, 1, 255)
    return DEFAULT_EXIT_CODE if code in (124, 137) else code


def vnc_display() -> str:
    """O display que o VNC mostra: o DISPLAY com que o container começou.

    O ``os.environ`` do script não serve: o SeleniumBase troca o DISPLAY ao abrir um Xvfb próprio.
    """
    if os.getenv("HANDOFF_DISPLAY"):
        return os.environ["HANDOFF_DISPLAY"]
    try:
        for item in Path("/proc/1/environ").read_bytes().split(b"\0"):
            if item.startswith(b"DISPLAY="):
                return item.split(b"=", 1)[1].decode() or ":99"
    except OSError:
        pass
    return ":99"


def _send(url: str, payload: dict) -> bool:
    import requests  # noqa: PLC0415 - só quando está ligado

    problem = ""
    for attempt in range(3):
        try:
            response = requests.post(url, json=payload, timeout=POST_TIMEOUT)
            if response.status_code < 400:
                return True
            problem = f"HTTP {response.status_code}"
        except requests.RequestException as exc:
            problem = we.hide_text(exc, url)
        if attempt < 2:
            time.sleep(1)
    we.say(f"⚠️  HANDOFF_URL: não foi possível avisar ({we.hide_url(url)}): {problem}")
    return False


def _button(display: str, text: str) -> Optional[subprocess.Popen]:
    """Janela com "Concluí" / "Não consigo" (xmessage) no display do VNC; None se não der."""
    try:
        return subprocess.Popen(
            # international: texto pelo locale (pt_BR.UTF-8); sem isso os acentos saem quebrados
            ["xmessage", "-center", "-xrm", "*international: true", "-title", TITLE, "-default", "Concluí",
             "-buttons", f"Concluí:{BUTTON_DONE},Não consigo:{BUTTON_GIVE_UP}", text],
            env={**os.environ, "DISPLAY": display},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError:
        return None


def _status(updates: list) -> None:
    if os.getenv("WORKER_STATUS") != "1":
        return
    try:
        we.write_status(we.apply_updates(we.read_status(), updates))
    except OSError:
        pass


def _checked(concluido: Optional[Callable[[], bool]]) -> bool:
    if concluido is None:
        return False
    try:
        return bool(concluido())
    except Exception:  # noqa: BLE001 - a página pode estar no meio de uma navegação
        return False


def pedir_ajuda(motivo: str, concluido: Optional[Callable[[], bool]] = None,
                prazo: Optional[float] = None, intervalo: float = 2.0) -> bool:
    """Avisa ``HANDOFF_URL`` e espera alguém resolver pelo noVNC.

    Devolve True quando ``concluido()`` dá verdadeiro, alguém clica em "Concluí" ou cria
    ``HANDOFF_DONE_FILE``; False no prazo, em "Não consigo" ou sem ``HANDOFF_URL`` (desligado).
    Nunca levanta exceção por falha de aviso ou de janela.
    """
    url = we.secret_url("HANDOFF_URL")
    if not url:
        we.say(f"ℹ️  Ajuda humana desligada (HANDOFF_URL não definido): {motivo}")
        return False
    if we.egress_blocked():
        we.say("⚠️  HANDOFF_URL: relay de saída ainda não ligado, o aviso não sai direto")
        return False
    if prazo is None:
        prazo = _int_env("HANDOFF_TIMEOUT", DEFAULT_TIMEOUT)
    prazo = max(float(prazo), 1.0)
    done_file = Path(os.getenv("HANDOFF_DONE_FILE", DEFAULT_DONE_FILE))
    done_file.unlink(missing_ok=True)

    display = vnc_display()
    browser_display = os.getenv("DISPLAY", "")
    if browser_display and we.display_number(browser_display) != we.display_number(display):
        we.say(f"⚠️  O browser deste script está no display {browser_display}, que o VNC ({display}) não "
               "mostra: use SB(..., headed=True) ou Driver(uc=True)")

    vnc_url = os.getenv("HANDOFF_VNC_URL", "")
    started = time.monotonic()
    deadline_at = dt.datetime.now().astimezone() + dt.timedelta(seconds=prazo)
    base = {
        "motivo": motivo,
        "container": socket.gethostname(),
        "worker_id": os.getenv("WORKER_ID", ""),
        "script": we.script_name(),
        "imagem": we.image_revision(),
        "vnc_url": vnc_url,
        "prazo_s": int(prazo),
        "ate": deadline_at.isoformat(timespec="seconds"),
    }
    who = base["worker_id"] or base["container"]
    where = f" Abra {vnc_url} e" if vnc_url else " Pelo VNC,"
    text = (f"🙋 O worker {who} precisa de ajuda: {motivo}.{where} resolva e clique em \"Concluí\" "
            f"até {deadline_at:%H:%M}.")
    we.say(f"🙋 Pedindo ajuda humana: {motivo} (prazo {int(prazo)} s, aviso para {we.hide_url(url)})")
    _send(url, {"evento": "ajuda_pedida", "text": text, **base})
    _status(["fase=aguardando_ajuda", f"ajuda.motivo={motivo}", f"ajuda.ate={base['ate']}"])

    window = _button(display, f"{motivo}\n\nResolva no browser e clique em \"Concluí\".")
    outcome, how = "expirada", "prazo"
    try:
        while time.monotonic() - started < prazo:
            if _checked(concluido):
                outcome, how = "concluida", "script"
                break
            if done_file.exists():
                outcome, how = "concluida", "arquivo"
                break
            if window is not None and window.poll() is not None:
                if window.returncode == BUTTON_DONE:
                    outcome, how = "concluida", "botao"
                    break
                if window.returncode == BUTTON_GIVE_UP:
                    outcome, how = "recusada", "botao"
                    break
                window = None  # sem display/xmessage: segue com o script e o arquivo
            time.sleep(max(intervalo, 0.2))
    finally:
        if window is not None and window.poll() is None:
            window.terminate()
        done_file.unlink(missing_ok=True)

    elapsed = round(time.monotonic() - started, 1)
    labels = {"concluida": "✅ Ajuda concluída", "recusada": "🙅 Ajuda recusada", "expirada": "⌛ Ajuda não veio"}
    we.say(f"{labels[outcome]} ({how}, {elapsed} s): {motivo}")
    end_text = {"concluida": f"✅ Worker {who}: {motivo} resolvido em {elapsed:.0f} s.",
                "recusada": f"🙅 Worker {who}: {motivo} marcado como \"Não consigo\".",
                "expirada": f"⌛ Worker {who}: ninguém resolveu {motivo} no prazo."}[outcome]
    _send(url, {"evento": f"ajuda_{outcome}", "text": end_text, "como": how, "duracao_s": elapsed, **base})
    _status(["fase=executando", "~ajuda"])
    return outcome == "concluida"


def exigir_ajuda(motivo: str, concluido: Optional[Callable[[], bool]] = None,
                 prazo: Optional[float] = None) -> None:
    """Como ``pedir_ajuda``, mas sai do script com ``HANDOFF_EXIT_CODE`` (padrão 69) sem ajuda."""
    if not pedir_ajuda(motivo, concluido, prazo):
        sys.exit(exit_code())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("motivo", help="o que a pessoa precisa resolver (vai no aviso e na janela)")
    parser.add_argument("--prazo", type=float, default=None, help="segundos (padrão HANDOFF_TIMEOUT ou 600)")
    args = parser.parse_args(argv)
    return 0 if pedir_ajuda(args.motivo, prazo=args.prazo) else exit_code()


if __name__ == "__main__":
    sys.exit(main())
