"""Prevenção de falhas e autorrecuperação: valores inválidos, serviços de apoio que não sobem, download que não vai
melhorar, script vazio, limpeza de perfis temporários e loop que só falha. A versão com Xvfb e Chrome de verdade
está no portão (scenario_self_healing e scenario_loop_cleanup)."""

import re
import subprocess

import pytest

import script_downloader as sd
import task_server
from conftest import ENTRYPOINT, REPO_ROOT
from test_entrypoint import _function_body, _run_function

TEXT = ENTRYPOINT.read_text(encoding="utf-8")


# --- valores inválidos ---------------------------------------------------------------

@pytest.mark.parametrize("name, value, default", [
    ("WORKER_RESTART_DELAY", "2min", "120"),    # o sleep falhava na hora: loop sem pausa
    ("WORKER_TIMEOUT", "1hora", "3600"),        # o timeout nunca rodava o script (exit 125)
    ("WORKER_KILL_AFTER", "-5", "30"),
])
def test_invalid_duration_goes_back_to_the_default(tmp_path, name, value, default):
    env = {"WORKER_TIMEOUT": "10m", "WORKER_KILL_AFTER": "5s", "WORKER_RESTART_DELAY": "1.5", "WORKER_MODE": "pull"}
    result = _run_function(tmp_path, ["check_env_values"],
                           'check_env_values; echo "$WORKER_TIMEOUT|$WORKER_KILL_AFTER|$WORKER_RESTART_DELAY"',
                           env={**env, name: value})
    assert result.returncode == 0, result.stderr
    assert f"{name} is not a duration" in result.stdout and result.stdout.count("⚠️") == 1
    expected = {**env, name: default}
    assert result.stdout.splitlines()[-1] == "|".join(
        expected[n] for n in ("WORKER_TIMEOUT", "WORKER_KILL_AFTER", "WORKER_RESTART_DELAY"))


def test_flags_that_are_not_0_or_1_are_reported_but_stay_off(tmp_path):
    env = {"WORKER_TIMEOUT": "60", "WORKER_KILL_AFTER": "5", "WORKER_RESTART_DELAY": "1", "WORKER_MODE": "loop",
           "WORKER_LOOP": "true", "USE_XVFB": "1", "USE_VNC": "0", "USE_NOVNC": ""}
    result = _run_function(tmp_path, ["check_env_values"], 'check_env_values; echo "$WORKER_LOOP"', env=env)
    warnings = [line for line in result.stdout.splitlines() if "⚠️" in line]
    assert len(warnings) == 2 and "WORKER_LOOP only accepts 1 or 0" in warnings[0] and "WORKER_MODE" in warnings[1]
    assert result.stdout.splitlines()[-1] == "true"  # não passa a ligar: quem usava assim continua como estava


def test_values_are_checked_after_the_env_url_and_before_the_services():
    main = _function_body(TEXT, "main")
    assert main.index("check_env_values") < main.index("setup_directories") < main.index("start_xvfb")


@pytest.mark.parametrize("value, seconds", [
    ("3600", 3600), ("90s", 90), ("30m", 1800), ("2h", 7200), ("1d", 86400), ("1.5m", 90),
    ("1hora", 3600), ("", 3600), (None, 3600), ("-1", 3600)])
def test_standby_accepts_the_same_durations_as_the_loop(value, seconds):
    assert task_server.duration_seconds(value) == seconds


# --- serviços de apoio -----------------------------------------------------------------

def test_optional_service_failure_does_not_stop_the_worker(tmp_path):
    prelude = "set -e\nquebra() { false; echo AINDA; return 1; }\nsobe() { echo SUBIU; }\n"
    result = _run_function(tmp_path, ["optional_service"],
                           "optional_service VNC quebra; optional_service noVNC sobe; echo SCRIPT-RODA", prelude=prelude)
    assert result.returncode == 0 and "SCRIPT-RODA" in result.stdout and "SUBIU" in result.stdout
    assert "Continuing without VNC" in result.stdout and "Continuing without noVNC" not in result.stdout


@pytest.mark.parametrize("service, program", [("start_vnc", "x11vnc -display"), ("start_novnc", "/websockify --web")])
def test_a_port_in_use_is_noticed_before_starting(service, program):
    """Com IPv6 e só a porta IPv4 ocupada, o x11vnc subia em [::] e o log dizia que o VNC estava no ar."""
    body = _function_body(TEXT, service)
    assert body.index("if port_open") < body.index(program)


