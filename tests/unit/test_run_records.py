"""Resultado de cada tarefa do standby em /app/logs/runs (run_records.py)."""

import json
import time
import uuid

import pytest

import run_records as rr


@pytest.fixture(autouse=True)
def runs(tmp_path, monkeypatch):
    monkeypatch.setattr(rr, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setenv("WORKER_RESULT_FILE", str(tmp_path / "retorno.json"))
    return tmp_path / "runs"


def test_start_and_finish(tmp_path):
    run_id, now = str(uuid.uuid4()), time.time()
    rr.start(run_id, "job.py", now, 60)
    record = rr.read(run_id)
    assert record["estado"] == "executando" and record["script"] == "job.py" and "exit_code" not in record
    (tmp_path / "retorno.json").write_text('{"protocolo": 7}')
    log = "linha 1\nsenha=abc-segredo\nRESOURCE_SUMMARY " + json.dumps({"duracao_s": 3}) + "\n"
    rr.finish(run_id, started=now, ended=now + 12.34, exit_code=3, causa="falha", stdout=log, stderr=b"Traceback\n",
              page={"erro": {"tipo": "ValueError"}, "paginas": [{"url": "https://x"}]}, secrets=[("abc-segredo", "***")])
    record = rr.read(run_id)
    assert (record["estado"], record["exit_code"], record["causa"], record["duracao_s"]) == ("concluido", 3, "falha", 12.3)
    assert record["log"] == "linha 1\nsenha=***" and record["stderr"] == "Traceback"
    assert record["retorno"] == {"protocolo": 7} and record["recursos"] == {"duracao_s": 3}
    assert record["erro"]["tipo"] == "ValueError" and record["paginas"][0]["url"] == "https://x"
    assert rr.recent() == [{k: record[k] for k in rr.SUMMARY}]


def test_success_has_no_empty_fields():
    run_id, now = str(uuid.uuid4()), time.time()
    rr.start(run_id, "job.py", now, 60)
    rr.finish(run_id, started=now, ended=now, exit_code=0, causa="ok")
    assert not {"erro", "paginas", "stderr", "log", "retorno", "recursos"} & set(rr.read(run_id))


@pytest.mark.parametrize("run_id", ["../../etc/passwd", "x", "", "..%2f", "A" * 36])
def test_invalid_id_never_reads_a_file(run_id):
    assert rr.read(run_id) is None


def test_keeps_the_latest(runs, monkeypatch):
    monkeypatch.setattr(rr, "KEEP", 3)
    ids = [str(uuid.uuid4()) for _ in range(5)]
    for n, run_id in enumerate(ids):
        rr.start(run_id, "job.py", time.time(), 60)
        import os
        os.utime(runs / f"{run_id}.json", (n, n))
    assert {p.stem for p in runs.glob("*.json")} == set(ids[-3:])


def test_mark_interrupted():
    done, running, now = str(uuid.uuid4()), str(uuid.uuid4()), time.time()
    rr.start(done, "a.py", now, 60)
    rr.finish(done, started=now, ended=now, exit_code=0, causa="ok")
    rr.start(running, "b.py", now, 60)
    rr.mark_interrupted()
    assert rr.read(done)["estado"] == "concluido" and rr.read(running)["estado"] == "interrompido"


def test_unwritable_folder_is_only_a_warning(tmp_path, monkeypatch, capsys):
    (tmp_path / "arquivo").write_text("")
    monkeypatch.setattr(rr, "RUNS_DIR", tmp_path / "arquivo" / "runs")
    rr.start(str(uuid.uuid4()), "job.py", time.time(), 60)
    rr.mark_interrupted()
    assert "não gravado" in capsys.readouterr().err
