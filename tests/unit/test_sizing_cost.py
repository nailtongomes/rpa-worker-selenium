"""Calculadora de custo (scripts/sizing-cost.py) e a tabela de preços."""
import importlib.util
import json
import subprocess
import sys

from conftest import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "sizing-cost.py"
SPEC = importlib.util.spec_from_file_location("sizing_cost", SCRIPT)
sc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sc)
PRICES = json.loads((REPO_ROOT / "docs" / "sizing" / "precos.json").read_text())


def test_price_table_is_complete():
    assert PRICES["cotacao"] and PRICES["medicao"]["containers_por_vcpu"] > 0
    for opt in PRICES["opcoes"]:
        assert opt["fonte"].startswith("https://"), opt["nome"]
        if opt["tipo"] == "vps":
            assert opt["vcpu"] > 0 and opt["ram_gb"] > 0 and opt["usd_mes"] > 0
        else:
            assert opt["tipo"] == "fargate" and opt["usd_vcpu_h"] > 0 and opt["usd_gb_h"] > 0


def test_capacity_is_the_smaller_of_cpu_and_ram():
    med = {"containers_por_vcpu": 2.25, "containers_por_vcpu_lento": 3.0,
           "mem_pico_container_mb": 1265, "reserva_maquina_mb": 1536}
    assert sc.capacity(med, 4, 24) == {"cpu": 9, "ram": 18, "workers": 9, "limite": "CPU"}
    assert sc.capacity(med, 8, 8)["limite"] == "RAM"
    assert sc.capacity(med, 4, 24, slow=True)["workers"] == 12


def test_fargate_wins_only_when_workers_are_mostly_idle():
    busy = {r["nome"]: r for r in sc.cost_rows(PRICES, 20, 730)}
    idle = {r["nome"]: r for r in sc.cost_rows(PRICES, 20, 20)}
    fargate = "Fargate sa-east-1 x86 (1 vCPU, 2 GB)"
    assert busy[fargate]["usd_mes"] > 10 * busy["Hostinger KVM 8"]["usd_mes_renovacao"]
    assert idle[fargate]["usd_mes"] < idle["Hostinger KVM 8"]["usd_mes_renovacao"]
    opts = {o["nome"]: o for o in PRICES["opcoes"]}
    assert 20 < sc.break_even_hours(PRICES, opts["Hostinger KVM 8"], opts[fargate]) < 60


def test_cli_with_extra_machine():
    out = subprocess.run([sys.executable, str(SCRIPT), "--workers", "9", "--hours", "200",
                          "--extra", "Minha VPS,4,24,30"], capture_output=True, text=True, check=True).stdout
    assert "| Minha VPS | 30.00 |" in out and "1 máquina(s) × 9 workers (limite: CPU)" in out
