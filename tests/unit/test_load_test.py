"""Teste de carga (scripts/load-test.py): contas, veredito e a ligação com o job e a página."""
import importlib.util
import re

from conftest import REPO_ROOT

SPEC = importlib.util.spec_from_file_location("load_test", REPO_ROOT / "scripts" / "load-test.py")
lt = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(lt)

JOB = (REPO_ROOT / "tests" / "load" / "job_rpa.py").read_text()
PAGE = (REPO_ROOT / "tests" / "load" / "page.html").read_text()


def _result(name, profile, steps, exit_code=0, oom=False, mem=850, cpu=0.2):
    return {"nome": name, "perfil": profile, "exit_code": exit_code, "oom": oom, "log_tail": [],
            "passos": [{"tipo": "browser", "s": 2.0}] + [{"tipo": "passo", "s": s} for s in steps],
            "recursos": {"cpu": {"media_nucleos": cpu, "p95_nucleos": 0.9, "limitada_pct": 3},
                         "memoria": {"pico_mb": mem}}}


def _level(n, step, **kw):
    results = [_result(f"c{i}", "painel-firefox", [step] * 20, **kw) for i in range(n)]
    samples = [{"cpu_pct": 50.0, "mem_usada_mb": 4000, "mem_livre_mb": 12000, "psi_cpu": 3.0, "psi_mem": 0.0}] * 10
    return lt.summarize_level(n, results, samples, 100)


class Args:
    max_slowdown = 2.0
    min_free_pct = 8.0
    target_ram_gb = 24.0


def test_percentil():
    assert lt.pct([1, 2, 3, 4, 5], 50) == 3
    assert lt.pct([], 95) is None
    assert lt.pct([10], 95) == 10


def test_capacity_stops_at_slowdown_and_projects_ram():
    base, ok, slow = _level(3, 0.5), _level(6, 0.9), _level(9, 1.2)
    levels = []
    for lv in (base, ok, slow):
        lv["passou"], lv["motivos"] = lt.judge(lv, base, Args, 16000)
        levels.append(lv)
    assert [lv["passou"] for lv in levels] == [True, True, False]
    assert "mais lento" in levels[2]["motivos"][0]
    rec = lt.recommend(levels, Args, 4, 16000)
    assert rec["containers_ok_nesta_maquina"] == 6 and rec["limite_atingido"] is True
    assert rec["alvo"]["limite_pela_ram"] == (24 * 1024 - 1536) // 850
    assert rec["alvo"]["recomendado"] == 6
    md = lt.markdown({"imagem": "x", "arquitetura": "amd64", "duracao_s": 360, "niveis": levels,
                      "config": {"cpus": 1.0, "memory": "2g", "pjeoffice": "1", "max_slowdown": 2.0,
                                 "min_free_pct": 8.0}, "recomendacao": rec})
    assert "**6 containers**" in md and "❌" in md


def test_failures_and_oom_fail_the_level():
    base = _level(3, 0.5)
    bad = _level(6, 0.5, exit_code=137, oom=True)
    passed, reasons = lt.judge(bad, base, Args, 16000)
    assert not passed and "OOM" in reasons[0]


def test_profiles_match_the_job_and_the_page():
    for var in ("LOAD_BASE", "LOAD_PROFILE", "LOAD_BROWSER", "LOAD_DURATION", "LOAD_ROWS",
                "LOAD_WAIT_MEAN", "LOAD_BALLAST_MB"):
        assert var in JOB and var in (REPO_ROOT / "scripts" / "load-test.py").read_text(), var
    assert {p["browser"] for p in lt.PROFILES} == {"chrome", "firefox"}
    for selector in re.findall(r'By\.ID, "(\w+)"', JOB):
        assert f'id="{selector}"' in PAGE or f'id = "{selector}"' in PAGE or f'.id = "{selector}"' in PAGE, selector
    assert "data-filtro" in PAGE and "urgente" in PAGE
    compile(JOB, "job_rpa.py", "exec")
