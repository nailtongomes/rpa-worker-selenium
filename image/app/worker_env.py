#!/usr/bin/env python3
"""Variáveis de ambiente vindas de um JSON (opcional; nada muda sem as variáveis abaixo).

Útil quando quem sobe o container gera as variáveis de cada execução: em vez de dezenas de ``-e``,
um JSON só.

    WORKER_ENV_JSON      o JSON na própria variável (ou o JSON em base64, para fugir das aspas)
    WORKER_ENV_FILE      um arquivo com o JSON (montado no container)
    WORKER_ENV_URL       baixado na partida, depois do relay de saída (WORKER_ENV_URL_FILE: a URL
                         num arquivo, fora do ``docker inspect``)
    WORKER_ENV_MODE      ``preencher`` (padrão): só define o que não veio no ``docker run``;
                         ``substituir``: o JSON vence (e ``null`` apaga a variável)

O JSON é um objeto ``{"NOME": valor}``. Valores: texto, número ou booleano (``true``/``false`` viram
``1``/``0``, como os ``USE_*``); ``null`` só vale no modo ``substituir``. Objeto, lista, chave fora do
padrão ``NOME_EM_MAIUSCULAS``, variável do sistema (``PATH``, ``LD_*``, ``PYTHON*``...) ou valor
incompatível com uma variável da imagem (``USE_XVFB`` só 0/1, ``WORKER_TIMEOUT`` duração...) reprovam o
JSON inteiro: o container sai com 78 (erro de configuração) e nunca roda com parte da configuração.

Ordem: ``WORKER_ENV_FILE`` e ``WORKER_ENV_JSON`` (este vence se os dois tiverem a mesma chave) são lidos
antes de tudo, então podem trazer até as ``EGRESS_*``. A URL é baixada depois do relay de saída (nada
sai direto com relay configurado): ela não pode trazer ``EGRESS_*``, ``DISPLAY`` nem
``FIREFOX_PROFILE_DIR``, que já foram usadas. Prioridade no modo ``preencher``: ``docker run -e`` >
JSON/arquivo > URL > padrões da imagem.

O log mostra só os nomes, nunca os valores. ``/app/tmp/worker-env.json`` guarda de onde veio cada
variável (sem os valores). Os valores de nomes com cara de segredo (``*PASSWORD*``, ``*TOKEN*``...)
e os listados em ``WORKER_MASK_VARS`` saem como ``***`` no POST do log e no ``status.json``.

A cada iteração do loop (``WORKER_ENV_REFRESH=1``): a URL é baixada de novo antes de cada iteração
(a partir da segunda) e as variáveis voltam a ser as de antes da URL mais as do JSON novo (o que sumiu
do JSON some do ambiente). As que só valem na partida (``USE_*``, ``SCREEN_*``, ``VNC_*``, ``PJEOFFICE_*``,
``WORKER_MODE``...) ficam como estão, com aviso se mudaram. Falhou: a iteração não roda (``causa``
``config_invalida``) e o loop tenta de novo na próxima.

No standby, o ``POST /task`` aceita ``"env": {...}`` (e ``"env_mode"``) com as mesmas regras, só para
aquela tarefa; o que só vale na partida ou no loop (``WORKER_TIMEOUT``, ``SCRIPT_URL``...) é recusado (400).

Chamado pelo entrypoint (``load --stage local|url|refresh --out ARQ``): grava ``NOME=valor\\0`` (definir),
``NOME\\0`` (apagar) ou ``?NOME\\0`` (guardar o valor de antes da URL, para a próxima iteração) para o
bash, que nunca faz ``source`` do conteúdo. Para conferir um JSON antes de usar:
``python /app/worker_env.py check arquivo.json``.
"""

import argparse
import base64
import binascii
import json
import math
import os
import re
import sys
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

EXIT_CONFIG = 78  # EX_CONFIG (sysexits.h)
MAX_BYTES = 256 * 1024
MAX_KEYS = 1000
MAX_VALUE = 64 * 1024
SOURCES_FILE = Path(os.getenv("WORKER_ENV_SOURCES_FILE", "/app/tmp/worker-env.json"))
MODES = ("preencher", "substituir")

NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")

