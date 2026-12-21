#!/usr/bin/env python3
"""Eventos do worker para quem acompanha de fora (todos opcionais, desligados por padrão).

Chamado pelo entrypoint; nunca muda o exit code do worker (falhas viram aviso no log).

    status  /app/logs/status.json (WORKER_STATUS=1): fase, iteração, última execução, contadores,
            tempo de partida dos serviços
    ping    sinal de vida por execução (PING_URL ou PING_URL_FILE), no formato do healthchecks.io:
            <url>/start antes, <url>/<exit code> depois (0 = ok). Com {evento}, {status} ou
            {exit_code} na URL, ela vira um modelo (Uptime Kuma, Cronitor...)
    screens telas do Xvfb para a falha (SCREENSHOT_ON_FAIL=1): ``watch`` guarda as últimas durante a
            execução; ``keep`` tira a última e move tudo para /app/logs/falhas/<data>/. Além do
            DISPLAY do worker, pega os outros Xvfb vivos (o SB(uc=True) headful sem headed=True abre
            um próprio, ex. :1003): esses viram tela-<data>-d1003.jpg
    post    fim do container (LOG_POST_URL ou LOG_POST_URL_FILE): POST com as últimas
            LOG_POST_LINES linhas do log, exit code, duração e resumo de recursos; com
            LOG_POST_FULL=1 (ou telas da falha) vira multipart com worker.txt e as telas

A URL (com token no caminho ou na query) nunca aparece no log: só esquema e host, e com o relay de saída configurado nada sai direto.

Segredos: o que sai do container (POST e ``status.json``) passa por ``mask``: valores de variáveis com
nome de segredo (``*PASSWORD*``, ``*SENHA*``, ``*TOKEN*``, ``*SECRET*``, ``*_KEY``...), das URLs com
token (``SCRIPT_URL``, ``PING_URL``...; viram esquema e host), dos ``<NOME>_FILE`` dessas variáveis e das
listadas em ``WORKER_MASK_VARS`` viram ``***``. Valores com menos de 4 caracteres ficam como estão.

``causa`` diz o exit code em palavras (status, ping e POST); ``retorno`` é o JSON que o script gravou em
``WORKER_RESULT_FILE`` (status e POST).
"""

import argparse
import datetime as dt
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from urllib.parse import urlsplit  # noqa: E402

from script_downloader import get_filename_from_url  # noqa: E402

STATUS_FILE = Path(os.getenv("WORKER_STATUS_FILE", "/app/logs/status.json"))
WORKER_LOG = Path(os.getenv("WORKER_LOG", "/app/logs/worker.log"))
FAILURES_DIR = Path("/app/logs/falhas")
IMAGE_INFO = Path("/app/image_info.json")
FULL_LOG_MAX = 20 * 1024 * 1024  # anexo worker.txt: no máximo os últimos 20 MB
PING_TIMEOUT = 10
WATCH_FRAMES = 3  # telas guardadas durante a execução (as mais recentes, por display)
X11_SOCKETS = Path("/tmp/.X11-unix")
MAX_EXTRA_DISPLAYS = 3  # outros Xvfb capturados além do DISPLAY do worker
RESULT_MAX = 64 * 1024  # retorno do script (WORKER_RESULT_FILE)
SECRET_NAME = re.compile(r"PASSWORD|PASSWD|SENHA|TOKEN|SECRET|SEGREDO|APIKEY|API_KEY|PRIVATE_KEY|CREDENTIAL|"
                         r"_KEY$|^KEY$|_PASS$|_PWD$")
# URLs que costumam levar token: no texto viram esquema e host (CHROME_PROFILE_URL é pública, por decisão)
SECRET_URLS = ("SCRIPT_URL", "HELPER_URLS", "LOG_POST_URL", "PING_URL", "HANDOFF_URL", "EGRESS_PROXY_URL",
               "WORKER_ENV_URL")
MASK_MIN = 4


def _timestamp() -> str:
    return time.strftime("[%Y-%m-%d %H:%M:%S]")


def say(message: str) -> None:
    print(f"{_timestamp()} {message}", flush=True)


def now_iso(offset: float = 0) -> str:
    moment = dt.datetime.now().astimezone() + dt.timedelta(seconds=offset)
    return moment.isoformat(timespec="seconds")


