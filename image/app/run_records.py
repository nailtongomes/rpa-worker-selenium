#!/usr/bin/env python3
"""Resultado de cada tarefa do standby, um JSON por execução em ``/app/logs/runs/<run_id>.json``.

O servidor sai depois de cada tarefa (o container reinicia limpo), então o resultado precisa estar em disco: o
``GET /task/<run_id>`` lê daqui, inclusive depois do restart. Um ``/app/logs`` montado sobrevive também a um
container novo. Ficam as últimas ``KEEP`` execuções. Gravar nunca derruba a tarefa: falha vira aviso no log.

    estado      executando | concluido | interrompido (o container caiu no meio)
    exit_code   do script; causa em palavras (ok, falha, tempo_esgotado...; worker_events.causa)
    retorno     o JSON que o script gravou em WORKER_RESULT_FILE
    erro, paginas   exceção do script e página da falha em texto (page_summary.py), só quando falha
    log, stderr     últimas linhas
    recursos        resumo de CPU e memória (resource_usage.py)
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Optional

import worker_events

RUNS_DIR = Path(os.getenv("WORKER_RUNS_DIR", "/app/logs/runs"))
KEEP = 50
LOG_LINES, STDERR_LINES, LOG_CHARS = 100, 60, 20_000
RUN_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
SUMMARY = ("run_id", "script", "estado", "causa", "exit_code", "inicio", "fim", "duracao_s")


def _iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds")


def _path(run_id: str) -> Path:
    if not RUN_ID.fullmatch(run_id):
        raise ValueError("run_id inválido")
    return RUNS_DIR / f"{run_id}.json"


def _write(record: dict) -> bool:
    try:
        path = _path(record["run_id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return True
    except (OSError, ValueError, TypeError) as exc:
        print(f"⚠️  resultado da tarefa não gravado: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return False


def read(run_id: str) -> Optional[dict]:
    try:
        data = json.loads(_path(run_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _files() -> list:
    """Do mais recente para o mais antigo."""
    try:
        return sorted(RUNS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return []


def recent(limit: int = 20) -> list:
    records = (read(p.stem) for p in _files()[:limit])
    return [{k: r[k] for k in SUMMARY if k in r} for r in records if r]


def start(run_id: str, script: str, started: float, timeout: int) -> None:
    for old in _files()[KEEP - 1:]:
        old.unlink(missing_ok=True)
    _write({"run_id": run_id, "script": script, "estado": "executando", "inicio": _iso(started),
            "prazo": _iso(started + timeout) if timeout > 0 else None})


def tail(text, lines: int) -> str:
    if isinstance(text, bytes):  # communicate() interrompido devolve bytes
        text = text.decode("utf-8", "replace")
    kept = [line for line in (text or "").splitlines() if not line.startswith("RESOURCE_SUMMARY ")]
    return "\n".join(kept[-lines:])[-LOG_CHARS:]


def resources(stdout) -> Optional[dict]:
    if isinstance(stdout, bytes):
        stdout = stdout.decode("utf-8", "replace")
    for line in reversed((stdout or "").splitlines()):
        if line.startswith("RESOURCE_SUMMARY "):
            try:
                return json.loads(line.split(" ", 1)[1])
            except ValueError:
                return None
    return None


def finish(run_id: str, *, started: float, ended: float, exit_code: Optional[int], causa: str, stdout="", stderr="",
           page: Optional[dict] = None, secrets: Optional[list] = None) -> None:
    """Grava o fim da execução, com os segredos mascarados."""
    record = {**(read(run_id) or {"run_id": run_id}), "estado": "concluido", "exit_code": exit_code, "causa": causa,
              "fim": _iso(ended), "duracao_s": round(max(ended - started, 0), 1)}
    extra = {"retorno": worker_events.read_result(), "erro": (page or {}).get("erro"),
             "paginas": (page or {}).get("paginas"), "log": tail(stdout, LOG_LINES), "stderr": tail(stderr, STDERR_LINES),
             "recursos": resources(stdout)}
    record.update({k: v for k, v in extra.items() if v not in (None, "", [])})
    _write(worker_events.mask(record, secrets))


def mark_interrupted() -> None:
    """Na partida do servidor: o que ficou "executando" não terminou (container morto no meio)."""
    for path in _files():
        record = read(path.stem)
        if record and record.get("estado") == "executando":
            _write({**record, "estado": "interrompido", "causa": "interrompido"})
