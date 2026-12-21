"""Página da falha: o que não precisa de browser (máscara, erro, processos, arquivos, hook). Com browser: tests/image."""

import json
import os
import subprocess
import sys

import pytest

import page_summary as ps

PAGE = {"url": "https://tj.example/consulta", "titulo": "T", "elementos": [{"seletor": "#a"}]}


@pytest.fixture
def page_file(tmp_path, monkeypatch):
    path = tmp_path / "pagina.json"
    monkeypatch.setenv("WORKER_PAGE_FILE", str(path))
    return path


@pytest.mark.parametrize("url, expected", [
    ("https://u:senha@tj.example/a/b;jsessionid=ABC123?token=xyz", "https://***@tj.example/a/b?***"),
    ("about:blank", "about:blank"), ("file:///tmp/x.html", "file:///tmp/x.html")])
def test_clean_url(url, expected):
    cleaned = ps._clean_url(url)
    assert not any(secret in cleaned for secret in ("senha", "ABC123", "xyz"))
    assert cleaned.split("?")[0] == expected.split("?")[0]


def test_remember_masks_secrets_and_keeps_the_last_pages(page_file, monkeypatch):
    monkeypatch.setenv("PORTAL_SENHA", "valor-secreto-123")
    for n in range(5):
        ps.remember([{"url": f"https://x/{n}", "texto": "sua senha é valor-secreto-123"}])
    data = json.loads(page_file.read_text())
    assert [p["url"] for p in data["paginas"]] == ["https://x/2", "https://x/3", "https://x/4"]
    assert "valor-secreto-123" not in page_file.read_text()


def test_nothing_is_written_without_page_file(monkeypatch, tmp_path):
    monkeypatch.delenv("WORKER_PAGE_FILE", raising=False)
    ps.remember([PAGE], ValueError("x"))
    assert ps.collect(live=False) is None and list(tmp_path.glob("*.json")) == []


def test_describe_error_points_to_the_script_line(tmp_path):
    script = tmp_path / "meu.py"
    script.write_text("import json\n\ndef f():\n    json.loads('{')\n")
    scope = {}
    exec(compile(script.read_text(), str(script), "exec"), scope)
    try:
        scope["f"]()
    except ValueError as exc:
        exc.args = (exc.args[0] + "\nStacktrace:\n#0 0x55 <unknown>",)
        error = ps.describe_error(exc)
    assert (error["tipo"], error["arquivo"], error["linha"]) == ("JSONDecodeError", str(script), 4)
    assert "Stacktrace" not in error["mensagem"]


def test_exit_is_not_an_error(page_file):
    ps.remember([PAGE], SystemExit(3))
    assert "erro" not in json.loads(page_file.read_text())


def _process(proc, pid, exe, *args):
    entry = proc / str(pid)
    entry.mkdir(parents=True)
    (entry / "exe").symlink_to(exe)
    (entry / "cmdline").write_bytes(b"\0".join(a.encode() for a in args) + b"\0")


def test_chrome_ports(tmp_path):
    proc, profile = tmp_path / "proc", tmp_path / "perfil"
    profile.mkdir()
    (profile / "DevToolsActivePort").write_text("41000\n/devtools/browser/x\n")
    _process(proc, 10, "/opt/chrome/chrome", "/usr/local/bin/google-chrome", "--remote-debugging-port=9222")
    _process(proc, 11, "/opt/chrome/chrome", "chrome", "--type=renderer", "--remote-debugging-port=9222")
    _process(proc, 12, "/opt/chrome/chrome", "chrome", "--remote-debugging-port=0", f"--user-data-dir={profile}")
    _process(proc, 13, "/usr/bin/python3", "python3", "--remote-debugging-port=9333")
    _process(proc, 14, "/opt/chrome/chrome", "chrome", "--no-sandbox")
    assert ps.chrome_ports(proc) == [41000, 9222]


def test_before_quit_never_breaks_the_script(page_file):
    class Broken:
        @property
        def capabilities(self):
            raise RuntimeError("sessão perdida")

    ps.before_quit(Broken())
    ps.before_quit(object())  # sem __dict__
    assert not page_file.exists()