def hide_url(url: str) -> str:
    """Só esquema e host: em ping e webhook o segredo costuma ficar no caminho
    (UUID do healthchecks.io, token do Uptime Kuma, id do webhook do n8n)."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or "?"
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return "***"
    return f"{parts.scheme}://{host}{port}/***"


def hide_text(text: str, url: str) -> str:
    """Mensagem de erro sem a URL: inteira, só o caminho (urllib3) ou userinfo."""
    text = str(text)
    try:
        parts = urlsplit(url)
    except ValueError:
        parts = None
    if parts:
        tail = parts.path + (f"?{parts.query}" if parts.query else "")
        for secret in (url, tail, parts.path, parts.query, parts.netloc.rpartition("@")[0]):
            if secret and secret != "/":
                text = text.replace(secret, "/***" if secret in (tail, parts.path) else "***")
    return re.sub(r"https?://[^\s'\"<>]+", lambda m: hide_url(m.group(0)), text)


# --- segredos --------------------------------------------------------------------

def _file_secret(path: str) -> str:
    try:
        with open(path, "rb") as fh:
            return fh.read(4096).decode("utf-8", errors="ignore").strip()
    except OSError:
        return ""


def secret_values(environ=None) -> list:
    """[(valor, troca)] dos segredos do ambiente, do mais longo para o mais curto."""
    environ = os.environ if environ is None else environ
    extra = set(re.split(r"[\s,;]+", environ.get("WORKER_MASK_VARS", "").strip())) - {""}
    found = {}

    def add(value: str, url: bool) -> None:
        value = value.strip()
        if len(value) < MASK_MIN:
            return
        if url:
            for part in re.split(r"\s*,\s*", value) if "," in value else [value]:
                if len(part) >= MASK_MIN:
                    found[part] = hide_url(part) if re.match(r"^[a-z][a-z0-9+.-]*://", part, re.I) else "***"
        else:
            found[value] = "***"

    for name, value in environ.items():
        base = name[:-5] if name.endswith("_FILE") else name
        is_url = base in SECRET_URLS
        if not (is_url or base in extra or SECRET_NAME.search(base)):
            continue
        if name.endswith("_FILE"):
            add(_file_secret(value), is_url)
        else:
            add(value, is_url)
    return sorted(found.items(), key=lambda item: len(item[0]), reverse=True)


def mask(obj, secrets: Optional[list] = None):
    """Texto (ou dict/list com textos) sem os valores dos segredos."""
    secrets = secret_values() if secrets is None else secrets
    if not secrets:
        return obj
    if isinstance(obj, str):
        for value, replacement in secrets:
            if value in obj:
                obj = obj.replace(value, replacement)
        return obj
    if isinstance(obj, dict):
        return {mask(k, secrets) if isinstance(k, str) else k: mask(v, secrets) for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask(v, secrets) for v in obj]
    return obj


# --- causa e retorno ---------------------------------------------------------------

def handoff_exit_code() -> int:
    try:
        code = int(os.getenv("HANDOFF_EXIT_CODE", ""))
    except ValueError:
        return 69
    return code if 1 <= code <= 255 and code not in (124, 137) else 69


def causa(exit_code: Optional[int], stopped: bool = False, idle: bool = False) -> str:
    """O exit code em palavras, para painéis que não conhecem os códigos da imagem."""
    if stopped:
        return "parado"  # docker stop (SIGTERM)
    if idle:
        return "sem_trabalho"  # WORKER_IDLE_EXIT_CODE
    if exit_code is None:
        return "desconhecida"
    if exit_code == 0:
        return "ok"
    if exit_code == 124:
        return "tempo_esgotado"  # SIGTERM no prazo (WORKER_TIMEOUT / WORKER_DEADLINE_ENFORCE)
    if exit_code == 137:
        return "morto"  # SIGKILL: memória (OOM) ou não saiu depois do SIGTERM do prazo
    if exit_code == 78:
        return "config_invalida"  # WORKER_ENV_* inválido (ou o script, EX_CONFIG)
    if exit_code == handoff_exit_code():
        return "ajuda_humana"  # handoff.exigir_ajuda() sem ajuda no prazo
    if 128 < exit_code <= 128 + 64:
        return f"sinal_{exit_code - 128}"
    return "falha"


def read_result(path: Optional[str] = None):
    """O JSON de WORKER_RESULT_FILE (None sem arquivo; texto explicando quando é inválido)."""
    path = path or os.getenv("WORKER_RESULT_FILE", "")
    if not path:
        return None
    try:
        with open(path, "rb") as fh:
            data = fh.read(RESULT_MAX + 1)
    except OSError:
        return None
    if len(data) > RESULT_MAX:
        return f"inválido: maior que {RESULT_MAX // 1024} KB"
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "inválido: não é JSON"


def secret_url(name: str) -> Optional[str]:
    """<NAME>_FILE (preferido: não aparece no docker inspect) ou <NAME>; None se desligado."""
    url_file = os.getenv(f"{name}_FILE", "")
    if url_file:
        try:
            return Path(url_file).read_text(encoding="utf-8").strip() or None
        except OSError as exc:
            say(f"⚠️  não foi possível ler {name}_FILE ({url_file}): {exc.strerror}")
            return None
    return os.getenv(name, "").strip() or None


def egress_blocked() -> bool:
    """Relay configurado mas ainda não ligado (o container parou antes): não sai direto."""
    configured = os.getenv("EGRESS_PROXY_URL") or os.getenv("EGRESS_PROXY_URL_FILE")
    ready = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy")
    return bool(configured) and not ready


def script_name() -> str:
    url = os.getenv("SCRIPT_URL", "")
    if not url:
        return ""
    try:
        return get_filename_from_url(url)
    except Exception:  # noqa: BLE001 - só identificação
        return ""


def image_revision() -> dict:
    try:
        info = json.loads(IMAGE_INFO.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: info[k] for k in ("tag", "revisao", "criada_em", "arquitetura") if k in info}


# --- status -------------------------------------------------------------------

def parse_value(raw: str):
    """``@now`` = agora; ``@in:N`` = daqui a N s; ``@at:EPOCH`` = esse instante; ``@causa:RC[:idle]`` =
    causa do exit code; ``@json:ARQ`` = conteúdo do JSON (retorno do script); números viram números;
    o resto, texto."""
    if raw == "@now":
        return now_iso()
    if raw.startswith("@causa:"):
        code, _, idle = raw[7:].partition(":")
        return causa(int(code) if re.fullmatch(r"-?\d+", code) else None, idle=idle == "idle")
    if raw.startswith("@json:"):
        return read_result(raw[6:])
    if raw.startswith("@at:"):
        try:
            return dt.datetime.fromtimestamp(float(raw[4:])).astimezone().isoformat(timespec="seconds")
        except (ValueError, OverflowError, OSError):
            return raw
    if raw.startswith("@in:"):
        try:
            return now_iso(float(raw[4:]))
        except ValueError:
            return raw
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    if re.fullmatch(r"-?\d+\.\d+", raw):
        return float(raw)
    return raw


def apply_updates(status: dict, updates: list) -> dict:
    """``a.b=valor`` grava, ``+a.b`` soma 1, ``~a`` apaga. Mudar ``fase`` atualiza ``desde``."""
    for item in updates:
        if item.startswith("+") or item.startswith("~"):
            key, value = item[1:], None
        elif "=" in item:
            key, raw = item.split("=", 1)
            value = parse_value(raw)
        else:
            continue
        *parents, leaf = key.split(".")
        node = status
        for part in parents:
            child = node.get(part)
            if not isinstance(child, dict):
                child = node[part] = {}
            node = child
        if item.startswith("+"):
            node[leaf] = int(node.get(leaf) or 0) + 1
        elif item.startswith("~"):
            node.pop(leaf, None)
        else:
            if key == "fase" and status.get("fase") != value:
                status["desde"] = now_iso()
            node[leaf] = value
    status["atualizado_em"] = now_iso()
    return status


def read_status(path: Optional[Path] = None) -> dict:
    path = path or STATUS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_status(status: dict, path: Optional[Path] = None) -> None:
    """Troca atômica: quem lê nunca vê o arquivo pela metade."""
    path = path or STATUS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(mask(status), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def cmd_status(args) -> int:
    if args.init:
        status = {"container": socket.gethostname(), "imagem": image_revision(),
                  "script": script_name(), "iniciado_em": now_iso(),
                  "contadores": {"ok": 0, "falha": 0, "tempo_esgotado": 0, "sem_trabalho": 0}}
    else:
        status = read_status()
    write_status(apply_updates(status, args.updates))
    return 0


# --- ping ---------------------------------------------------------------------

def ping_url(base: str, event: str, exit_code: Optional[int], run_id: str = "", reason: str = "") -> str:
    """healthchecks.io: <url>/start e <url>/<exit code>; com {evento}/{status}/{exit_code}, modelo.

    ``{run_id}`` vira o WORKER_RUN_ID da execução (ex.: ``?rid={run_id}`` no healthchecks.io junta o
    início e o fim de cada execução) e ``{causa}`` a causa do fim (``ok``, ``tempo_esgotado``...; vazio
    no início). A query fica no fim, depois do /start ou /<exit code>.
    """
    base = base.replace("{run_id}", run_id).replace("{causa}", reason)
    if any(f"{{{key}}}" in base for key in ("evento", "status", "exit_code")):
        status = "down" if event == "fail" else "up"
        return (base.replace("{evento}", event).replace("{status}", status)
                .replace("{exit_code}", "" if exit_code is None else str(exit_code)))
    path, sep, query = base.partition("?")
    path = path.rstrip("/")
    path = f"{path}/start" if event == "start" else f"{path}/{exit_code if exit_code is not None else 0}"
    return f"{path}{sep}{query}"


def cmd_ping(args) -> int:
    base = secret_url("PING_URL")
    if not base:
        return 0
    if egress_blocked():
        say("⚠️  PING_URL: relay de saída ainda não ligado, o ping não sai direto")
        return 0
    import requests  # noqa: PLC0415 - só quando há ping

    exit_code = args.exit_code
    event = "start" if args.event == "start" else ("ok" if exit_code == 0 else "fail")
    reason = "" if args.event == "start" else causa(exit_code, idle=args.idle)
    url = ping_url(base, event, exit_code, os.getenv("WORKER_RUN_ID", ""), reason)
    try:
        response = requests.get(url, timeout=PING_TIMEOUT)
        if response.status_code >= 400:
            say(f"⚠️  PING_URL respondeu HTTP {response.status_code} ({hide_url(url)})")
    except requests.RequestException as exc:
        say(f"⚠️  PING_URL falhou: {hide_text(exc, url)}")
    return 0


# --- telas --------------------------------------------------------------------

def grab_screen(target: Path, display: str) -> bool:
    """Tela inteira do Xvfb em JPEG (Pillow; ``import`` do ImageMagick se o Pillow não tiver X11)."""
    try:
        from PIL import ImageGrab  # noqa: PLC0415

        ImageGrab.grab(xdisplay=display).convert("RGB").save(target, "JPEG", quality=85)
        return True
    except Exception:  # noqa: BLE001 - tenta o ImageMagick
        pass
    if shutil.which("import"):
        result = subprocess.run(["import", "-display", display, "-window", "root", "-quality", "85",
                                 str(target)], capture_output=True, timeout=30, check=False)
        return result.returncode == 0 and target.exists()
    return False


def display_number(display: str) -> str:
    """':99' / ':99.0' / 'localhost:99' -> '99'."""
    return display.rpartition(":")[2].split(".")[0]


def extra_displays(primary: str, sockets: Optional[Path] = None) -> list:
    """Outros Xvfb vivos além do DISPLAY do worker, pelos sockets em /tmp/.X11-unix.

    O SeleniumBase em ``SB(uc=True)`` headful (sem ``headed=True``) abre um Xvfb próprio e põe o
    browser lá: sem isso, a tela da falha mostraria o display do worker vazio. Socket velho (Xvfb
    que já saiu) só faz a captura falhar, sem tela.
    """
    try:
        found = sorted((sockets or X11_SOCKETS).glob("X*"))
    except OSError:
        return []
    own = display_number(primary)
    numbers = [p.name[1:] for p in found if p.name[1:].isdigit() and p.name[1:] != own]
    return [f":{n}" for n in sorted(numbers, key=int)][:MAX_EXTRA_DISPLAYS]


def grab_all(directory: Path, primary: str, suffix: str = "") -> int:
    """Uma tela de cada display (o do worker e os extras); devolve quantas saíram."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    saved = 0
    for display in [primary] + extra_displays(primary):
        tag = "" if display == primary else f"-d{display_number(display)}"
        if grab_screen(directory / f"tela-{stamp}{tag}{suffix}.jpg", display):
            saved += 1
    return saved