# Nunca vêm do JSON: sistema, interpretadores e o que a própria imagem calcula a cada execução
DENIED_NAMES = {
    "PATH", "HOME", "SHELL", "USER", "LOGNAME", "PWD", "OLDPWD", "HOSTNAME", "IFS", "PS4", "ENV",
    "BASH_ENV", "SHELLOPTS", "BASHOPTS", "CDPATH", "GLOBIGNORE", "TERM", "TMPDIR",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "FTP_PROXY", "JAVA_TOOL_OPTIONS",
    "WORKER_STARTED_AT", "WORKER_RUN_MODE", "WORKER_ITERATION", "WORKER_RUN_ID", "WORKER_LOG",
    "WORKER_RESULT_FILE", "WORKER_PAGE_FILE", "CHROME_PROFILE_ZIP_PATH",
}
DENIED_PREFIXES = ("LD_", "PYTHON", "BASH_", "XDG_", "WORKER_ENV_", "WORKER_EXEC_")
# Já usadas quando a URL é baixada (relay, display, perfil do Firefox): só pelo JSON/arquivo
LOCAL_ONLY_PREFIXES = ("EGRESS_",)
LOCAL_ONLY_NAMES = {"DISPLAY", "FIREFOX_PROFILE_DIR"}
# Só valem na partida do container (serviços, modo, captura do log): a atualização de cada iteração
# (WORKER_ENV_REFRESH) não as muda e uma tarefa do standby não pode trazê-las
STARTUP_PREFIXES = ("USE_", "SCREEN_", "VNC_", "NOVNC_", "EGRESS_", "PJEOFFICE_", "TASK_", "PREFLIGHT_",
                    "LOG_POST_")
STARTUP_NAMES = {"SCRIPT_PROTECTION", "SCRIPT_HIDE_URLS", "SCRIPT_CLEANUP",
                 "WORKER_MODE", "WORKER_LOOP", "WORKER_STATUS", "WORKER_DEADLINE_ENFORCE", "CHROME_PROFILE_URL",
                 "DISPLAY", "FIREFOX_PROFILE_DIR", "LOG_MAX_MB"}
# Controlam o loop ou o download do script: no standby quem manda é o próprio POST /task
TASK_DENIED_NAMES = {
    "WORKER_TIMEOUT", "WORKER_KILL_AFTER", "WORKER_RESTART_DELAY", "WORKER_IDLE_EXIT_CODE", "WORKER_IDLE_MAX_DELAY",
    "WORKER_MAX_ITERATIONS", "WORKER_MAX_UPTIME", "WORKER_MAX_FAILURES", "WORKER_DEADLINE_SECS", "WORKER_CLEANUP",
    "WORKER_STOP_GRACE", "WORKER_STOP_EXIT_CODE", "SCRIPT_URL", "HELPER_URLS", "SCRIPT_SHA256", "RESOURCE_SUMMARY",
}
# Padrões da imagem calculados a partir de outra variável: seguem a nova quando vêm da URL
DERIVED = {"PJEOFFICE_CONFIG_DIR": ("PJEOFFICE_CONFIG_FILE", "{}/pjeoffice-pro.config")}

