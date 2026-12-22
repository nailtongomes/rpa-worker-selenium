"""scripts/try-script.py: argumentos do docker e o JSON montado (a execução de verdade está no portão)."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("try_script", ROOT / "scripts" / "try-script.py")
ts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ts)


@pytest.fixture
def script(tmp_path):
    path = tmp_path / "job.py"
    path.write_text("print(1)")
    return path


def _build(monkeypatch, argv, environ=None):
    seen = {}

    def fake_run(command, env, files, timeout, out):
        seen.update(argv=command, env=env, files=files, timeout=timeout)
        return {"exit_code": 0}

    monkeypatch.setattr(ts, "run", fake_run)
    for name, value in (environ or {}).items():
        monkeypatch.setenv(name, value)
    return ts.main([str(a) for a in argv]), seen


def test_values_never_reach_the_command_line(monkeypatch, script, tmp_path, capsys):
    helper = tmp_path / "util.py"
    helper.write_text("")
    code, seen = _build(monkeypatch, [script, "--helper", helper, "--env", "SENHA", "--env", "LOTE=a=b", "--timeout", "90",
                                      "--image", "img:local"], {"SENHA": "valor-secreto"})
    assert code == 0 and "valor-secreto" not in " ".join(seen["argv"]) and "a=b" not in " ".join(seen["argv"])
    env = seen["env"]
    assert (env["SENHA"], env["LOTE"]) == ("valor-secreto", "a=b")
    assert env["SCRIPT_URL"] == "http://127.0.0.1:8765/job.py" and env["HELPER_URLS"].endswith("/util.py")
    assert (env["WORKER_DEADLINE_SECS"], env["WORKER_DEADLINE_ENFORCE"], env["WORKER_STATUS"]) == ("90", "1", "1")
    assert seen["argv"][seen["argv"].index("--entrypoint") + 2] == "img:local"
    assert json.loads(capsys.readouterr().out) == {"exit_code": 0}


def test_env_can_change_the_display_but_not_the_run(monkeypatch, script):
    _, seen = _build(monkeypatch, [script, "--env", "USE_XVFB=0", "--env", "WORKER_LOOP=1"])
    assert seen["env"]["USE_XVFB"] == "0" and seen["env"]["WORKER_LOOP"] == "0"


def test_certificate(monkeypatch, script, tmp_path):
    pfx, password = tmp_path / "a1.pfx", tmp_path / "senha.txt"
    pfx.write_text("x")
    password.write_text("1234")
    _, seen = _build(monkeypatch, [script, "--pfx", pfx, "--password-file", password])
    assert seen["files"][pfx] == seen["env"]["A1_PFX_PATH"]
    assert seen["files"][password] == seen["env"]["A1_PFX_PASSWORD_FILE"]


@pytest.mark.parametrize("extra", [["--env", "1X=2"], ["--env", "NAO_EXISTE_AQUI"], ["--timeout", "0"],
                                   ["--helper", "/nao/existe.py"], ["--pfx", "/nao/existe.pfx"]])
def test_bad_arguments_exit_2(monkeypatch, script, extra, capsys):
    code, seen = _build(monkeypatch, [script, *extra])
    assert code == 2 and not seen and "❌" in capsys.readouterr().err


def test_collect(tmp_path):
    folder = tmp_path / "logs" / "falhas" / "20261221-101010"
    folder.mkdir(parents=True)
    (folder / "pagina.json").write_text(json.dumps({"erro": {"tipo": "X"}, "paginas": [{"url": "u"}]}))
    (folder / "tela-1.jpg").write_bytes(b"")
    (tmp_path / "logs" / "status.json").write_text(json.dumps({"ultima": {
        "causa": "falha", "duracao_s": 4, "retorno": {"a": 1},
        "pagina": "/app/logs/falhas/20261221-101010/pagina.json"}}))
    text = ("partida\n[t] ▶️  Executing downloaded script\nminha linha\n[t] 📊 Recursos de job.py\n"
            'RESOURCE_SUMMARY {"cpu": {"p95_nucleos": 1}, "fonte": "x"}\n')
    result = ts.collect(3, text, tmp_path)
    assert (result["ok"], result["exit_code"], result["causa"], result["log"]) == (False, 3, "falha", "minha linha")
    assert result["erro"] == {"tipo": "X"} and result["paginas"] == [{"url": "u"}] and result["retorno"] == {"a": 1}
    assert result["recursos"] == {"cpu": {"p95_nucleos": 1}} and len(result["telas"]) == 1


def test_collect_when_the_script_never_ran(tmp_path):
    result = ts.collect(1, "❌ falhou o download\n", tmp_path)
    assert result["causa"] == "nao_executou" and "falhou o download" in result["log"]
