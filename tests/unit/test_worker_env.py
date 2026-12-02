"""Testes rápidos (host) do image/app/worker_env.py: variáveis de ambiente vindas de um JSON.

O caminho completo (container saindo com 78, URL depois do relay, modo preencher x substituir com o
entrypoint de verdade) roda no portão (cenário ``env_json`` do scripts/test-image.sh)."""

import base64
import http.server
import json
import threading

import pytest

import worker_env as wenv


@pytest.fixture
def env(monkeypatch, tmp_path):
    for name in ("WORKER_ENV_JSON", "WORKER_ENV_FILE", "WORKER_ENV_URL", "WORKER_ENV_URL_FILE",
                 "WORKER_ENV_MODE", "WORKER_ENV_GIVEN", "WORKER_ENV_TIMEOUT", "EGRESS_PROXY_URL",
                 "EGRESS_PROXY_URL_FILE", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(wenv, "SOURCES_FILE", tmp_path / "worker-env.json")
    return monkeypatch


def load(tmp_path, stage="local"):
    out = tmp_path / "records"
    rc = wenv.main(["load", "--stage", stage, "--out", str(out)])
    if rc != 0:
        return rc, None
    raw = out.read_bytes().split(b"\0")[:-1]
    records = {}
    for item in raw:
        if item.startswith(b"?"):  # "guarde o valor de antes" (ver test_url_records_remember_*)
            continue
        name, sep, value = item.decode().partition("=")
        records[name] = value if sep else None
    return rc, records


# --- leitura e validação ----------------------------------------------------------------------

def test_reads_json_and_base64():
    data = {"CLIENTE_ID": "42", "USE_XVFB": 1}
    assert wenv.parse_text(json.dumps(data), "x") == data
    encoded = base64.b64encode(json.dumps(data).encode()).decode()
    assert wenv.parse_text(encoded, "x") == data
    assert wenv.parse_text(base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("="), "x") == data


@pytest.mark.parametrize("text, message", [
    ("", "vazio"), ("[1, 2]", "não é um objeto"), ('{"A": 1', "JSON inválido"), ("abc", "não é um objeto"),
    ('"texto"', "não é um objeto"), ("[]", "não é um objeto"),
])
def test_rejects_what_is_not_an_object(text, message):
    with pytest.raises(wenv.ConfigError, match=message):
        wenv.parse_text(text, "WORKER_ENV_JSON")


def test_rejects_too_big():
    with pytest.raises(wenv.ConfigError, match="maior que"):
        wenv.parse_text(json.dumps({"A": "x" * (wenv.MAX_BYTES + 10)}), "x")


@pytest.mark.parametrize("value, text", [
    ("abc", "abc"), (7, "7"), (1.5, "1.5"), (2.0, "2"), (True, "1"), (False, "0"), (None, None),
    ("linha 1\nlinha 2 = x", "linha 1\nlinha 2 = x"), ("", ""),
])
def test_values_become_text(value, text):
    assert wenv.to_text("X", value) == text


@pytest.mark.parametrize("value, message", [
    ({"a": 1}, "objeto"), ([1], "lista"), ("a\x00b", "NUL"), (float("nan"), "número inválido"),
])
def test_rejects_values_that_are_not_variables(value, message):
    with pytest.raises(wenv.ConfigError, match=message):
        wenv.to_text("X", value)


@pytest.mark.parametrize("name", ["minusculo", "1ABC", "A-B", "A B", "", "Á"])
def test_rejects_bad_names(name):
    with pytest.raises(wenv.ConfigError, match="maiúsculas"):
        wenv.check_name(name, "local")


@pytest.mark.parametrize("name", ["PATH", "HOME", "LD_PRELOAD", "PYTHONPATH", "PYTHONSTARTUP", "BASH_ENV",
                                  "WORKER_ENV_URL", "WORKER_ENV_MODE", "HTTPS_PROXY", "JAVA_TOOL_OPTIONS",
                                  "WORKER_RUN_ID", "WORKER_EXEC_DEADLINE", "WORKER_RESULT_FILE", "XDG_SESSION_TYPE"])
def test_rejects_system_and_image_variables(name):
    with pytest.raises(wenv.ConfigError, match="não pode vir do JSON"):
        wenv.check_name(name, "local")


@pytest.mark.parametrize("name", ["EGRESS_PROXY_URL", "EGRESS_REQUIRED", "DISPLAY", "FIREFOX_PROFILE_DIR"])
def test_url_cannot_bring_what_startup_already_used(name):
    wenv.check_name(name, "local")  # pelo JSON/arquivo pode
    with pytest.raises(wenv.ConfigError, match="já usada"):
        wenv.check_name(name, "url")


@pytest.mark.parametrize("name, good, bad", [
    ("USE_XVFB", "1", "sim"), ("WORKER_LOOP", "0", "2"), ("WORKER_MODE", "standby", "push"),
    ("WORKER_TIMEOUT", "30m", "30 min"), ("WORKER_DEADLINE_SECS", "", "1x"), ("WORKER_STOP_EXIT_CODE", "143", "256"),
    ("WORKER_IDLE_EXIT_CODE", "", "-1"), ("TASK_SERVER_PORT", "8080", "0"), ("SCRIPT_URL", "https://x/a.py", "ftp://x"),
    ("HELPER_URLS", "https://x/a.py, https://x/b.py", "https://x/a.py,arquivo"), ("SCRIPT_SHA256", "a" * 64, "abc"),
    ("PJEOFFICE_JAVA_XMX", "512m", "512"), ("RESOURCE_SAMPLE_SECS", "0.5", "meio"), ("LOG_MAX_MB", "10", "-1"),
])
def test_image_variables_are_checked(name, good, bad):
    wenv.check_format(name, good)
    with pytest.raises(wenv.ConfigError, match=f"{name}: valor incompatível"):
        wenv.check_format(name, bad)


def test_script_variables_pass_as_they_are():
    assert wenv.validate({"CLIENTE": "qualquer coisa", "LIMITE": 10, "ATIVO": True}, "local", "preencher") == {
        "CLIENTE": "qualquer coisa", "LIMITE": "10", "ATIVO": "1"}


def test_null_only_with_substituir():
    assert wenv.validate({"A": None}, "local", "substituir") == {"A": None}
    with pytest.raises(wenv.ConfigError, match="substituir"):
        wenv.validate({"A": None}, "local", "preencher")


def test_preencher_keeps_what_was_given_and_substituir_wins():
    values = {"USE_XVFB": "1", "CLIENTE": "x"}
    assert wenv.plan(values, {"USE_XVFB"}, "preencher", "local") == ({"CLIENTE": "x"}, ["USE_XVFB"])
    assert wenv.plan(values, {"USE_XVFB"}, "substituir", "local") == (values, [])


def test_url_follows_derived_defaults():
    apply, _ = wenv.plan({"PJEOFFICE_CONFIG_DIR": "/dados/pje"}, set(), "preencher", "url")
    assert apply["PJEOFFICE_CONFIG_FILE"] == "/dados/pje/pjeoffice-pro.config"
    apply, _ = wenv.plan({"PJEOFFICE_CONFIG_DIR": "/dados/pje"}, {"PJEOFFICE_CONFIG_FILE"}, "preencher", "url")
    assert "PJEOFFICE_CONFIG_FILE" not in apply


# --- load (o que o entrypoint chama) ------------------------------------------------------------

def test_load_inline_and_file(env, tmp_path, capsys):
    path = tmp_path / "env.json"
    path.write_text(json.dumps({"CLIENTE": "do-arquivo", "LOTE": "7", "SENHA_PORTAL": "s3cr3t-valor"}))
    env.setenv("WORKER_ENV_FILE", str(path))
    env.setenv("WORKER_ENV_JSON", json.dumps({"CLIENTE": "do-json", "USE_XVFB": True}))
    env.setenv("WORKER_ENV_GIVEN", " USE_XVFB PATH ")
    rc, records = load(tmp_path)
    assert rc == 0
    assert records == {"CLIENTE": "do-json", "LOTE": "7", "SENHA_PORTAL": "s3cr3t-valor"}
    err = capsys.readouterr().err
    assert "3 variável(is)" in err and "USE_XVFB" in err and "mantida" in err
    assert "s3cr3t-valor" not in err and "do-json" not in err, "o log só mostra nomes"
    sources = json.loads(wenv.SOURCES_FILE.read_text())
    assert sources["origem"] == {"CLIENTE": "WORKER_ENV_JSON", "LOTE": "WORKER_ENV_FILE",
                                 "SENHA_PORTAL": "WORKER_ENV_FILE"}
    assert "s3cr3t-valor" not in wenv.SOURCES_FILE.read_text()


def test_load_substituir_overrides_and_unsets(env, tmp_path):
    env.setenv("WORKER_ENV_MODE", "substituir")
    env.setenv("WORKER_ENV_JSON", json.dumps({"USE_XVFB": 1, "VELHA": None}))
    env.setenv("WORKER_ENV_GIVEN", "USE_XVFB VELHA")
    assert load(tmp_path) == (0, {"USE_XVFB": "1", "VELHA": None})


@pytest.mark.parametrize("payload, mode, message", [
    ('{"USE_XVFB": "sim"}', "", "USE_XVFB: valor incompatível"),
    ('{"PATH": "/tmp"}', "", "PATH"),
    ('{"A": [1]}', "", "lista"),
    ("{nada", "", "JSON inválido"),
    ('{"A": 1}', "trocar", "WORKER_ENV_MODE=trocar"),
])
def test_load_fails_with_78_and_never_shows_values(env, tmp_path, capsys, payload, mode, message):
    env.setenv("WORKER_ENV_JSON", payload)
    if mode:
        env.setenv("WORKER_ENV_MODE", mode)
    rc, _ = load(tmp_path)
    err = capsys.readouterr().err
    assert rc == 78 and message in err, err
    assert "/tmp" not in err and "sim" not in err, "valores nunca aparecem nas mensagens"


def test_load_missing_file_fails(env, tmp_path, capsys):
    env.setenv("WORKER_ENV_FILE", str(tmp_path / "nao-existe.json"))
    assert load(tmp_path)[0] == 78
    assert "WORKER_ENV_FILE" in capsys.readouterr().err


def test_check_command(tmp_path, capsys):
    path = tmp_path / "env.json"
    path.write_text('{"EGRESS_PROXY_URL": "socks5://u:p@relay:1080", "CLIENTE": "x"}')
    assert wenv.main(["check", str(path)]) == 0
    assert wenv.main(["check", str(path), "--url"]) == 78
    out = capsys.readouterr().out
    assert "✅ 2 variável(is)" in out and "já usada" in out and "u:p" not in out


# --- URL ------------------------------------------------------------------------------------------

class Handler(http.server.BaseHTTPRequestHandler):
    responses: list = []
    hits: list = []

    def do_GET(self):  # noqa: N802
        Handler.hits.append(self.path)
        status, body = Handler.responses.pop(0) if Handler.responses else (200, b'{"CLIENTE": "url"}')
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def server(env):
    httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    Handler.responses, Handler.hits = [], []
    env.setattr(wenv.time, "sleep", lambda _s: None)
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def test_url_downloads_and_retries(env, server, tmp_path, capsys):
    Handler.responses = [(503, b"ocupado"), (200, b'{"CLIENTE": "url", "USE_VNC": true}')]
    env.setenv("WORKER_ENV_URL", f"{server}/env/TOKEN-SECRETO.json")
    env.setenv("WORKER_ENV_GIVEN", "PATH")
    assert load(tmp_path, "url") == (0, {"CLIENTE": "url", "USE_VNC": "1"})
    assert len(Handler.hits) == 2
    assert "TOKEN-SECRETO" not in capsys.readouterr().err


def test_url_404_does_not_retry_and_fails(env, server, tmp_path, capsys):
    Handler.responses = [(404, b"")]
    env.setenv("WORKER_ENV_URL", f"{server}/env/TOKEN-SECRETO.json")
    assert load(tmp_path, "url")[0] == 78
    err = capsys.readouterr().err
    assert len(Handler.hits) == 1 and "HTTP 404" in err and "TOKEN-SECRETO" not in err


def test_url_file_and_url_stage_rules(env, server, tmp_path):
    Handler.responses = [(200, b'{"EGRESS_PROXY_URL": "socks5://relay:1080"}')]
    url_file = tmp_path / "url"
    url_file.write_text(f"{server}/env.json\n")
    env.setenv("WORKER_ENV_URL_FILE", str(url_file))
    assert load(tmp_path, "url")[0] == 78


def test_url_never_leaves_directly_with_relay_down(env, server, tmp_path, capsys):
    env.setenv("WORKER_ENV_URL", f"{server}/env.json")
    env.setenv("EGRESS_PROXY_URL", "socks5://relay:1080")
    assert load(tmp_path, "url")[0] == 78
    assert Handler.hits == [] and "relay" in capsys.readouterr().err


# --- WORKER_ENV_REFRESH e "env" das tarefas do standby -----------------------------------------------

def test_url_records_remember_only_what_changes_each_iteration(env, server, tmp_path):
    """``?NOME`` antes das variáveis de cada iteração (o bash guarda o valor de antes da URL); as que só
    valem na partida não precisam."""
    Handler.responses = [(200, b'{"LOTE": "1", "USE_VNC": true, "PJEOFFICE_JAVA_XMX": "512m"}')]
    env.setenv("WORKER_ENV_URL", f"{server}/env.json")
    out = tmp_path / "records"
    assert wenv.main(["load", "--stage", "url", "--out", str(out)]) == 0
    assert out.read_bytes().split(b"\0")[:-1] == [b"?LOTE", b"LOTE=1", b"USE_VNC=1", b"PJEOFFICE_JAVA_XMX=512m"]


def test_refresh_keeps_startup_variables_and_warns_when_they_change(env, server, tmp_path, capsys):
    Handler.responses = [(200, b'{"LOTE": "2", "USE_VNC": false, "SCREEN_WIDTH": 1366, "WORKER_TIMEOUT": "5m"}')]
    env.setenv("WORKER_ENV_URL", f"{server}/env.json")
    env.setenv("USE_VNC", "1")
    env.setenv("SCREEN_WIDTH", "1366")
    assert load(tmp_path, "refresh") == (0, {"LOTE": "2", "WORKER_TIMEOUT": "5m"})
    err = capsys.readouterr().err
    assert "1 variável(is) que só vale(m) na partida" in err and "USE_VNC" in err and "SCREEN_WIDTH" not in err


def test_refresh_follows_the_url_stage_rules(env, server, tmp_path):
    Handler.responses = [(200, b'{"EGRESS_PROXY_URL": "socks5://relay:1080"}')]
    env.setenv("WORKER_ENV_URL", f"{server}/env.json")
    assert load(tmp_path, "refresh") == (78, None)


def test_startup_only():
    assert all(wenv.startup_only(n) for n in ("USE_XVFB", "SCREEN_WIDTH", "VNC_PORT", "PJEOFFICE_JAVA_XMX",
                                             "WORKER_MODE", "WORKER_LOOP", "LOG_POST_URL", "PREFLIGHT_URLS"))
    assert not any(wenv.startup_only(n) for n in ("SCRIPT_URL", "WORKER_TIMEOUT", "LOTE", "A1_PFX_URL",
                                                 "PING_URL", "SCREENSHOT_ON_FAIL"))


def test_task_environment(env):
    environ = {"FICA": "servidor", "APAGA": "x", "PATH": "/usr/bin"}
    result, applied, kept = wenv.task_environment({"LOTE": 3, "FICA": "t", "VALOR": 1.5}, "", environ)
    assert result == {"FICA": "servidor", "APAGA": "x", "PATH": "/usr/bin", "LOTE": "3", "VALOR": "1.5"}
    assert applied == ["LOTE", "VALOR"] and kept == ["FICA"]
    result, applied, _ = wenv.task_environment({"FICA": "t", "APAGA": None}, "substituir", environ)
    assert result == {"FICA": "t", "PATH": "/usr/bin"} and environ["APAGA"] == "x"
    for bad in ({"USE_XVFB": "1"}, {"WORKER_TIMEOUT": "1"}, {"HELPER_URLS": ""}, {"TASK_PAYLOAD_FILE": "/x"},
                {"WORKER_RESULT_FILE": "/x"}):
        with pytest.raises(wenv.ConfigError):
            wenv.task_environment(bad, "", environ)


def test_preflight_urls_format():
    wenv.check_format("PREFLIGHT_URLS", "https://a.jus.br, https://b.gov.br http://c")
    with pytest.raises(wenv.ConfigError):
        wenv.check_format("PREFLIGHT_URLS", "a.jus.br")