def test_vnc_never_reopens_without_the_password(tmp_path):
    """Porta ocupada na primeira partida, livre quando a tela é refeita: o VNC sobe com a senha."""
    body = _function_body(TEXT, "start_vnc").replace("/tmp/.x11vnc-passwd", str(tmp_path / "pw"))
    script = tmp_path / "t.sh"
    script.write_text("log_timestamp() { echo '[t]'; }\nps() { :; }\npgrep() { echo 1; }\nBUSY=0\n"
                      "port_open() { return $BUSY; }\nx11vnc() { echo \"X11VNC $*\"; }\nVNC_PASSWORD_KEPT=''\n"
                      f"start_vnc() {{\n{body}}}\nstart_vnc || echo FALHOU\nBUSY=1\nstart_vnc\n"
                      "echo \"ambiente: $(env | grep -c S3nha)\"\n")
    out = subprocess.run(["bash", str(script)], capture_output=True, text=True, env={
        "PATH": "/usr/bin:/bin", "USE_VNC": "1", "USE_XVFB": "1", "VNC_PASSWORD": "S3nha", "DISPLAY": ":99",
        "VNC_VIEW_ONLY": "0"}).stdout
    assert out.index("FALHOU") < out.index("X11VNC") and out.count("X11VNC") == 1
    assert "-passwdfile" in out and "-nopw" not in out and "S3nha" not in out and "ambiente: 0" in out


def test_only_the_display_is_mandatory():
    main = _function_body(TEXT, "main")
    for service in ("start_vnc", "start_novnc", "start_screen_recording"):
        lines = [line for line in main.splitlines() if service in line]
        assert lines and all("optional_service" in line for line in lines), service
    assert "optional_service" not in next(line for line in main.splitlines() if "start_xvfb" in line)


@pytest.mark.parametrize("service", ["start_xvfb", "start_openbox", "start_vnc", "start_novnc", "wait_pjeoffice"])
def test_services_wait_for_readiness_not_for_a_fixed_time(service):
    """Os sleeps fixos somavam ~6 s em cada partida."""
    assert not re.search(r"^\s*sleep [1-9]", _function_body(TEXT, service), re.M)


@pytest.mark.parametrize("wait, answers, message", [
    ("5", True, "✅ PJeOffice answering"), ("1", False, "did not answer"), ("0", False, ""),
    ("abc", True, "not a whole number")])
def test_wait_pjeoffice_only_warns(tmp_path, wait, answers, message):
    result = _run_function(tmp_path, ["wait_pjeoffice"], "wait_pjeoffice; echo SEGUIU",
                           env={"USE_PJEOFFICE": "1", "PJEOFFICE_PID": "1", "PJEOFFICE_WAIT": wait},
                           prelude=f"curl() {{ return {0 if answers else 7}; }}\n")
    assert result.returncode == 0 and "SEGUIU" in result.stdout and message in result.stdout


# --- tela que morre no meio do loop ------------------------------------------------------

DISPLAY_PRELUDE = """
set -e
process_alive() { [ "$1" = "$ALIVE" ]; }
timeout() { shift; "$@"; }
xdpyinfo() { [ -n "$ALIVE" ]; }
sleep() { :; }
pkill() { :; }
wait() { :; }
kill() { echo "kill $*"; }
clear_display_lock() { :; }
start_xvfb() { echo START-XVFB; [ "$COMES_BACK" = 1 ] || return 1; XVFB_PID=77; }
for s in start_openbox start_pjeoffice start_vnc start_novnc start_screen_recording wait_pjeoffice; do
    eval "$s() { echo $s; }"
done
XVFB_OURS=1 XVFB_PID=55 OPENBOX_PID=56 PJEOFFICE_PID="" VNC_PID=58 NOVNC_PID="" FFMPEG_PID=""
"""


@pytest.mark.parametrize("alive, back, started", [("55", "1", False), ("", "1", True), ("", "0", True)])
def test_ensure_display(tmp_path, alive, back, started):
    result = _run_function(tmp_path, ["optional_service", "ensure_display"],
                           'ensure_display; echo "FIM pid=$XVFB_PID"', prelude=DISPLAY_PRELUDE,
                           env={"ALIVE": alive, "COMES_BACK": back, "DISPLAY": ":99", "USE_XVFB": "1",
                                "USE_PJEOFFICE": "0", "USE_SCREEN_RECORDING": "0"})
    out = result.stdout
    assert result.returncode == 0, result.stderr
    assert ("START-XVFB" in out) == started
    assert ("start_openbox" in out and "start_vnc" in out) == (started and back == "1")
    assert out.strip().endswith({"55": "pid=55"}.get(alive, "pid=77" if back == "1" else "pid="))
    if back == "0":
        assert "The display did not come back" in out
    # nunca sinaliza PID 0 (o próprio grupo de processos) nem um PID vazio
    assert not re.search(r"^kill -\w+ (0|)$", out, re.M)


