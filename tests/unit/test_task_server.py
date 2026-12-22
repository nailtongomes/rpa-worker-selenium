#!/usr/bin/env python3
"""
Tests for task_server.py - HTTP Standby Mode

Tests the Flask server functionality including:
- Authentication validation
- Payload validation
- Task acceptance
- Error handling
"""

import pytest
import json
import os
import tempfile
from unittest.mock import patch, MagicMock
from task_server import (
    validate_auth,
    validate_payload,
    app,
    TASK_AUTH_TOKEN
)


@pytest.fixture
def client():
    """Create a Flask test client."""
    app.config['TESTING'] = True
    with app.test_client() as client:
        yield client


class TestHealthEndpoint:
    """Test the health check endpoint."""
    
    def test_health_check(self, client):
        """Test health endpoint returns 200 OK."""
        response = client.get('/health')
        assert response.status_code == 200
        
        data = json.loads(response.data)
        assert data['status'] == 'healthy'
        assert data['mode'] == 'standby'
        assert 'timestamp' in data
        assert 'task_executing' in data


class TestPayloadValidation:
    """Test payload validation logic."""
    
    def test_valid_payload(self):
        """Test validation of a valid payload."""
        payload = {
            "script_url": "https://example.com/script_abc123.py",
            "script_name": "script_abc123.py",
            "payload": {"key": "value"}
        }
        valid, error = validate_payload(payload)
        assert valid is True
        assert error is None
    
    def test_missing_script_url(self):
        """Test validation fails when script_url is missing."""
        payload = {
            "script_name": "script.py"
        }
        valid, error = validate_payload(payload)
        assert valid is False
        assert "script_url" in error
    
    def test_missing_script_name(self):
        """Test validation fails when script_name is missing."""
        payload = {
            "script_url": "https://example.com/script.py"
        }
        valid, error = validate_payload(payload)
        assert valid is False
        assert "script_name" in error
    
    def test_non_https_url(self):
        """Test validation fails for non-HTTPS URLs."""
        payload = {
            "script_url": "http://example.com/script.py",
            "script_name": "script.py"
        }
        valid, error = validate_payload(payload)
        assert valid is False
        assert "HTTPS" in error
    
    def test_script_name_mismatch(self):
        """Test validation fails when script_name doesn't match URL."""
        payload = {
            "script_url": "https://example.com/script_abc.py",
            "script_name": "different_name.py"
        }
        valid, error = validate_payload(payload)
        assert valid is False
        assert "does not match" in error
    
    def test_invalid_payload_type(self):
        """Test validation fails when payload is not a dict."""
        payload = {
            "script_url": "https://example.com/script_abc.py",
            "script_name": "script_abc.py",
            "payload": "not a dict"
        }
        valid, error = validate_payload(payload)
        assert valid is False
        assert "JSON object" in error
    
    def test_empty_payload(self):
        """Test validation fails for empty payload."""
        valid, error = validate_payload(None)
        assert valid is False
        assert "Empty payload" in error


class TestAuthValidation:
    """Test authentication validation."""
    
    def test_no_auth_required_when_token_not_set(self, client):
        """Test auth passes when TASK_AUTH_TOKEN is not set."""
        with patch('task_server.TASK_AUTH_TOKEN', ''):
            with client.application.test_request_context():
                valid, error = validate_auth()
                assert valid is True
                assert error is None
    
    def test_valid_auth_token(self, client):
        """Test auth passes with valid token."""
        with patch('task_server.TASK_AUTH_TOKEN', 'secret-token'):
            with client.application.test_request_context(
                headers={'Authorization': 'Bearer secret-token'}
            ):
                valid, error = validate_auth()
                assert valid is True
                assert error is None
    
    def test_missing_auth_header(self, client):
        """Test auth fails when Authorization header is missing."""
        with patch('task_server.TASK_AUTH_TOKEN', 'secret-token'):
            with client.application.test_request_context():
                valid, error = validate_auth()
                assert valid is False
                assert "Authorization" in error
    
    def test_invalid_auth_token(self, client):
        """Test auth fails with invalid token."""
        with patch('task_server.TASK_AUTH_TOKEN', 'secret-token'):
            with client.application.test_request_context(
                headers={'Authorization': 'Bearer wrong-token'}
            ):
                valid, error = validate_auth()
                assert valid is False
                assert "Invalid" in error


