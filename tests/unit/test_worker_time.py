"""Testes do image/app/worker_time.py: quanto tempo o script ainda tem."""

import time

import pytest

import worker_time as wt


@pytest.fixture
def env(monkeypatch):
    for name in ("WORKER_EXEC_STARTED_AT", "WORKER_EXEC_DEADLINE", "WORKER_ITERATION", "WORKER_RUN_ID"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_without_deadline_never_stops(env, capsys):
    assert wt.prazo() is None and wt.restante() is None and wt.inicio() is None
    assert wt.hora_de_parar(margem=10**9) is False
    assert wt.iteracao() == 1 and wt.execucao_id() == ""
    assert wt.main([]) == 0 and capsys.readouterr().out.strip() == "sem prazo"


@pytest.mark.parametrize("left, margin, stop", [(600, 120, False), (100, 120, True), (-5, 0, True), (61, 60, False)])
def test_time_left_and_when_to_stop(env, capsys, left, margin, stop):
    now = time.time()
    env.setenv("WORKER_EXEC_STARTED_AT", str(int(now) - 10))
    env.setenv("WORKER_EXEC_DEADLINE", str(now + left))
    assert wt.restante() == pytest.approx(left, abs=1)
    assert wt.hora_de_parar(margem=margin) is stop
    assert wt.main(["--margem", str(margin)]) == (1 if stop else 0)
    assert abs(int(capsys.readouterr().out) - left) <= 1


def test_empty_or_bad_values_mean_no_deadline(env):
    env.setenv("WORKER_EXEC_DEADLINE", "")
    assert wt.restante() is None
    env.setenv("WORKER_EXEC_DEADLINE", "amanhã")
    assert wt.restante() is None
    env.setenv("WORKER_ITERATION", "x")
    assert wt.iteracao() == 1


def test_iteration_and_run_id(env):
    env.setenv("WORKER_ITERATION", "7")
    env.setenv("WORKER_RUN_ID", "abc")
    assert wt.iteracao() == 7 and wt.execucao_id() == "abc"
