#!/usr/bin/env python3
"""Teste de carga: quantos workers cabem numa máquina?

Sobe N containers da imagem ao mesmo tempo, cada um rodando o robô sintético
`tests/load/job_rpa.py` (browser com tela + PJeOffice + espera entre os passos, no perfil
dos RESOURCE_SUMMARY de produção), e repete com N cada vez maior. Em cada nível mede:

- o passo do robô (abrir a tela, montar a tabela, filtrar) comparado com o primeiro nível:
  é a lentidão que o usuário sente quando a CPU está disputada;
- falhas (browser que não abre, WebDriverException, OOM) e o tempo de abrir o browser;
- CPU e memória da máquina (/proc/stat, /proc/meminfo, PSI) e o RESOURCE_SUMMARY de cada container.

Para no primeiro nível que reprova (falha, OOM, passo lento demais ou memória acabando)
e grava `resultado.json` + `resultado.md` com a capacidade medida e a projeção para
outra quantidade de RAM (`--target-ram-gb`).

Só biblioteca padrão; precisa do Docker e da imagem local:

    python3 scripts/load-test.py --image ghcr.io/nailtongomes/rpa-worker-selenium:latest \\
        --levels 3,6,9,12,15,18 --duration 360 --out load-results
"""
from __future__ import annotations

import argparse
import functools
import http.server
import json
import math
import os
import re
import socketserver
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LOAD_DIR = REPO / "tests" / "load"

# Perfis tirados dos RESOURCE_SUMMARY de produção (KVM 8 vCPU, --cpus 1, --memory 2g):
#   ajus_peticionar.py  Chrome   CPU média 0,10 · p95 0,46 · memória pico 878 MB
#   ajus_painel_pje.py  Firefox  CPU média 0,30 · p95 1,00 · memória pico 850 MB
#   36406195876.py      Firefox  CPU média 0,21 · p95 0,97 · memória pico 1071 MB
# rows = peso de cada passo; wait = espera média pelo "tribunal"; ballast = memória do script.
PROFILES = [
    {"nome": "peticionar-chrome", "browser": "chrome", "rows": 3000, "wait": 7.0, "ballast": 200},
    {"nome": "painel-firefox", "browser": "firefox", "rows": 5000, "wait": 2.5, "ballast": 170},
    {"nome": "processo-firefox", "browser": "firefox", "rows": 4000, "wait": 4.0, "ballast": 150},
]


# --- máquina -----------------------------------------------------------------------------------

def cpu_times() -> tuple[int, int]:
    """(ocupado, total) em jiffies, de /proc/stat."""
    fields = [int(v) for v in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]]
    idle = fields[3] + (fields[4] if len(fields) > 4 else 0)
    return sum(fields) - idle, sum(fields)


def meminfo() -> dict[str, int]:
    """/proc/meminfo em MB."""
    out = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, _, rest = line.partition(":")
        out[key] = int(rest.split()[0]) // 1024
    return out


def psi(kind: str) -> float | None:
    """Pressão (PSI) 'some avg10' de cpu/memory, se o kernel expõe."""
    try:
        line = Path(f"/proc/pressure/{kind}").read_text().splitlines()[0]
    except (OSError, IndexError):
        return None
    match = re.search(r"avg10=([\d.]+)", line)
    return float(match.group(1)) if match else None


class Sampler(threading.Thread):
    """Amostra CPU, memória e PSI da máquina a cada `interval` segundos."""

    def __init__(self, interval: float = 2.0):
        super().__init__(daemon=True)
        self.interval = interval
        self.samples: list[dict] = []
        self._halt = threading.Event()

    def run(self) -> None:
        busy0, total0 = cpu_times()
        while not self._halt.wait(self.interval):
            busy, total = cpu_times()
            mem = meminfo()
            self.samples.append({
                "cpu_pct": 100.0 * (busy - busy0) / max(total - total0, 1),
                "mem_usada_mb": mem["MemTotal"] - mem["MemAvailable"],
                "mem_livre_mb": mem["MemAvailable"],
                "psi_cpu": psi("cpu"),
                "psi_mem": psi("memory"),
            })
            busy0, total0 = busy, total

    def stop(self) -> list[dict]:
        self._halt.set()
        self.join(timeout=5)
        return self.samples