class TestTaskEndpoint:
    """Test the /task endpoint."""
    
    def test_task_endpoint_requires_post(self, client):
        """Test that /task only accepts POST requests."""
        response = client.get('/task')
        assert response.status_code == 405  # Method Not Allowed
    
    def test_task_endpoint_invalid_json(self, client):
        """Test task endpoint rejects invalid JSON."""
        response = client.post(
            '/task',
            data='invalid json',
            content_type='application/json'
        )
        assert response.status_code == 400
        data = json.loads(response.data)
        assert 'error' in data
    
    @patch('task_server.TASK_AUTH_TOKEN', 'test-token')
    def test_task_endpoint_requires_auth(self, client):
        """Test task endpoint requires authentication when token is set."""
        payload = {
            "script_url": "https://example.com/script_abc.py",
            "script_name": "script_abc.py"
        }
        response = client.post(
            '/task',
            data=json.dumps(payload),
            content_type='application/json'
        )
        assert response.status_code == 401
    
    def test_task_endpoint_validates_payload(self, client):
        """Test task endpoint validates payload structure."""
        # Missing script_url
        payload = {"script_name": "script.py"}
        response = client.post(
            '/task',
            data=json.dumps(payload),
            content_type='application/json'
        )
        assert response.status_code == 400
        data = json.loads(response.data)
        assert 'script_url' in data['error']
    
    @patch('task_server.task_executing', True)
    def test_task_endpoint_rejects_concurrent_tasks(self, client):
        """Test task endpoint rejects concurrent tasks with 409 Conflict."""
        payload = {
            "script_url": "https://example.com/script_abc.py",
            "script_name": "script_abc.py"
        }
        response = client.post(
            '/task',
            data=json.dumps(payload),
            content_type='application/json'
        )
        assert response.status_code == 409
        data = json.loads(response.data)
        assert data['status'] == 'conflict'
    
    @patch('task_server.threading.Thread')
    @patch('task_server.task_executing', False)
    def test_task_endpoint_accepts_valid_task(self, mock_thread, client):
        """Test task endpoint accepts valid task and returns 202."""
        payload = {
            "script_url": "https://example.com/script_abc123.py",
            "script_name": "script_abc123.py",
            "payload": {"test": "data"}
        }
        
        response = client.post(
            '/task',
            data=json.dumps(payload),
            content_type='application/json'
        )
        
        assert response.status_code == 202
        data = json.loads(response.data)
        assert data['status'] == 'accepted'
        assert data['script_url'] == payload['script_url']
        assert data['script_name'] == payload['script_name']


if __name__ == '__main__':
    pytest.main([__file__, '-v'])


class TestScriptCommand:
    """O standby mede o script como o entrypoint (RESOURCE_SUMMARY=1 por padrão)."""

    def test_measured_by_default(self, monkeypatch):
        import task_server

        monkeypatch.delenv("RESOURCE_SUMMARY", raising=False)
        cmd = task_server.script_command("/tmp/tarefa.py")
        assert cmd[1].endswith("resource_usage.py") and cmd[2:5] == ["run", "--label", "tarefa.py"]
        assert cmd[-3:] == ["--", "python", "/tmp/tarefa.py"]

    def test_disabled(self, monkeypatch):
        import task_server

        monkeypatch.setenv("RESOURCE_SUMMARY", "0")
        assert task_server.script_command("/tmp/tarefa.py") == ["python", "/tmp/tarefa.py"]


# --- prazo da execução e docker stop no standby ------------------------------------------------

import re
import signal
import subprocess
import sys

import task_server