def test_a_display_that_did_not_come_back_is_tried_again(tmp_path):
    result = _run_function(tmp_path, ["optional_service", "ensure_display"],
                           "ensure_display; COMES_BACK=1; ensure_display; echo pid=$XVFB_PID", prelude=DISPLAY_PRELUDE,
                           env={"ALIVE": "", "COMES_BACK": "0", "DISPLAY": ":99", "USE_XVFB": "1",
                                "USE_PJEOFFICE": "0", "USE_SCREEN_RECORDING": "0"})
    assert result.stdout.count("START-XVFB") == 2 and result.stdout.strip().endswith("pid=77")


def test_the_display_is_checked_before_each_iteration():
    loop = _function_body(TEXT, "execute_with_loop")
    assert loop.index("ensure_display") < loop.index("Starting iteration")


# --- perfis temporários -------------------------------------------------------------------

def test_remove_browser_temp_only_removes_browser_profiles(tmp_path):
    tmp, shm = tmp_path / "tmp", tmp_path / "shm"
    profiles = [tmp / "org.chromium.Chromium.AbC123", tmp / "org.chromium.Chromium.scoped_dir.x1",
                tmp / ".org.chromium.Chromium.velho", tmp / "rust_mozprofileXyz", shm / ".com.google.Chrome.z9"]
    kept = [tmp / "tmpabcdefgh", tmp / "tmpdados", tmp / "org.chromium", tmp / "download"]
    for folder in profiles + kept:
        folder.mkdir(parents=True)
    (tmp / "tmpabcdefgh" / "planilha.xlsx").write_text("do script")
    uc = tmp / "tmpk3j_9x2a"
    (uc / "Default").mkdir(parents=True)
    (uc / "Default" / "Preferences").write_text("{}")
    outside = tmp_path / "perfil-do-usuario"
    outside.mkdir()
    (outside / "Local State").write_text("{}")
    (tmp / "tmpsymlink").symlink_to(outside)

    # numa passada só: o tmp_path do pytest também tem /tmp/ no nome
    body = re.sub(r"/dev/shm/|/tmp/", lambda m: f"{shm}/" if "shm" in m.group() else f"{tmp}/",
                  _function_body(TEXT, "remove_browser_temp"))
    assert str(tmp) in body
    script = tmp_path / "t.sh"
    script.write_text(f"set -e\nremove_browser_temp() {{\n{body}}}\nremove_browser_temp\necho FIM\n")
    result = subprocess.run(["bash", str(script)], capture_output=True, text=True)
    assert result.returncode == 0 and "FIM" in result.stdout, result.stderr
    assert not any(p.exists() for p in profiles) and not uc.exists()
    assert all(p.exists() for p in kept) and (outside / "Local State").exists()


# --- download do script ----------------------------------------------------------------------

@pytest.mark.parametrize("codes, attempts, rc", [
    ("5 5 5", 3, 1),         # 404/403/página de login: para na 3ª
    ("5 1 5 0", 4, 0),       # voltou a ser erro de rede no meio: recomeça a contar
    ("1 1 0", 3, 0),
    ("6", 1, 6),             # vazio: quem chama roda o teste de fumaça
    ("3", 1, 1), ("4", 1, 1)])
def test_download_attempts(tmp_path, codes, attempts, rc):
    prelude = (f"CODES=({codes}); N=0\n"
               "mask_url() { echo url; }\nsleep() { :; }\n"
               'python() { local c="${CODES[$N]}"; N=$((N + 1)); return "$c"; }\n')
    result = _run_function(tmp_path, ["download_script_with_retry"],
                           'rc=0; download_script_with_retry u || rc=$?; echo "FIM n=$N rc=$rc"', prelude=prelude)
    assert result.stdout.splitlines()[-1] == f"FIM n={attempts} rc={rc}", result.stdout + result.stderr


@pytest.mark.parametrize("url, download, ran", [
    ("", 0, "smoke_test.py"), ("http://x/a.py", 6, "smoke_test.py"), ("http://x/a.py", 1, "")])
def test_empty_script_runs_the_smoke_test_with_a_warning(tmp_path, url, download, ran):
    prelude = ("mask_url() { echo url; }\n"
               f"download_script_with_retry() {{ return {download}; }}\n"
               'run_measured() { echo "RODOU $*"; }\n')
    result = _run_function(tmp_path, ["download_and_execute"], "download_and_execute", prelude=prelude,
                           env={"SCRIPT_URL": url})
    assert (f"RODOU {ran} python /app/smoke_test.py" in result.stdout) == bool(ran)
    assert ("none of your code runs" in result.stdout) == bool(ran)
    assert result.returncode == (0 if ran else 1)