def frames(directory: Path) -> list:
    return sorted(directory.glob("tela-*.jpg"))


def frame_display(frame: Path) -> str:
    """'' para o display do worker; o número para os outros (tela-<data>-d1003.jpg)."""
    match = re.search(r"-d(\d+)(?:-fim)?\.jpg$", frame.name)
    return match.group(1) if match else ""


def prune_frames(directory: Path, keep: int = WATCH_FRAMES) -> None:
    """Só as ``keep`` telas mais recentes de cada display."""
    by_display: dict = {}
    for frame in frames(directory):
        by_display.setdefault(frame_display(frame), []).append(frame)
    for group in by_display.values():
        for old in group[:-keep]:
            old.unlink(missing_ok=True)


def cmd_screens_watch(args) -> int:
    """Durante a execução: uma tela a cada ``--interval`` s, só as últimas WATCH_FRAMES ficam."""
    directory = Path(args.dir)
    directory.mkdir(parents=True, exist_ok=True)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    while True:
        grab_all(directory, args.display)
        prune_frames(directory)
        time.sleep(args.interval)


def cmd_screens_keep(args) -> int:
    """Falhou: tira a última tela e guarda as da execução em /app/logs/falhas/<data>/."""
    directory = Path(args.dir)
    directory.mkdir(parents=True, exist_ok=True)
    grab_all(directory, args.display, "-fim")
    saved = frames(directory)
    if not saved:
        say("⚠️  SCREENSHOT_ON_FAIL: não foi possível capturar a tela")
        return 0
    dest = Path(args.to) / (args.stamp or time.strftime("%Y%m%d-%H%M%S"))
    dest.mkdir(parents=True, exist_ok=True)
    for frame in saved:
        shutil.move(str(frame), dest / frame.name)
    shutil.rmtree(directory, ignore_errors=True)
    old_dirs = sorted(p for p in Path(args.to).iterdir() if p.is_dir())
    for old in old_dirs[:-max(args.keep, 1)]:
        shutil.rmtree(old, ignore_errors=True)
    say(f"📸 Tela da falha: {dest} ({len(saved)} imagem(ns))")
    return 0