def test_run_info_matches_the_loop():
    info = task_server.run_info(600, started=1_700_000_000)
    assert info["WORKER_EXEC_STARTED_AT"] == "1700000000" and info["WORKER_EXEC_DEADLINE"] == "1700000600"
    assert info["WORKER_ITERATION"] == "1"
    assert re.fullmatch(r"[0-9a-f-]{36}", info["WORKER_RUN_ID"])
    assert task_server.run_info(600)["WORKER_RUN_ID"] != info["WORKER_RUN_ID"]
    assert task_server.run_info(0, started=5)["WORKER_EXEC_DEADLINE"] == ""


def test_sigterm_is_passed_on_to_the_running_script(monkeypatch, capsys):
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    monkeypatch.setattr(task_server, "current_proc", proc)
    task_server.stop_requested.clear()
    try:
        task_server.handle_sigterm(signal.SIGTERM, None)
        assert proc.wait(timeout=10) == -signal.SIGTERM
        assert task_server.stop_requested.is_set()
        assert "passed on to the script" in capsys.readouterr().out
    finally:
        task_server.stop_requested.clear()
        if proc.poll() is None:
            proc.kill()


def test_sigterm_without_a_script_exits(monkeypatch):
    monkeypatch.setattr(task_server, "current_proc", None)
    exits = []
    monkeypatch.setattr(task_server.os, "_exit", exits.append)
    task_server.handle_sigterm(signal.SIGTERM, None)
    assert exits == [143]


# --- uma tarefa por container: o servidor sai depois da tarefa ---------------------------------

_SERVER_AFTER_TASK = """
import sys, threading, time
sys.path.insert(0, {app!r})
import task_server

def fake_download(url, destination):
    with open(destination, "w") as f:
        f.write({script!r})
    return True

task_server.download_file = fake_download
task_server.time.sleep = lambda _s: None
# como o /task faz: a tarefa roda numa thread, o servidor (aqui, o sleep) continua na principal
threading.Thread(target=task_server.download_and_execute_script,
                 args=("https://x/{name}", "{name}"), daemon=True).start()
threading.Event().wait(30)
print("SERVIDOR-CONTINUOU")
"""


@pytest.mark.parametrize("script, code", [("print('TAREFA-OK')", 0), ("raise SystemExit(3)", 0)])
@pytest.mark.parametrize("protection", ["off", "minify", "compiled"])
def test_server_process_ends_after_the_task(tmp_path, script, code, protection):
    """Antes, o sys.exit() rodava na thread da tarefa: só a thread acabava e o container não reiniciava."""
    import pathlib
    app = str(pathlib.Path(task_server.__file__).resolve().parent)
    name = f"tarefa_{tmp_path.name}.py"
    child = _SERVER_AFTER_TASK.format(app=app, script=script, name=name)
    try:
        result = subprocess.run([sys.executable, "-c", child], capture_output=True, text=True, timeout=25,
                                env={**os.environ, "SCRIPT_PROTECTION": protection,
                                     "RESOURCE_SUMMARY": "0", "WORKER_TIMEOUT": "20"})
    finally:
        pathlib.Path("/tmp", name).unlink(missing_ok=True)
        pathlib.Path("/tmp", name + "c").unlink(missing_ok=True)
    assert result.returncode == code, result.stdout + result.stderr
    assert "Triggering container restart" in result.stdout and "SERVIDOR-CONTINUOU" not in result.stdout
    assert ("TAREFA-OK" in result.stdout) == (script.startswith("print"))


def test_server_ends_with_1_when_the_task_breaks(monkeypatch):
    def broken_download(url, destination):
        raise RuntimeError("quebrou")

    exits = []

    def fake_exit(code):
        exits.append(code)
        raise SystemExit(code)

    monkeypatch.setattr(task_server, "download_file", broken_download)
    monkeypatch.setattr(task_server.time, "sleep", lambda _s: None)
    monkeypatch.setattr(task_server.os, "_exit", fake_exit)
    with pytest.raises(SystemExit):
        task_server.download_and_execute_script("https://x/a.py", "a.py")
    assert exits == [1] and task_server.task_executing is False