# --- estatística -------------------------------------------------------------------------------

def pct(values: list[float], p: float) -> float | None:
    """Percentil por interpolação linear (None sem valores)."""
    if not values:
        return None
    data = sorted(values)
    k = (len(data) - 1) * p / 100
    lo, hi = math.floor(k), math.ceil(k)
    return data[lo] + (data[hi] - data[lo]) * (k - lo)


def rnd(value, digits=2):
    return None if value is None else round(value, digits)


# --- containers --------------------------------------------------------------------------------

def serve(directory: Path) -> tuple[socketserver.TCPServer, int]:
    """Servidor HTTP da pasta tests/load (script e página), para os containers."""
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args) -> None:  # sem uma linha por requisição no log
            pass

    handler = functools.partial(Quiet, directory=str(directory))
    server = socketserver.ThreadingTCPServer(("0.0.0.0", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def docker(*args: str, check: bool = True, timeout: float | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check, timeout=timeout)


def start_container(args, name: str, index: int, port: int) -> dict:
    profile = PROFILES[index % len(PROFILES)]
    base = f"http://host.docker.internal:{port}"
    cmd = [
        "run", "-d", "--name", name, "--add-host", "host.docker.internal:host-gateway",
        "--shm-size", args.shm, "--memory", args.memory,
        "-e", "USE_XVFB=1", "-e", f"USE_PJEOFFICE={args.pjeoffice}",
        "-e", f"WORKER_ID={name}", "-e", f"SCRIPT_URL={base}/job_rpa.py",
        "-e", f"LOAD_BASE={base}", "-e", f"LOAD_PROFILE={profile['nome']}",
        "-e", f"LOAD_BROWSER={profile['browser']}", "-e", f"LOAD_DURATION={args.duration}",
        "-e", f"LOAD_ROWS={profile['rows']}", "-e", f"LOAD_WAIT_MEAN={profile['wait']}",
        "-e", f"LOAD_BALLAST_MB={profile['ballast']}",
    ]
    if args.cpus > 0:
        cmd += ["--cpus", str(args.cpus)]
    docker(*cmd, args.image)
    return {"nome": name, "perfil": profile["nome"], "inicio": time.monotonic()}


def collect(container: dict) -> dict:
    """Log, exit code e OOM de um container que terminou; remove o container."""
    name = container["nome"]
    logs = docker("logs", name, check=False)
    log = logs.stdout + logs.stderr
    state = json.loads(docker("inspect", "--format", "{{json .State}}", name, check=False).stdout or "{}")
    docker("rm", "-f", name, check=False)
    steps, summary = [], None
    for line in log.splitlines():
        if line.startswith("LOAD_STEP "):
            steps.append(json.loads(line[len("LOAD_STEP "):]))
        elif line.startswith("RESOURCE_SUMMARY "):
            summary = json.loads(line[len("RESOURCE_SUMMARY "):])
    return {**container, "exit_code": state.get("ExitCode"), "oom": bool(state.get("OOMKilled")),
            "passos": steps, "recursos": summary, "log_tail": log.splitlines()[-25:]}


def run_level(args, n: int, port: int) -> dict:
    """Sobe N containers, espera todos terminarem e devolve as medidas do nível."""
    print(f"\n=== nível {n} containers ===", flush=True)
    sampler = Sampler()
    sampler.start()
    started = time.monotonic()
    running = []
    for i in range(n):
        running.append(start_container(args, f"load-{n:02d}-{i:02d}", i, port))
        time.sleep(args.stagger)
    deadline = time.monotonic() + args.duration + 600
    for c in running:
        left = max(deadline - time.monotonic(), 1)
        try:
            docker("wait", c["nome"], timeout=left)
        except subprocess.TimeoutExpired:
            print(f"  {c['nome']} passou do prazo: parado", flush=True)
            docker("stop", "-t", "10", c["nome"], check=False)
    samples = sampler.stop()
    results = [collect(c) for c in running]
    return summarize_level(n, results, samples, time.monotonic() - started)


def summarize_level(n: int, results: list[dict], samples: list[dict], wall: float) -> dict:
    by_profile: dict[str, list[float]] = {}
    browser_s, errors, failed, ooms = [], [], [], 0
    cpu_mean, cpu_p95, mem_peak, limited = [], [], [], []
    for r in results:
        ooms += r["oom"]
        for s in r["passos"]:
            if s["tipo"] == "passo":
                by_profile.setdefault(r["perfil"], []).append(s["s"])
            elif s["tipo"] == "browser":
                browser_s.append(s["s"])
            elif s["tipo"] == "erro":
                errors.append(f"{r['nome']}: {s.get('etapa')} {s.get('erro')} {s.get('msg', '')[:120]}")
        if r["exit_code"] != 0 or r["oom"]:
            failed.append({"nome": r["nome"], "exit_code": r["exit_code"], "oom": r["oom"],
                           "log_tail": r["log_tail"][-8:]})
        res = r["recursos"]
        if res:
            cpu_mean.append(res["cpu"]["media_nucleos"])
            cpu_p95.append(res["cpu"]["p95_nucleos"])
            mem_peak.append(res["memoria"]["pico_mb"])
            limited.append(res["cpu"].get("limitada_pct") or 0)
    after_ramp = samples[len(samples) // 5:] or samples  # sem a subida dos containers
    psi_cpu = [s["psi_cpu"] for s in after_ramp if s["psi_cpu"] is not None]
    level = {
        "containers": n,
        "duracao_s": round(wall),
        "falhas": len(failed),
        "oom_kills": ooms,
        "erros_passo": len(errors),
        # vazão: passos feitos por container (cai quando a CPU não dá conta, mesmo sem falha)
        "passos_por_container": rnd(sum(len(v) for v in by_profile.values()) / max(n, 1), 1),
        "erros": errors[:10],
        "containers_com_falha": failed[:5],
        "passo_s": {p: {"n": len(v), "p50": rnd(pct(v, 50)), "p95": rnd(pct(v, 95))}
                    for p, v in sorted(by_profile.items())},
        "browser_abre_s": {"p50": rnd(pct(browser_s, 50)), "p95": rnd(pct(browser_s, 95)),
                           "max": rnd(max(browser_s, default=None))},
        "maquina": {
            "cpu_media_pct": rnd(statistics.fmean(s["cpu_pct"] for s in after_ramp) if after_ramp else None, 1),
            "cpu_p95_pct": rnd(pct([s["cpu_pct"] for s in after_ramp], 95), 1),
            "mem_usada_pico_mb": max((s["mem_usada_mb"] for s in samples), default=None),
            "mem_livre_min_mb": min((s["mem_livre_mb"] for s in samples), default=None),
            "psi_cpu_media": rnd(statistics.fmean(psi_cpu) if psi_cpu else None, 1),
        },
        "container": {
            "cpu_media_nucleos": rnd(statistics.fmean(cpu_mean) if cpu_mean else None),
            "cpu_p95_nucleos": rnd(pct(cpu_p95, 50)),
            "mem_pico_mb_p50": round(pct(mem_peak, 50)) if mem_peak else None,
            "mem_pico_mb_max": max(mem_peak, default=None),
            "cpu_limitada_pct": rnd(statistics.fmean(limited) if limited else None, 1),
        },
    }
    print(json.dumps({k: level[k] for k in ("containers", "falhas", "oom_kills", "erros_passo", "passo_s",
                                            "browser_abre_s", "maquina", "container")},
                     ensure_ascii=False), flush=True)
    return level


# --- veredito ----------------------------------------------------------------------------------

def judge(level: dict, base: dict, args, mem_total: int) -> tuple[bool, list[str]]:
    """O nível passa? Sem falha, sem OOM, passo p95 até --max-slowdown x o do primeiro nível,
    memória livre acima de --min-free-pct."""
    reasons = []
    if level["falhas"] or level["oom_kills"] or level["erros_passo"]:
        reasons.append(f"{level['falhas']} container(s) com falha, {level['oom_kills']} OOM, "
                       f"{level['erros_passo']} erro(s) de passo")
    worst = 0.0
    for name, stats in level["passo_s"].items():
        ref = base["passo_s"].get(name)
        if ref and ref["p95"] and stats["p95"]:
            ratio = stats["p95"] / ref["p95"]
            worst = max(worst, ratio)
    level["lentidao_p95_x"] = rnd(worst)
    if worst > args.max_slowdown:
        reasons.append(f"passo p95 {worst:.1f}x mais lento que com {base['containers']} containers")
    free = level["maquina"]["mem_livre_min_mb"]
    if free is not None and free < mem_total * args.min_free_pct / 100:
        reasons.append(f"memória livre caiu para {free} MB")
    return not reasons, reasons


def recommend(levels: list[dict], args, cpus: int, mem_total: int) -> dict:
    ok = [lv for lv in levels if lv.get("passou")]
    best = max((lv["containers"] for lv in ok), default=0)
    peaks = [lv["container"]["mem_pico_mb_max"] for lv in levels if lv["container"]["mem_pico_mb_max"]]
    p50s = [lv["container"]["mem_pico_mb_p50"] for lv in levels if lv["container"]["mem_pico_mb_p50"]]
    mem_peak = max(peaks, default=None)
    reserve_mb = 1536  # sistema, Docker, orquestrador
    target_mb = int(args.target_ram_gb * 1024)
    by_ram = math.floor((target_mb - reserve_mb) / mem_peak) if mem_peak else None
    per_vcpu = best / cpus if cpus else None
    # mesma CPU desta máquina (vCPUs iguais) com --target-ram-gb de RAM
    target = min(best, by_ram) if by_ram is not None else best
    return {
        "maquina_testada": {"vcpus": cpus, "ram_mb": mem_total},
        "containers_ok_nesta_maquina": best,
        # todos os níveis passaram: a capacidade é pelo menos `best` (a máquina não chegou ao limite)
        "limite_atingido": any(not lv.get("passou") for lv in levels),
        "containers_por_vcpu": rnd(per_vcpu),
        "mem_pico_container_mb": mem_peak,
        "mem_pico_container_mediano_mb": round(statistics.median(p50s)) if p50s else None,
        "alvo": {"vcpus": cpus, "ram_gb": args.target_ram_gb,
                 "limite_pela_ram": by_ram, "limite_pela_cpu": best, "recomendado": target},
    }


def markdown(report: dict) -> str:
    r = report["recomendacao"]
    lines = [
        "# Teste de carga do worker",
        "",
        f"Imagem `{report['imagem']}` · {report['arquitetura']} · {r['maquina_testada']['vcpus']} vCPU, "
        f"{r['maquina_testada']['ram_mb'] / 1024:.1f} GB · {report['duracao_s']} s por nível · "
        f"`--cpus {report['config']['cpus'] or 'sem limite'}` `--memory {report['config']['memory']}` · "
        f"PJeOffice {'ligado' if report['config']['pjeoffice'] == '1' else 'desligado'}",
        "",
        "| containers | passo p95 (s) por perfil | lentidão p95 | browser abre p95 (s) | CPU máquina média/p95 "
        "| PSI cpu | memória usada pico | CPU/container média | memória pico/container | passos/container | falhas "
        "| resultado |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for lv in report["niveis"]:
        steps = " · ".join(f"{k.split('-')[0]} {v['p95']}" for k, v in lv["passo_s"].items())
        m, c = lv["maquina"], lv["container"]
        status = "✅" if lv.get("passou") else "❌ " + "; ".join(lv.get("motivos", []))
        lines.append(
            f"| {lv['containers']} | {steps} | {lv.get('lentidao_p95_x') or 1.0}x | {lv['browser_abre_s']['p95']} "
            f"| {m['cpu_media_pct']}% / {m['cpu_p95_pct']}% | {m['psi_cpu_media']} | {m['mem_usada_pico_mb']} MB "
            f"| {c['cpu_media_nucleos']} | {c['mem_pico_mb_p50']} / {c['mem_pico_mb_max']} MB "
            f"| {lv.get('passos_por_container')} | {lv['falhas']} falha(s), {lv['oom_kills']} OOM | {status} |"
        )
    alvo = r["alvo"]
    lines += [
        "",
        f"**Capacidade medida:** {'' if r['limite_atingido'] else 'pelo menos '}"
        f"{r['containers_ok_nesta_maquina']} containers nesta máquina "
        f"({r['containers_por_vcpu']} por vCPU), pico de memória por container de {r['mem_pico_container_mb']} MB.",
        f"**Projeção para {alvo['vcpus']} vCPU e {alvo['ram_gb']} GB:** até {alvo['limite_pela_ram']} pela RAM, "
        f"{alvo['limite_pela_cpu']} pela CPU → **{alvo['recomendado']} containers**.",
        "",
        "Lentidão = passo p95 do nível dividido pelo do primeiro nível (mesmo perfil). Reprova com falha, OOM, "
        f"lentidão acima de {report['config']['max_slowdown']}x ou memória livre abaixo de "
        f"{report['config']['min_free_pct']}%.",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", default="ghcr.io/nailtongomes/rpa-worker-selenium:latest")
    ap.add_argument("--levels", default="3,6,9,12,15,18", help="containers por nível (o primeiro é a referência)")
    ap.add_argument("--duration", type=int, default=360, help="segundos de trabalho de cada container")
    ap.add_argument("--stagger", type=float, default=3.0, help="segundos entre a subida de cada container")
    ap.add_argument("--cpus", type=float, default=1.0, help="--cpus de cada container (0 = sem limite)")
    ap.add_argument("--memory", default="2g")
    ap.add_argument("--shm", default="1g")
    ap.add_argument("--pjeoffice", default="1", choices=["0", "1"])
    ap.add_argument("--max-slowdown", type=float, default=2.0, help="lentidão p95 máxima aceita")
    ap.add_argument("--min-free-pct", type=float, default=8.0, help="memória livre mínima da máquina")
    ap.add_argument("--target-ram-gb", type=float, default=24.0, help="RAM da máquina para a projeção")
    ap.add_argument("--keep-going", action="store_true", help="não para no primeiro nível reprovado")
    ap.add_argument("--out", default="load-results")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    cpus = os.cpu_count() or 1
    mem_total = meminfo()["MemTotal"]
    arch = docker("image", "inspect", "--format", "{{.Architecture}}", args.image).stdout.strip()
    server, port = serve(LOAD_DIR)
    levels: list[dict] = []
    started = time.monotonic()
    try:
        for n in [int(v) for v in args.levels.split(",") if v.strip()]:
            level = run_level(args, n, port)
            base = levels[0] if levels else level
            level["passou"], level["motivos"] = judge(level, base, args, mem_total)
            levels.append(level)
            print(f"  → {'passou' if level['passou'] else 'reprovou: ' + '; '.join(level['motivos'])}", flush=True)
            (out / "resultado.json").write_text(json.dumps({"niveis": levels}, ensure_ascii=False, indent=2))
            if not level["passou"] and not args.keep_going:
                break
    finally:
        server.shutdown()
    report = {
        "imagem": args.image, "arquitetura": arch, "duracao_s": args.duration,
        "config": {"cpus": args.cpus, "memory": args.memory, "shm": args.shm, "pjeoffice": args.pjeoffice,
                   "max_slowdown": args.max_slowdown, "min_free_pct": args.min_free_pct,
                   "perfis": PROFILES},
        "tempo_total_s": round(time.monotonic() - started),
        "niveis": levels,
        "recomendacao": recommend(levels, args, cpus, mem_total),
    }
    (out / "resultado.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    (out / "resultado.md").write_text(markdown(report))
    print("\n" + markdown(report))
    # o primeiro nível precisa passar: senão o teste em si está quebrado (não é falta de capacidade)
    return 0 if levels and levels[0].get("passou") else 1


if __name__ == "__main__":
    sys.exit(main())