def test_unreachable_browser_is_quick(page_file):
    class Driver:
        capabilities = {"goog:chromeOptions": {"debuggerAddress": "127.0.0.1:1"}}

    ps.before_quit(Driver())
    assert not page_file.exists()


def test_keep_moves_the_page_and_prunes(page_file, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ps, "read_open_browsers", lambda: [])
    base = tmp_path / "falhas"
    for n in range(4):
        ps.remember([PAGE], ValueError("dado pessoal"))
        assert ps.main(["keep", "--to", str(base), "--stamp", f"2026122{n}-101010", "--keep", "2"]) == 0
        assert not page_file.exists()
    assert sorted(p.name for p in base.iterdir()) == ["20261222-101010", "20261223-101010"]
    kept = json.loads((base / "20261223-101010" / "pagina.json").read_text())
    assert kept["erro"]["tipo"] == "ValueError" and kept["paginas"][0]["url"] == PAGE["url"]
    out = capsys.readouterr().out
    assert "ValueError · https://tj.example (1 elementos)" in out and "dado pessoal" not in out


def test_keep_without_a_page_says_nothing(page_file, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ps, "read_open_browsers", lambda: [])
    assert ps.main(["keep", "--to", str(tmp_path / "falhas"), "--stamp", "x"]) == 0
    assert capsys.readouterr().out == "" and not (tmp_path / "falhas").exists()


def test_keep_failure_is_only_a_warning(page_file, tmp_path, capsys):
    ps.remember([PAGE])
    blocked = tmp_path / "arquivo"
    blocked.write_text("")
    assert ps.main(["keep", "--to", str(blocked), "--stamp", "x"]) == 0
    assert "não guardada" in capsys.readouterr().out


# --- hook (sitecustomize) --------------------------------------------------------------------------

FAKE_WEBDRIVER = '''
class WebDriver:
    capabilities = {}
    def quit(self):
        """Fecha."""
        print("QUIT")
        return "fechado"
'''


def _run_hooked(tmp_path, app_dir, script, page_file=True):
    package = tmp_path / "lib" / "selenium" / "webdriver" / "remote"
    package.mkdir(parents=True)
    for folder in (package, package.parent, package.parent.parent):
        (folder / "__init__.py").write_text("")
    (package / "webdriver.py").write_text(FAKE_WEBDRIVER)
    job = tmp_path / "job.py"
    job.write_text(script)
    env = {**os.environ, "PYTHONPATH": f"{app_dir / 'hooks'}:{app_dir}:{tmp_path / 'lib'}"}
    env.pop("WORKER_PAGE_FILE", None)
    target = tmp_path / "pagina.json"
    if page_file:
        env["WORKER_PAGE_FILE"] = str(target)
    result = subprocess.run([sys.executable, str(job)], capture_output=True, text=True, timeout=30, env=env)
    return result, (json.loads(target.read_text()) if target.exists() else None)


IMPORT = "from selenium.webdriver.remote.webdriver import WebDriver\n"


def test_hook_keeps_quit_as_it_was_and_records_the_error(tmp_path, app_dir):
    result, data = _run_hooked(tmp_path, app_dir, IMPORT + "d = WebDriver()\ntry:\n    1 / 0\nfinally:\n"
                               "    print(d.quit(), WebDriver.quit.__doc__)\n")
    assert result.returncode == 1 and result.stdout.split() == ["QUIT", "fechado", "Fecha."]
    assert "ZeroDivisionError" in result.stderr
    assert (data["erro"]["tipo"], data["erro"]["linha"]) == ("ZeroDivisionError", 4)


@pytest.mark.parametrize("script, page_file", [
    (IMPORT + "WebDriver().quit()\nraise SystemExit(5)\n", True), (IMPORT + "WebDriver().quit()\nraise SystemExit(5)\n", False),
    ("import sys\nassert not any('selenium' in m for m in sys.modules)\nraise SystemExit(5)\n", True)])
def test_hook_does_not_change_exit_code_or_output(tmp_path, app_dir, script, page_file):
    result, data = _run_hooked(tmp_path, app_dir, script, page_file)
    assert result.returncode == 5 and result.stderr == "" and data is None
    assert result.stdout == ("QUIT\n" if "quit" in script else "")