class _Response:
    def __init__(self, content=b"", status=200):
        self.content, self.status_code = content, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise sd.requests.HTTPError(f"{self.status_code}")


@pytest.mark.parametrize("response, rc", [
    (_Response(b"print('oi')\n"), 0),
    (_Response(b""), sd.EXIT_EMPTY), (_Response(b" \n\t\n"), sd.EXIT_EMPTY),
    (_Response(b"\xef\xbb\xbf\n <!DOCTYPE html><html>"), sd.EXIT_PERMANENT),
    (_Response(b"<HTML><body>login"), sd.EXIT_PERMANENT),
    *[(_Response(b"x", status), sd.EXIT_PERMANENT) for status in (401, 403, 404, 410)],
    *[(_Response(b"x", status), 1) for status in (429, 500, 503)]])
@pytest.mark.parametrize("protection", ["off", "minify", "compiled"])
def test_downloader_exit_codes(tmp_path, monkeypatch, response, rc, protection):
    monkeypatch.setenv("SCRIPT_URL", f"https://x.example/{tmp_path.name}.py")
    monkeypatch.setenv("SCRIPT_PROTECTION", protection)
    for name in ("HELPER_URLS", "SCRIPT_SHA256", "SCRIPT_CLEANUP", "SCRIPT_URL_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sd.requests, "get", lambda url, timeout: response)
    target = tmp_path / "job.py"
    monkeypatch.setattr(sd, "download_main_script", lambda url: (
        sd.protection.prepare(url, target, sd.download_file) if protection != "off"
        else sd.download_file(url, target) and str(target)))
    assert sd.main([]) == rc
    if rc in (1, sd.EXIT_PERMANENT):
        assert not target.exists()


@pytest.mark.parametrize("results, permanent, calls, ok", [
    ([False, True], False, 2, True), ([False, False, False], False, 3, False), ([False], True, 1, False)])
def test_standby_download_retries(monkeypatch, results, permanent, calls, ok):
    seen = []
    monkeypatch.setattr(task_server, "DOWNLOAD_WAITS", (0, 0))
    monkeypatch.setattr(task_server, "download_file", lambda u, d: seen.append(u) or results[len(seen) - 1])
    monkeypatch.setattr(task_server, "is_permanent", lambda url: permanent)
    task_server.stop_requested.clear()
    assert task_server.download_with_retry("https://x/a.py", "a.py") is ok
    assert len(seen) == calls


def test_standby_keeps_the_result_of_a_script_that_prints_latin1():
    """Um byte solto fora do UTF-8 derrubava a leitura da saída e o resultado virava erro do servidor."""
    source = (REPO_ROOT / "image" / "app" / "task_server.py").read_text(encoding="utf-8")
    popen = source[source.index("subprocess.Popen("):]
    assert 'errors="replace"' in popen[:popen.index("start_new_session")]


# --- loop que só falha ---------------------------------------------------------------------------

def test_max_failures_is_off_by_default_and_counts_only_in_a_row():
    loop = _function_body(TEXT, "execute_with_loop")
    assert "export WORKER_MAX_FAILURES=${WORKER_MAX_FAILURES:-0}" in TEXT
    block = loop[loop.index("failures=$((failures + 1))"):]
    block = block[:block.index("iteration=$((iteration + 1))")]
    assert '[ "${WORKER_MAX_FAILURES}" -gt 0 ]' in block and "return 1" in block
    # nada a fazer (WORKER_IDLE_EXIT_CODE) não é falha
    assert 'if [ $exit_code -eq 0 ] || [ -n "$idle" ]; then' in loop


# --- documentação -----------------------------------------------------------------------------------

# Internas (o entrypoint calcula para os próprios processos) ou do sistema
INTERNAL = {"LANG", "LC_ALL", "WORKER_PAGE_FILE", "WORKER_RUN_MODE", "WORKER_STARTED_AT"}


def test_every_entrypoint_variable_is_documented():
    names = set(re.findall(r"^\s*export ([A-Z][A-Z0-9_]+)=\$\{\1:-", TEXT, re.M))
    assert len(names) > 40
    docs = "\n".join(p.read_text(encoding="utf-8") for p in
                     [REPO_ROOT / "README.md", *sorted((REPO_ROOT / "docs").glob("*.md"))])
    missing = sorted(n for n in names - INTERNAL if not re.search(rf"\b{n}\b", docs))
    assert not missing, f"variável do entrypoint sem documentação (README ou docs/): {missing}"