# --- post ---------------------------------------------------------------------

def tail_lines(path: Path, count: int) -> list:
    """Últimas ``count`` linhas sem ler o arquivo inteiro."""
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            block, data = 64 * 1024, b""
            while size > 0 and data.count(b"\n") <= count:
                step = min(block, size)
                size -= step
                fh.seek(size)
                data = fh.read(step) + data
    except OSError:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[-count:]


def last_resource_summary(path: Path) -> Optional[dict]:
    summary = None
    for line in tail_lines(path, 5000):
        if line.startswith("RESOURCE_SUMMARY "):
            try:
                summary = json.loads(line.split(" ", 1)[1])
            except ValueError:
                pass
    return summary


def failure_screens(started_at: float) -> list:
    """Telas da última falha desta execução do container (nenhuma de execuções anteriores)."""
    if not FAILURES_DIR.is_dir():
        return []
    dirs = sorted(p for p in FAILURES_DIR.iterdir() if p.is_dir() and p.stat().st_mtime >= started_at)
    # a pasta pode ter só o pagina.json (PAGE_ON_FAIL), que nunca vai no POST
    return next((found for found in map(frames, reversed(dirs)) if found), [])


def int_env(name: str, default: int, minimum: int = 1) -> int:
    try:
        value = int(os.getenv(name, ""))
    except ValueError:
        return default
    return value if value >= minimum else default