def test_clear_result_removes_the_last_run_result(monkeypatch, tmp_path):
    result = tmp_path / "retorno.json"
    result.write_text("{}")
    monkeypatch.setenv("WORKER_RESULT_FILE", str(result))
    task_server.clear_result()
    assert not result.exists()
    task_server.clear_result()  # sem arquivo: nada acontece
    monkeypatch.delenv("WORKER_RESULT_FILE")
    task_server.clear_result()


# --- "env" da tarefa (worker_env.py, só para aquele script) ----------------------------------------

_TASK = {"script_url": "https://example.com/tarefa.py", "script_name": "tarefa.py"}


@pytest.mark.parametrize("env, env_mode, words", [
    ({"USE_XVFB": "1"}, None, "USE_XVFB: não vale numa tarefa"),
    ({"WORKER_TIMEOUT": "60"}, None, "WORKER_TIMEOUT: não vale numa tarefa"),
    ({"SCRIPT_URL": "https://x/y.py"}, None, "SCRIPT_URL: não vale numa tarefa"),
    ({"SCRIPT_CLEANUP": "0"}, None, "SCRIPT_CLEANUP: não vale numa tarefa"),
    ({"SCRIPT_HIDE_URLS": "0"}, None, "SCRIPT_HIDE_URLS: não vale numa tarefa"),
    ({"PATH": "/tmp"}, None, "PATH: variável do sistema"),
    ({"lote": "1"}, None, "use letras maiúsculas"),
    ({"LOTE": {"a": 1}}, None, "objeto não vira variável"),
    ({"LOTE": None}, None, "null só vale"),
    ({"LOTE": "1"}, "trocar", "use preencher ou substituir"),
    (["LOTE"], None, "env precisa ser um objeto"),
])
def test_task_env_is_validated_without_echoing_values(env, env_mode, words):
    payload = {**_TASK, "env": env}
    if env_mode:
        payload["env_mode"] = env_mode
    valid, error = validate_payload(payload)
    assert valid is False and error.startswith("env: ") and words in error, error


@pytest.mark.parametrize("mode, lote, fica", [(None, "7", "servidor"), ("substituir", "7", "tarefa")])
def test_task_env_fills_or_replaces(monkeypatch, mode, lote, fica):
    monkeypatch.setenv("FICA", "servidor")
    monkeypatch.setenv("APAGA", "x")
    payload = {**_TASK, "env": {"LOTE": 7, "FICA": "tarefa", "LIGADO": True}}
    if mode:
        payload["env_mode"] = mode
        payload["env"]["APAGA"] = None
    env, applied, kept = task_server.task_env(payload)
    assert env["LOTE"] == lote and env["FICA"] == fica and env["LIGADO"] == "1"
    assert ("APAGA" in env) == (mode is None)
    assert os.environ["FICA"] == "servidor" and "LOTE" not in os.environ, "o servidor não muda"
    assert ("FICA" in kept) == (mode is None) and "LOTE" in applied
    assert task_server.task_env(_TASK) == (None, [], [])


@patch('task_server.threading.Thread')
@patch('task_server.task_executing', False)
def test_task_with_env_is_accepted_and_logs_names_only(mock_thread, client, capsys):
    payload = {**_TASK, "env": {"LOTE": "42", "SENHA_PORTAL": "valor-secreto-123"}}
    response = client.post('/task', data=json.dumps(payload), content_type='application/json')
    assert response.status_code == 202
    out = capsys.readouterr().out
    assert "Task env: 2 variable(s): LOTE, SENHA_PORTAL" in out
    assert "valor-secreto-123" not in out and "valor-secreto-123" not in response.get_data(as_text=True)
    script_env = mock_thread.call_args.kwargs["args"][3]
    assert script_env["LOTE"] == "42" and script_env["SENHA_PORTAL"] == "valor-secreto-123"


