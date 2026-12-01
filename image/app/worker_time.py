#!/usr/bin/env python3
"""Quanto tempo o script ainda tem antes de ser parado (lido das variáveis que o entrypoint grava).

A cada execução o entrypoint (e o ``task_server.py`` no standby) define:

    WORKER_EXEC_STARTED_AT  início desta execução (epoch, segundos)
    WORKER_EXEC_DEADLINE    quando o script recebe o SIGTERM (epoch); vazio = sem prazo conhecido
    WORKER_ITERATION        número da iteração (1 fora do loop)
    WORKER_RUN_ID           id único da execução (UUID)

No loop e no standby o prazo é ``WORKER_TIMEOUT`` depois do início da execução (no loop, contado antes
do download do script). Na execução única e no comando direto, ``WORKER_DEADLINE_SECS`` depois da
partida do container (ex.: o ``timeout_secs`` do orquestrador); sem ele, não há prazo.

Uso no script::

    from worker_time import hora_de_parar, restante
    for item in fila:
        if hora_de_parar(margem=120):   # faltam menos de 2 min
            salvar_progresso()
            sys.exit(75)
        tratar(item)

Pela linha de comando (bash): ``python /app/worker_time.py --margem 120 || exit 75`` imprime os
segundos que faltam (ou "sem prazo") e sai com 1 quando já é hora de parar.
"""

import argparse
import os
import sys
import time
from typing import Optional


def _epoch(name: str) -> Optional[float]:
    value = os.getenv(name, "").strip()
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def inicio() -> Optional[float]:
    """Início desta execução (epoch), ou None fora do worker."""
    return _epoch("WORKER_EXEC_STARTED_AT")


def prazo() -> Optional[float]:
    """Quando o script recebe o SIGTERM (epoch), ou None sem prazo conhecido."""
    return _epoch("WORKER_EXEC_DEADLINE")


def restante() -> Optional[float]:
    """Segundos até o prazo (negativo se já passou), ou None sem prazo."""
    deadline = prazo()
    return None if deadline is None else deadline - time.time()


def hora_de_parar(margem: float = 60) -> bool:
    """True quando faltam ``margem`` segundos ou menos; sem prazo, sempre False."""
    left = restante()
    return left is not None and left <= margem


def iteracao() -> int:
    """Número da iteração do loop (1 fora dele)."""
    value = os.getenv("WORKER_ITERATION", "")
    return int(value) if value.isdigit() else 1


def execucao_id() -> str:
    """Id único desta execução (WORKER_RUN_ID), ou "" fora do worker."""
    return os.getenv("WORKER_RUN_ID", "")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Segundos até o prazo desta execução.")
    parser.add_argument("--margem", type=float, default=60,
                        help="sai com 1 quando faltam esses segundos ou menos (padrão: 60)")
    args = parser.parse_args(argv)
    left = restante()
    print("sem prazo" if left is None else int(left))
    return 1 if hora_de_parar(args.margem) else 0


if __name__ == "__main__":
    sys.exit(main())