def build_report(exit_code: int, stopped: bool, mode: str, started_at: float, lines: int) -> dict:
    ended = time.time()
    tail = tail_lines(WORKER_LOG, lines)
    if stopped:
        reason = "parado"
    else:
        reason = "concluido" if exit_code == 0 else "falha"
    report = {
        "evento": "fim_do_container",
        "container": socket.gethostname(),
        "worker_id": os.getenv("WORKER_ID", ""),
        "imagem": image_revision(),
        "modo": mode,
        "script": script_name(),
        "exit_code": exit_code,
        "motivo": reason,
        "causa": causa(exit_code, stopped=stopped),
        "execucao_id": os.getenv("WORKER_RUN_ID", ""),
        "iteracao": int(os.environ["WORKER_ITERATION"]) if os.getenv("WORKER_ITERATION", "").isdigit() else None,
        "inicio": dt.datetime.fromtimestamp(started_at).astimezone().isoformat(timespec="seconds"),
        "fim": dt.datetime.fromtimestamp(ended).astimezone().isoformat(timespec="seconds"),
        "duracao_s": round(max(ended - started_at, 0), 1),
        "recursos": last_resource_summary(WORKER_LOG),
        "linhas": len(tail),
        "log": "\n".join(tail),
    }
    result = read_result()
    if result is not None:
        report["retorno"] = result
    if os.getenv("WORKER_STATUS") == "1":
        report["status"] = read_status()
    return mask(report)