@patch('task_server.task_executing', False)
def test_task_with_bad_env_is_refused(client):
    response = client.post('/task', data=json.dumps({**_TASK, "env": {"USE_VNC": "1", "SENHA": "nao-mostra"}}),
                           content_type='application/json')
    body = response.get_data(as_text=True)
    assert response.status_code == 400 and "USE_VNC" in body and "nao-mostra" not in body
    assert task_server.task_executing is False


_SERVER_WITH_ENV = """
import sys, threading
sys.path.insert(0, {app!r})
import task_server

def fake_download(url, destination):
    with open(destination, "w") as f:
        f.write("import os; print('LOTE=' + os.environ['LOTE'], 'SENHA=' + os.environ['SENHA_PORTAL'], "
                "'RUN=' + os.environ['WORKER_RUN_ID'][:4])")
    return True

task_server.download_file = fake_download
task_server.time.sleep = lambda _s: None
env, _, _ = task_server.task_env({{"env": {{"LOTE": "42", "SENHA_PORTAL": "valor-secreto-123"}}}})
threading.Thread(target=task_server.download_and_execute_script,
                 args=("https://x/{name}", "{name}", None, env), daemon=True).start()
threading.Event().wait(30)
"""


def test_task_env_reaches_the_script_and_secrets_are_masked(tmp_path):
    import pathlib
    app_dir = str(pathlib.Path(task_server.__file__).resolve().parent)
    name = f"tarefa_env_{tmp_path.name}.py"
    try:
        result = subprocess.run([sys.executable, "-c", _SERVER_WITH_ENV.format(app=app_dir, name=name)],
                                capture_output=True, text=True, timeout=25,
                                env={**os.environ, "RESOURCE_SUMMARY": "0", "WORKER_TIMEOUT": "20"})
    finally:
        pathlib.Path("/tmp", name).unlink(missing_ok=True)
    assert "LOTE=42" in result.stdout and "SENHA=***" in result.stdout and "RUN=" in result.stdout, result
    assert "valor-secreto-123" not in result.stdout + result.stderr


@pytest.mark.parametrize("mode", ["off", "minify", "compiled"])
@pytest.mark.parametrize("with_env", [False, True])
def test_standby_private_download(tmp_path, mode, with_env):
    from pathlib import Path
    name = f"private_{tmp_path.name}.py"
    script = """import os
assert not {'SCRIPT_URL','HELPER_URLS','CHROME_PROFILE_URL'}.intersection(os.environ)
print('PRIVATE-OK')
"""
    child = _SERVER_AFTER_TASK.format(app=str(Path(task_server.__file__).parent), name=name, script=script)
    if with_env:
        child = child.replace('daemon=True', 'kwargs={"script_env": task_server.os.environ.copy()}, daemon=True')
    env = dict(os.environ, SCRIPT_PROTECTION=mode, SCRIPT_HIDE_URLS="1", SCRIPT_CLEANUP="1",
               RESOURCE_SUMMARY="0", HELPER_URLS="https://x/SECRET", CHROME_PROFILE_URL="https://x/SECRET")
    result = subprocess.run([sys.executable, "-c", child], capture_output=True, text=True, timeout=25, env=env)
    assert result.returncode == 0 and "PRIVATE-OK" in result.stdout, result
    assert "SECRET" not in result.stdout + result.stderr
    assert not Path("/tmp", name).exists() and not Path("/tmp", name + "c").exists()


@pytest.mark.parametrize("script,expected", [
    ("raise SystemExit(7)", "exit code: 7"),
    ("import time; time.sleep(30)", "timed out"),
])
def test_cleanup_after_standby_failure(tmp_path, script, expected):
    from pathlib import Path
    name = f"failed_{tmp_path.name}.py"
    child = _SERVER_AFTER_TASK.format(app=str(Path(task_server.__file__).parent), name=name, script=script)
    result = subprocess.run([sys.executable, "-c", child], capture_output=True, text=True, timeout=15,
                            env=dict(os.environ, SCRIPT_CLEANUP="1", WORKER_TIMEOUT="1", RESOURCE_SUMMARY="0"))
    assert result.returncode == 0 and expected in result.stdout, result
    assert not Path("/tmp", name).exists()


