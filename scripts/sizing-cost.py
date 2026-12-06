#!/usr/bin/env python3
"""Quanto custa rodar N workers? VPS (preço fixo por máquina) x Fargate (preço por hora de tarefa).

Usa a capacidade medida pelo teste de carga (containers por vCPU e pico de memória por container,
de `docs/sizing/precos.json` ou de um `resultado.json` do `scripts/load-test.py`) e a tabela de
preços de `docs/sizing/precos.json`.

    python3 scripts/sizing-cost.py --workers 20 --hours 200
    python3 scripts/sizing-cost.py --workers 20 --hours 730 --resultado load-results/resultado.json
    python3 scripts/sizing-cost.py --workers 9 --extra "Minha VPS 4/24,4,24,35"

--workers: quantos rodam AO MESMO TEMPO no pico (é o que dimensiona a VPS).
--hours:   horas por mês que cada worker fica ocupado (é o que o Fargate cobra; 730 = 24x7).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

PRICES = Path(__file__).resolve().parent.parent / "docs" / "sizing" / "precos.json"
HOURS_MONTH = 730


def capacity(medicao: dict, vcpu: float, ram_gb: float, slow: bool = False) -> dict:
    """Workers por máquina: o menor entre o limite da CPU e o da RAM."""
    per_vcpu = medicao["containers_por_vcpu_lento" if slow else "containers_por_vcpu"]
    by_cpu = math.floor(vcpu * per_vcpu)
    by_ram = math.floor((ram_gb * 1024 - medicao["reserva_maquina_mb"]) / medicao["mem_pico_container_mb"])
    return {"cpu": by_cpu, "ram": by_ram, "workers": max(min(by_cpu, by_ram), 0),
            "limite": "CPU" if by_cpu <= by_ram else "RAM"}


def cost_rows(prices: dict, workers: int, hours: float, slow: bool = False) -> list[dict]:
    rows = []
    for opt in prices["opcoes"]:
        if opt["tipo"] == "vps":
            cap = capacity(prices["medicao"], opt["vcpu"], opt["ram_gb"], slow)
            if cap["workers"] < 1:
                continue
            machines = math.ceil(workers / cap["workers"])
            monthly = machines * opt["usd_mes"]
            renewal = machines * opt.get("usd_mes_renovacao", opt["usd_mes"])
            detail = f"{machines} máquina(s) × {cap['workers']} workers (limite: {cap['limite']})"
        else:
            hourly = opt["task_vcpu"] * opt["usd_vcpu_h"] + opt["task_gb"] * opt["usd_gb_h"]
            monthly = renewal = workers * hours * hourly
            detail = f"US$ {hourly:.4f}/h por tarefa × {workers} × {hours:g} h"
        rows.append({"nome": opt["nome"], "tipo": opt["tipo"], "usd_mes": round(monthly, 2),
                     "usd_mes_renovacao": round(renewal, 2), "usd_worker_mes": round(renewal / workers, 2),
                     "detalhe": detail, "estimado": bool(opt.get("estimado"))})
    return sorted(rows, key=lambda r: r["usd_mes_renovacao"])


def break_even_hours(prices: dict, vps: dict, fargate: dict) -> float:
    """Horas/mês por worker a partir das quais a VPS (renovação) fica mais barata que o Fargate."""
    cap = capacity(prices["medicao"], vps["vcpu"], vps["ram_gb"])["workers"]
    per_worker = vps.get("usd_mes_renovacao", vps["usd_mes"]) / cap
    hourly = fargate["task_vcpu"] * fargate["usd_vcpu_h"] + fargate["task_gb"] * fargate["usd_gb_h"]
    return per_worker / hourly


def markdown(prices: dict, rows: list[dict], workers: int, hours: float) -> str:
    out = [f"**{workers} workers simultâneos, {hours:g} h/mês ocupados cada** "
           f"(cotação {prices['cotacao']}, capacidade medida em {prices['medicao']['data']})", "",
           "| opção | US$/mês (promoção) | US$/mês (renovação) | US$/worker/mês | como |",
           "|---|---:|---:|---:|---|"]
    for r in rows:
        star = " *" if r["estimado"] else ""
        out.append(f"| {r['nome']}{star} | {r['usd_mes']:.2f} | {r['usd_mes_renovacao']:.2f} "
                   f"| {r['usd_worker_mes']:.2f} | {r['detalhe']} |")
    if any(r["estimado"] for r in rows):
        out += ["", "\\* preço estimado (desconto típico, varia com a oferta)."]
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workers", type=int, required=True)
    ap.add_argument("--hours", type=float, default=HOURS_MONTH)
    ap.add_argument("--prices", default=str(PRICES))
    ap.add_argument("--resultado", help="resultado.json do scripts/load-test.py (troca a capacidade medida)")
    ap.add_argument("--lento", action="store_true", help="aceita o passo ~3x mais lento (mais workers por vCPU)")
    ap.add_argument("--extra", action="append", default=[], help='"nome,vcpu,ram_gb,usd_mes" de outra VPS')
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    prices = json.loads(Path(args.prices).read_text())
    if args.resultado:
        rec = json.loads(Path(args.resultado).read_text())["recomendacao"]
        prices["medicao"].update(containers_por_vcpu=rec["containers_por_vcpu"],
                                 mem_pico_container_mb=rec["mem_pico_container_mb"])
    for extra in args.extra:
        name, vcpu, ram, usd = [v.strip() for v in extra.split(",")]
        prices["opcoes"].append({"nome": name, "tipo": "vps", "vcpu": float(vcpu), "ram_gb": float(ram),
                                 "usd_mes": float(usd)})
    rows = cost_rows(prices, args.workers, args.hours, args.lento)
    print(json.dumps(rows, ensure_ascii=False, indent=2) if args.json else markdown(prices, rows, args.workers,
                                                                                    args.hours))
    return 0


if __name__ == "__main__":
    sys.exit(main())