_DURATION = r"[0-9]+[smhd]?"
_EXIT_CODE = r"(?:[0-9]|[1-9][0-9]|1[0-9][0-9]|2[0-4][0-9]|25[0-5])"
_PORT = r"(?:[1-9][0-9]{0,4})"
_HTTP = r"https?://\S+"
# Formato das variáveis da imagem (as outras, do seu script, passam como vierem)
FORMATS = {
    "SCRIPT_PROTECTION": (r"off|minify|compiled", "off, minify ou compiled"),
    **{name: (r"[01]", "0 ou 1") for name in (
        "USE_XVFB", "USE_OPENBOX", "USE_VNC", "USE_NOVNC", "USE_PJEOFFICE", "USE_SCREEN_RECORDING",
        "WORKER_LOOP", "WORKER_CLEANUP", "WORKER_STATUS", "WORKER_DEADLINE_ENFORCE", "RESOURCE_SUMMARY",
        "RESOURCE_PROCESSES", "PREFLIGHT_ON_START", "LOG_POST_FULL", "SCREENSHOT_ON_FAIL", "VNC_VIEW_ONLY",
        "PAGE_ON_FAIL", "EGRESS_REQUIRED", "SCRIPT_HIDE_URLS", "SCRIPT_CLEANUP")},
    "WORKER_MODE": (r"pull|standby", "pull ou standby"),
    "WORKER_TIMEOUT": (_DURATION, "segundos ou 30m, 2h, 1d"),
    "WORKER_KILL_AFTER": (_DURATION, "segundos ou 30s, 2m"),
    "WORKER_DEADLINE_SECS": (f"(?:{_DURATION})?", "vazio, segundos ou 30m, 2h"),
    "WORKER_MAX_UPTIME": (_DURATION, "segundos ou 12h, 2d"),
    **{name: (r"[0-9]+", "número inteiro >= 0") for name in (
        "WORKER_RESTART_DELAY", "WORKER_STOP_GRACE", "WORKER_MAX_ITERATIONS", "WORKER_MAX_FAILURES",
        "WORKER_IDLE_MAX_DELAY", "PJEOFFICE_WAIT",
        "LOG_MAX_MB", "LOG_POST_LINES", "LOG_POST_TIMEOUT", "SCREENSHOT_INTERVAL", "SCREENSHOT_KEEP",
        "SCREEN_WIDTH", "SCREEN_HEIGHT")},
    "RESOURCE_SAMPLE_SECS": (r"[0-9]+(?:\.[0-9]+)?", "número >= 0"),
    **{name: (f"(?:{_EXIT_CODE})?", "vazio ou 0-255") for name in (
        "WORKER_STOP_EXIT_CODE", "WORKER_IDLE_EXIT_CODE", "HANDOFF_EXIT_CODE")},
    **{name: (_PORT, "porta 1-65535") for name in (
        "TASK_SERVER_PORT", "EGRESS_LOCAL_PORT", "VNC_PORT", "NOVNC_PORT")},
    **{name: (f"(?:{_HTTP})?", "vazio ou URL http(s)://") for name in (
        "SCRIPT_URL", "LOG_POST_URL", "PING_URL", "HANDOFF_URL", "CHROME_PROFILE_URL")},
    "HELPER_URLS": (r"(?:https?://[^\s,]+(?:\s*,\s*https?://[^\s,]+)*)?", "URLs http(s):// separadas por vírgula"),
    "PREFLIGHT_URLS": (r"(?:https?://[^\s,]+(?:[\s,]+https?://[^\s,]+)*)?",
                       "URLs http(s):// separadas por vírgula ou espaço"),
    "SCRIPT_SHA256": (r"(?:[0-9a-fA-F]{64})?", "vazio ou SHA-256 (64 hex)"),
    "PJEOFFICE_JAVA_XMX": (r"(?:[0-9]+[mMgG])?", "vazio ou 512m, 1g"),
}


class ConfigError(Exception):
    """JSON inválido: o container não sobe."""


def _timestamp() -> str:
    return time.strftime("[%Y-%m-%d %H:%M:%S]")


def say(message: str) -> None:
    print(f"{_timestamp()} {message}", file=sys.stderr, flush=True)


def hide_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        host = parts.hostname or "?"
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return "***"
    return f"{parts.scheme}://{host}{port}/***"


# --- leitura ----------------------------------------------------------------------------------