def full_log() -> bytes:
    try:
        with WORKER_LOG.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(size - FULL_LOG_MAX, 0))
            data = fh.read()
    except OSError:
        return b""
    secrets = secret_values()
    if not secrets:
        return data
    return mask(data.decode("utf-8", errors="replace"), secrets).encode("utf-8")


def cmd_post(args) -> int:
    url = secret_url("LOG_POST_URL")
    if not url:
        return 0
    if egress_blocked():
        say("⚠️  LOG_POST_URL: relay de saída ainda não ligado, o log não sai direto")
        return 0
    import requests  # noqa: PLC0415

    time.sleep(0.3)  # o tee termina de gravar as últimas linhas
    deadline = time.monotonic() + max(args.timeout, 1)
    report = build_report(args.exit_code, args.stopped, args.mode, args.started_at,
                          int_env("LOG_POST_LINES", 100))
    files = {}
    if os.getenv("LOG_POST_FULL") == "1":
        files["log"] = ("worker.txt", full_log(), "text/plain; charset=utf-8")
    screens = failure_screens(args.started_at) if os.getenv("SCREENSHOT_ON_FAIL") == "1" else []
    for i, frame in enumerate(screens, 1):
        files[f"tela_{i}"] = (frame.name, frame.read_bytes(), "image/jpeg")
    if screens:
        report["telas"] = [frame.name for frame in screens]

    extras = []
    if "log" in files:
        extras.append("worker.txt")
    if screens:
        extras.append(f"{len(screens)} tela(s)")
    what = f"{report['linhas']} linhas" + (" + " + " + ".join(extras) if extras else "")

    attempt = 0
    while True:
        attempt += 1
        remaining = deadline - time.monotonic()
        try:
            if files:
                response = requests.post(url, data={"dados": json.dumps(report, ensure_ascii=False)},
                                         files=files, timeout=max(remaining, 1))
            else:
                response = requests.post(url, json=report, timeout=max(remaining, 1))
            if response.status_code < 400:
                say(f"📤 Log enviado para {hide_url(url)} (HTTP {response.status_code}, {what})")
                return 0
            problem = f"HTTP {response.status_code}"
        except requests.RequestException as exc:
            problem = hide_text(exc, url)
        if attempt >= 3 or deadline - time.monotonic() < 2:
            say(f"⚠️  Não foi possível enviar o log para {hide_url(url)}: {problem}")
            return 0
        time.sleep(1)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("status", help="atualiza /app/logs/status.json")
    p.add_argument("--init", action="store_true", help="começa um arquivo novo")
    p.add_argument("updates", nargs="*", help="chave.sub=valor, +contador, ~chave")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("ping", help="sinal de vida (PING_URL)")
    p.add_argument("event", choices=["start", "end"])
    p.add_argument("--exit-code", type=int, default=None)
    p.add_argument("--idle", action="store_true", help="o script não tinha trabalho (WORKER_IDLE_EXIT_CODE)")
    p.set_defaults(func=cmd_ping)

    p = sub.add_parser("screens", help="telas do Xvfb para a falha")
    p.add_argument("action", choices=["watch", "keep"])
    p.add_argument("--dir", default="/app/tmp/telas")
    p.add_argument("--to", default=str(FAILURES_DIR))
    p.add_argument("--display", default=os.getenv("DISPLAY", ":99"))
    p.add_argument("--interval", type=float, default=10)
    p.add_argument("--keep", type=int, default=20)
    p.add_argument("--stamp", default="", help="nome da pasta da falha (padrão: a hora)")
    p.set_defaults(func=lambda a: cmd_screens_watch(a) if a.action == "watch" else cmd_screens_keep(a))

    p = sub.add_parser("post", help="envia o log no fim do container (LOG_POST_URL)")
    p.add_argument("--exit-code", type=int, required=True)
    p.add_argument("--stopped", action="store_true", help="parado por sinal (docker stop)")
    p.add_argument("--mode", default="")
    p.add_argument("--started-at", type=float, default=time.time())
    p.add_argument("--timeout", type=float, default=8)
    p.set_defaults(func=cmd_post)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:  # noqa: BLE001 - observabilidade nunca derruba o worker
        say(f"⚠️  worker_events {args.command}: {exc}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