# --- resultado da tarefa: run_id, GET /task/<run_id>, GET /tasks -----------------------------------------

@patch('task_server.threading.Thread')
def test_accepted_task_can_be_read_right_away(mock_thread, client):
    body = {"script_url": "https://x/a.py", "script_name": "a.py"}
    with patch('task_server.TASK_AUTH_TOKEN', ''), patch('task_server.task_executing', False):
        accepted = client.post('/task', json=body).get_json()
        result = client.get(accepted["status_url"])
        listed = client.get('/tasks').get_json()["tasks"]
    assert mock_thread.call_args.kwargs["args"][-1] == accepted["run_id"]
    assert result.status_code == 200 and result.get_json()["estado"] == "executando"
    assert [t["run_id"] for t in listed] == [accepted["run_id"]]


def test_task_result_needs_the_token_and_a_known_id(client):
    path = "/task/00000000-0000-4000-8000-000000000000"
    with patch('task_server.TASK_AUTH_TOKEN', 'segredo'):
        assert client.get(path).status_code == 401 and client.get('/tasks').status_code == 401
        headers = {"Authorization": "Bearer segredo"}
        assert client.get(path, headers=headers).status_code == 404
        assert client.get("/task/..%2F..%2Fetc%2Fpasswd", headers=headers).status_code == 404


@pytest.mark.parametrize("script, timeout, expected", [
    ("print('FEITO')", "20", {"exit_code": 0, "causa": "ok", "log": "FEITO"}),
    ("print('ANTES'); raise ValueError('ruim')", "20", {"exit_code": 1, "causa": "falha", "log": "ANTES"}),
    ("import time; print('PRESO', flush=True); time.sleep(30)", "1",
     {"exit_code": 124, "causa": "tempo_esgotado", "log": "PRESO"}),
])
def test_result_is_on_disk_when_the_server_exits(tmp_path, script, timeout, expected):
    import pathlib
    app_dir = str(pathlib.Path(task_server.__file__).resolve().parent)
    name = f"registro_{tmp_path.name}.py"
    child = _SERVER_AFTER_TASK.format(app=app_dir, script=script, name=name)
    page_file = tmp_path / "pagina.json"
    child = child.replace("task_server.download_file = fake_download",
                          f"task_server.download_file = fake_download; task_server.PAGE_FILE = {str(page_file)!r}")
    try:
        result = subprocess.run([sys.executable, "-c", child], capture_output=True, text=True, timeout=25,
                                env={**os.environ, "RESOURCE_SUMMARY": "0", "WORKER_TIMEOUT": timeout})
    finally:
        pathlib.Path("/tmp", name).unlink(missing_ok=True)
    assert result.returncode == 0, result.stdout + result.stderr  # o servidor sai com 0 como sempre
    record = json.loads(next((tmp_path / "runs").glob("*.json")).read_text())
    assert {k: record[k] for k in expected} == expected and record["estado"] == "concluido"
    assert f"GET /task/{record['run_id']}" in result.stdout and not page_file.exists()
    if expected["causa"] == "falha":
        assert record["erro"]["tipo"] == "ValueError" and record["erro"]["linha"] == 1
        assert "ValueError: ruim" in record["stderr"]


def test_failed_download_is_recorded(monkeypatch, tmp_path):
    monkeypatch.setattr(task_server, "download_file", lambda url, destination: False)
    monkeypatch.setattr(task_server, "PAGE_FILE", str(tmp_path / "p.json"))
    monkeypatch.setenv("SCRIPT_PROTECTION", "off")
    for name in ("WORKER_PAGE_FILE", "WORKER_RUN_ID", "SCRIPT_URL"):
        monkeypatch.delenv(name, raising=False)
    task_server.download_and_execute_script("https://x/tok-secreto-9/a.py", "a.py")
    text = next((tmp_path / "runs").glob("*.json")).read_text()
    assert json.loads(text)["causa"] == "download_falhou" and "tok-secreto-9" not in text