def parse_text(text: str, origin: str) -> dict:
    """JSON (ou base64 de JSON) -> objeto. Nunca mostra o conteúdo nas mensagens."""
    text = text.strip()
    if not text:
        raise ConfigError(f"{origin}: vazio")
    if len(text.encode("utf-8", errors="replace")) > MAX_BYTES * 2:
        raise ConfigError(f"{origin}: maior que {MAX_BYTES // 1024} KB")
    if not text.startswith("{"):
        compact = re.sub(r"\s+", "", text)
        decoded = None
        for decoder in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                decoded = decoder(compact + "=" * (-len(compact) % 4)).decode("utf-8")
                break
            except (binascii.Error, ValueError):
                continue
        if decoded is None or not decoded.strip().startswith("{"):
            raise ConfigError(f"{origin}: não é um objeto JSON (nem base64 de um)")
        text = decoded.strip()
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ConfigError(f"{origin}: maior que {MAX_BYTES // 1024} KB")
    try:
        data = json.loads(text)
    except ValueError as exc:
        position = f"linha {exc.lineno}, coluna {exc.colno}" if hasattr(exc, "lineno") else ""
        raise ConfigError(f"{origin}: JSON inválido ({exc.msg if hasattr(exc, 'msg') else 'erro'}"
                          f"{', ' + position if position else ''})") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{origin}: o JSON precisa ser um objeto {{\"NOME\": valor}}")
    if len(data) > MAX_KEYS:
        raise ConfigError(f"{origin}: mais de {MAX_KEYS} variáveis")
    return data


def read_local() -> tuple:
    """(variáveis, origem de cada uma) de WORKER_ENV_FILE + WORKER_ENV_JSON (este vence)."""
    merged: dict = {}
    origins: dict = {}
    path = os.getenv("WORKER_ENV_FILE", "").strip()
    if path:
        try:
            text = Path(path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else "não é texto UTF-8"
            raise ConfigError(f"WORKER_ENV_FILE ({path}): {reason}") from None
        for key, value in parse_text(text, "WORKER_ENV_FILE").items():
            merged[key] = value
            origins[key] = "WORKER_ENV_FILE"
    inline = os.getenv("WORKER_ENV_JSON", "")
    if inline.strip():
        for key, value in parse_text(inline, "WORKER_ENV_JSON").items():
            merged[key] = value
            origins[key] = "WORKER_ENV_JSON"
    return merged, origins


def egress_blocked() -> bool:
    """Relay configurado mas não ligado: a URL não pode sair direto."""
    configured = os.getenv("EGRESS_PROXY_URL") or os.getenv("EGRESS_PROXY_URL_FILE")
    ready = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy")
    return bool(configured) and not ready


def env_url() -> str:
    url_file = os.getenv("WORKER_ENV_URL_FILE", "").strip()
    if url_file:
        try:
            return Path(url_file).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError) as exc:
            reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else "não é texto UTF-8"
            raise ConfigError(f"WORKER_ENV_URL_FILE ({url_file}): {reason}") from None
    return os.getenv("WORKER_ENV_URL", "").strip()


def int_env(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, ""))
    except ValueError:
        return default
    return value if value >= 1 else default


def read_url() -> tuple:
    """(variáveis, origens) baixadas de WORKER_ENV_URL: 3 tentativas, WORKER_ENV_TIMEOUT s cada."""
    url = env_url()
    if not url:
        raise ConfigError("WORKER_ENV_URL_FILE vazio")
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise ConfigError("WORKER_ENV_URL precisa ser http:// ou https://")
    if egress_blocked():
        raise ConfigError("WORKER_ENV_URL: relay de saída configurado mas não ligado; a URL não sai direto")
    import requests  # noqa: PLC0415 - só quando há URL

    timeout = int_env("WORKER_ENV_TIMEOUT", 20)
    problem = ""
    for attempt in range(1, 4):
        try:
            with requests.get(url, timeout=timeout, stream=True,
                              headers={"Accept": "application/json"}) as response:
                if response.status_code >= 400:
                    problem = f"HTTP {response.status_code}"
                    if 400 <= response.status_code < 500 and response.status_code not in (408, 429):
                        break  # não adianta tentar de novo
                else:
                    body = response.raw.read(MAX_BYTES * 2 + 1, decode_content=True)
                    if len(body) > MAX_BYTES * 2:
                        raise ConfigError(f"WORKER_ENV_URL ({hide_url(url)}): maior que {MAX_BYTES // 1024} KB")
                    try:
                        text = body.decode("utf-8")
                    except UnicodeDecodeError:
                        raise ConfigError(f"WORKER_ENV_URL ({hide_url(url)}): não é texto UTF-8") from None
                    data = parse_text(text, f"WORKER_ENV_URL ({hide_url(url)})")
                    return data, {key: "WORKER_ENV_URL" for key in data}
        except requests.RequestException as exc:
            problem = type(exc).__name__
        if attempt < 3:
            time.sleep(attempt * 2)
    raise ConfigError(f"WORKER_ENV_URL ({hide_url(url)}) não respondeu: {problem}")


# --- validação --------------------------------------------------------------------------------

def to_text(name: str, value) -> Optional[str]:
    """Valor do JSON -> texto da variável (None = apagar)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ConfigError(f"{name}: número inválido")
        return str(int(value)) if value.is_integer() else repr(value)
    if isinstance(value, str):
        if "\x00" in value:
            raise ConfigError(f"{name}: o texto tem um caractere NUL")
        if len(value.encode("utf-8")) > MAX_VALUE:
            raise ConfigError(f"{name}: valor maior que {MAX_VALUE // 1024} KB")
        return value
    kind = "objeto" if isinstance(value, dict) else "lista"
    raise ConfigError(f"{name}: {kind} não vira variável de ambiente (use texto, número ou booleano)")


def startup_only(name: str) -> bool:
    """Só vale na partida do container (ver STARTUP_*)."""
    return name in STARTUP_NAMES or name.startswith(STARTUP_PREFIXES)


def check_name(name, stage: str) -> None:
    if not isinstance(name, str) or not NAME.match(name):
        shown = name if isinstance(name, str) and len(name) <= 40 else "(nome longo)"
        raise ConfigError(f"chave {shown!r}: use letras maiúsculas, números e _ (ex.: CLIENTE_ID)")
    if name in DENIED_NAMES or name.startswith(DENIED_PREFIXES):
        raise ConfigError(f"{name}: variável do sistema ou da própria imagem, não pode vir do JSON")
    if stage == "task":
        if startup_only(name) or name in TASK_DENIED_NAMES:
            raise ConfigError(f"{name}: não vale numa tarefa do standby (só na partida do container); "
                              "passe no docker run ou no WORKER_ENV_*")
        return
    if stage in ("url", "refresh") and (name in LOCAL_ONLY_NAMES or name.startswith(LOCAL_ONLY_PREFIXES)):
        raise ConfigError(f"{name}: já usada quando a URL é baixada; passe no WORKER_ENV_JSON, "
                          "no WORKER_ENV_FILE ou no docker run")


def check_format(name: str, text: str) -> None:
    rule = FORMATS.get(name)
    if rule and not re.fullmatch(rule[0], text.strip() if name in ("HELPER_URLS", "PREFLIGHT_URLS") else text):
        raise ConfigError(f"{name}: valor incompatível (esperado: {rule[1]})")


def validate(data: dict, stage: str, mode: str) -> dict:
    """{nome: texto ou None}; levanta ConfigError no primeiro problema."""
    result = {}
    for name, value in data.items():
        check_name(name, stage)
        text = to_text(name, value)
        if text is None:
            if mode != "substituir":
                raise ConfigError(f"{name}: null só vale com WORKER_ENV_MODE=substituir (apaga a variável)")
        else:
            check_format(name, text)
        result[name] = text
    return result


def plan(values: dict, given: set, mode: str, stage: str, environ=None) -> tuple:
    """(o que aplicar, nomes mantidos por já estarem definidos[, só da partida e mudaram]).

    Na etapa ``refresh`` (cada iteração do loop) as variáveis que só valem na partida ficam de fora;
    o terceiro item lista as que mudaram em relação ao ambiente atual (para avisar)."""
    environ = os.environ if environ is None else environ
    apply, kept, startup_changed = {}, [], []
    for name, text in values.items():
        if mode == "preencher" and name in given:
            kept.append(name)
            continue
        if stage == "refresh" and startup_only(name):
            if environ.get(name) != text:
                startup_changed.append(name)
            continue
        apply[name] = text
    if stage == "refresh":
        return apply, kept, startup_changed
    if stage == "url":
        for source, (derived, template) in DERIVED.items():
            if source in apply and apply[source] is not None and derived not in apply and derived not in given:
                apply[derived] = template.format(apply[source])
    return apply, kept


# --- saída ------------------------------------------------------------------------------------

def write_records(path: Path, apply: dict, remember: bool = False) -> None:
    """``remember``: antes de cada variável que muda a cada iteração, ``?NOME`` pede ao bash para guardar
    o valor de antes da URL (WORKER_ENV_REFRESH volta a ele antes de aplicar o JSON novo)."""
    with open(path, "wb") as fh:
        for name, text in apply.items():
            if remember and not startup_only(name):
                fh.write(f"?{name}".encode("utf-8") + b"\0")
            record = name if text is None else f"{name}={text}"
            fh.write(record.encode("utf-8") + b"\0")


def record_sources(origins: dict, apply: dict, mode: str) -> None:
    """/app/tmp/worker-env.json: de onde veio cada variável aplicada (sem os valores)."""
    try:
        try:
            current = json.loads(SOURCES_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            current = {}
        sources = current.get("origem", {}) if isinstance(current, dict) else {}
        for name in apply:
            sources[name] = origins.get(name, "derivada")
        SOURCES_FILE.parent.mkdir(parents=True, exist_ok=True)
        SOURCES_FILE.write_text(json.dumps({"modo": mode, "origem": sources}, ensure_ascii=False, indent=2)
                                + "\n", encoding="utf-8")
        os.chmod(SOURCES_FILE, 0o600)
    except OSError:
        pass


def names(items) -> str:
    items = sorted(items)
    shown = ", ".join(items[:15])
    return shown + (f" e mais {len(items) - 15}" if len(items) > 15 else "")


def cmd_load(args) -> int:
    mode = os.getenv("WORKER_ENV_MODE", "").strip() or "preencher"
    try:
        if mode not in MODES:
            raise ConfigError(f"WORKER_ENV_MODE={mode}: use preencher ou substituir")
        data, origins = read_local() if args.stage == "local" else read_url()
        values = validate(data, args.stage, mode)
    except ConfigError as exc:
        say(f"❌ {exc}")
        return EXIT_CONFIG
    given = set(os.getenv("WORKER_ENV_GIVEN", "").split())
    planned = plan(values, given, mode, args.stage)
    apply, kept = planned[0], planned[1]
    write_records(Path(args.out), apply, remember=args.stage in ("url", "refresh"))
    record_sources(origins, apply, mode)
    if args.stage == "refresh" and planned[2]:
        say(f"⚠️  {len(planned[2])} variável(is) que só vale(m) na partida mudou(aram) no JSON e fica(m) como "
            f"estava(m) até o próximo container: {names(planned[2])}")
    where = sorted(set(origins.values()))
    if apply:
        say(f"🧩 {' + '.join(where)}: {len(apply)} variável(is) ({mode}): {names(apply)}")
    if kept:
        say(f"🧩 {len(kept)} já definida(s) no docker run ou antes, mantida(s) (WORKER_ENV_MODE=preencher): "
            f"{names(kept)}")
    if not apply and not kept:
        say(f"🧩 {' + '.join(where) or 'WORKER_ENV'}: nenhuma variável")
    return 0


def task_environment(env, mode: str = "", environ=None) -> tuple:
    """Ambiente do script de uma tarefa do standby (``"env"`` do POST /task).

    Devolve (ambiente completo, nomes aplicados, nomes mantidos); levanta ConfigError (sem valores na
    mensagem) se o ``env`` ou o ``env_mode`` forem inválidos."""
    environ = dict(os.environ if environ is None else environ)
    mode = (mode or "preencher").strip()
    if mode not in MODES:
        raise ConfigError(f"env_mode={mode[:20]}: use preencher ou substituir")
    if not isinstance(env, dict):
        raise ConfigError("env precisa ser um objeto {\"NOME\": valor}")
    if len(env) > MAX_KEYS:
        raise ConfigError(f"env: mais de {MAX_KEYS} variáveis")
    values = validate(env, "task", mode)
    apply, kept = plan(values, set(environ), mode, "task")
    for name, text in apply.items():
        if text is None:
            environ.pop(name, None)
        else:
            environ[name] = text
    return environ, sorted(apply), sorted(kept)


def cmd_check(args) -> int:
    """Confere um arquivo antes de usar (as regras da URL, as mais estritas)."""
    mode = args.mode
    try:
        text = Path(args.file).read_text(encoding="utf-8")
        values = validate(parse_text(text, args.file), "url" if args.url else "local", mode)
    except (OSError, UnicodeDecodeError) as exc:
        print(f"❌ {args.file}: {getattr(exc, 'strerror', None) or 'não é texto UTF-8'}")
        return EXIT_CONFIG
    except ConfigError as exc:
        print(f"❌ {exc}")
        return EXIT_CONFIG
    print(f"✅ {len(values)} variável(is) válida(s): {names(values)}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("load", help="usado pelo entrypoint")
    p.add_argument("--stage", choices=["local", "url", "refresh"], required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_load)
    p = sub.add_parser("check", help="confere um arquivo JSON")
    p.add_argument("file")
    p.add_argument("--url", action="store_true", help="regras da URL (sem EGRESS_*, DISPLAY...)")
    p.add_argument("--mode", choices=MODES, default="preencher")
    p.set_defaults(func=cmd_check)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
