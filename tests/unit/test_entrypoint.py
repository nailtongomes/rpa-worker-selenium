"""
Testes estáticos do image/app/entrypoint.sh.

Não executam o entrypoint (ele cria diretórios em /app e /root); a execução
real é validada pelos testes de imagem.
"""

import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import time

import pytest

from conftest import ENTRYPOINT


def _function_body(text: str, name: str) -> str:
    """Retorna o corpo de uma função bash `name() { ... }` (até o '}' de coluna 0)."""
    match = re.search(rf"^{name}\(\) \{{\n(.*?)^\}}", text, re.MULTILINE | re.DOTALL)
    assert match, f"função {name}() não encontrada no entrypoint.sh"
    return match.group(1)


def test_entrypoint_is_executable():
    assert ENTRYPOINT.stat().st_mode & 0o111, "entrypoint.sh precisa ser executável (git update-index --chmod=+x)"


def test_entrypoint_bash_syntax():
    result = subprocess.run(["bash", "-n", str(ENTRYPOINT)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck não instalado")
def test_entrypoint_shellcheck_errors():
    """Só erros (severity=error) quebram; warnings ficam para a Fase 2."""
    result = subprocess.run(
        ["shellcheck", "--severity=error", str(ENTRYPOINT)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    "var, default",
    [
        ("WORKER_MODE", "pull"),
        ("WORKER_LOOP", "0"),
        ("WORKER_TIMEOUT", "3600"),
        ("WORKER_RESTART_DELAY", "120"),
        ("TASK_SERVER_PORT", "8080"),
        ("DISPLAY", ":99"),
        ("PJEOFFICE_EXECUTABLE", "/opt/pjeoffice/pjeoffice-pro.sh"),
        ("EGRESS_REQUIRED", "1"),
        ("EGRESS_LOCAL_PORT", "3128"),
        ("RESOURCE_SUMMARY", "1"),
        ("RESOURCE_SAMPLE_SECS", "1"),
        ("RESOURCE_LOG", "/app/logs/resources.jsonl"),
        ("RESOURCE_PROCESSES", "1"),
        ("WORKER_KILL_AFTER", "30"),
        ("WORKER_CLEANUP", "1"),
        ("PREFLIGHT_ON_START", "0"),
        ("PREFLIGHT_ARGS", ""),
        ("PJEOFFICE_JAVA_XMX", ""),
        ("LOG_MAX_MB", "0"),  # rotação desligada: logs como sempre
        ("VNC_VIEW_ONLY", "0"),
        # observabilidade: tudo desligado sem as variáveis
        ("LOG_POST_LINES", "100"),
        ("LOG_POST_FULL", "0"),
        ("LOG_POST_TIMEOUT", "8"),
        ("SCREENSHOT_ON_FAIL", "0"),
        ("SCREENSHOT_INTERVAL", "10"),
        ("SCREENSHOT_KEEP", "20"),
        ("PAGE_ON_FAIL", "1"),  # ligado por padrão (decisão do mantenedor): só grava arquivo local
        ("WORKER_IDLE_EXIT_CODE", ""),
        ("WORKER_IDLE_MAX_DELAY", "1800"),
        ("WORKER_STATUS", "0"),
        # prazo e parada: sem as variáveis, tudo como sempre
        ("WORKER_DEADLINE_SECS", ""),
        ("WORKER_STOP_GRACE", "0"),
        ("WORKER_STOP_EXIT_CODE", ""),
        ("WORKER_MAX_ITERATIONS", "0"),
        ("WORKER_MAX_UPTIME", "0"),
        ("WORKER_MAX_FAILURES", "0"),  # loop que só falha continua tentando, como antes
        ("PJEOFFICE_WAIT", "20"),
        ("WORKER_DEADLINE_ENFORCE", "0"),  # o prazo só informa o script, como antes
        ("WORKER_ENV_REFRESH", "0"),  # WORKER_ENV_URL só na partida, como antes
        ("WORKER_RESULT_FILE", "/app/tmp/retorno.json"),
    ],
)
def test_entrypoint_env_defaults(entrypoint_text, var, default):
    """Os defaults fazem parte do contrato da imagem: mudar exige decisão explícita."""
    assert f"export {var}=${{{var}:-{default}}}" in entrypoint_text


def test_main_starts_services_in_dependency_order(entrypoint_text):
    main = _function_body(entrypoint_text, "main")
    order = [
        "setup_directories",
        "download_chrome_profile",
        "start_xvfb",
        "start_openbox",
        "start_pjeoffice",
        "start_vnc",
        "start_novnc",
        "start_screen_recording",
    ]
    positions = [main.find(step) for step in order]
    assert all(p >= 0 for p in positions), dict(zip(order, positions))
    assert positions == sorted(positions), f"ordem esperada: {order}"


def test_standby_mode_is_checked_before_loop_mode(entrypoint_text):
    main = _function_body(entrypoint_text, "main")
    assert 'WORKER_MODE}" = "standby"' in main
    assert main.find("WORKER_MODE") < main.find("WORKER_LOOP")
    assert "/app/task_server.py" in main


@pytest.mark.parametrize("service", ["start_openbox", "start_vnc", "start_screen_recording"])
def test_display_services_require_xvfb(entrypoint_text, service):
    assert 'USE_XVFB}" != "1"' in _function_body(entrypoint_text, service)


def test_novnc_requires_vnc(entrypoint_text):
    assert 'USE_VNC}" != "1"' in _function_body(entrypoint_text, "start_novnc")


def test_sigterm_handler_stops_every_background_service(entrypoint_text):
    handler = _function_body(entrypoint_text, "handle_sigterm")
    for pid in ["NOVNC_PID", "VNC_PID", "FFMPEG_PID", "XVFB_PID", "OPENBOX_PID", "PJEOFFICE_PID"]:
        assert f'kill -TERM "${pid}"' in handler, f"{pid} não é finalizado no SIGTERM"
    assert "trap handle_sigterm SIGTERM SIGINT" in entrypoint_text


def test_entrypoint_references_only_files_shipped_in_image(entrypoint_text, app_dir):
    """Todo /app/<arquivo> citado no entrypoint precisa existir em image/app/."""
    referenced = set(re.findall(r"/app/([A-Za-z0-9_]+\.(?:py|sh))", entrypoint_text))
    assert referenced, "nenhuma referência a /app/*.py encontrada"
    missing = sorted(f for f in referenced if not (app_dir / f).is_file())
    assert not missing, f"arquivos referenciados mas ausentes em image/app/: {missing}"


def test_egress_relay_is_set_up_before_any_download(entrypoint_text):
    """Com relay ligado, nenhum download (profile do Chrome, SCRIPT_URL) pode sair direto."""
    main = _function_body(entrypoint_text, "main")
    assert main.index("setup_egress_proxy") < main.index("download_chrome_profile")
    assert main.index("setup_egress_proxy") < main.index("execute_with_loop")


def test_egress_relay_is_off_without_url(entrypoint_text):
    body = _function_body(entrypoint_text, "setup_egress_proxy")
    assert 'if [ -z "${EGRESS_PROXY_URL:-}" ] && [ -z "${EGRESS_PROXY_URL_FILE:-}" ]; then' in body
    assert "egress_proxy.py unconfigure" in body


def test_egress_failure_stops_container_when_required(entrypoint_text):
    body = _function_body(entrypoint_text, "egress_fail")
    assert 'if [ "${EGRESS_REQUIRED}" = "1" ]; then' in body and "exit 1" in body


# --- quick wins: URLs mascaradas, loop sem duplicação, relay antes de cada iteração --------

def test_download_functions_are_defined_once(entrypoint_text):
    """O loop usa as mesmas funções da execução única (antes havia uma cópia num heredoc)."""
    assert entrypoint_text.count("download_script_with_retry() {") == 1
    assert "SCRIPT_EOF" not in entrypoint_text
    loop = _function_body(entrypoint_text, "execute_with_loop")
    assert "export -f" in loop and "download_and_execute" in loop
    assert "bash -c 'trap : TERM; download_and_execute'" in loop


def test_urls_are_masked_in_logs(entrypoint_text):
    """Nenhum echo imprime SCRIPT_URL/url crus (tokens em query ou user:senha)."""
    for line in entrypoint_text.splitlines():
        if line.strip().startswith("echo"):
            unmasked = re.sub(r'\$\(mask_url "[^"]*"\)', "", line)
            assert not re.search(r'\$\{?(SCRIPT_URL|url|HELPER_URLS|CHROME_PROFILE_URL)\b', unmasked), line
    assert "mask_url" in _function_body(entrypoint_text, "download_script_with_retry")
    assert "mask_url" in _function_body(entrypoint_text, "download_and_execute")


def test_mask_url_reads_from_stdin(entrypoint_text):
    body = _function_body(entrypoint_text, "mask_url")
    assert "--mask" in body and "printf" in body  # URL pelo stdin, nunca no argv (ps)


def test_loop_checks_egress_before_each_iteration(entrypoint_text):
    loop = _function_body(entrypoint_text, "execute_with_loop")
    assert loop.index("egress_ready") < loop.index("Starting iteration")
    ready = _function_body(entrypoint_text, "egress_ready")
    assert '[ -n "${EGRESS_PID}" ] || return 0' in ready  # sem relay: não faz nada
    assert "egress_proxy.py check" in ready


def test_scripts_run_measured(entrypoint_text):
    """Script baixado e smoke test passam pelo resource_usage.py (média e picos no fim)."""
    body = _function_body(entrypoint_text, "download_and_execute")
    assert 'run_measured "$(basename "$SCRIPT_PATH")" python "$SCRIPT_PATH"' in body
    assert "run_measured smoke_test.py python /app/smoke_test.py" in body
    measured = _function_body(entrypoint_text, "run_measured")
    assert 'python /app/resource_usage.py run --label "${label}" -- "$@"' in measured
    assert 'RESOURCE_SUMMARY}" = "1"' in measured
    # o loop roda as iterações num bash filho: a função precisa ser exportada
    loop = _function_body(entrypoint_text, "execute_with_loop")
    assert re.search(r"export -f .*\brun_measured\b", loop)


def test_passthrough_command_is_untouched(entrypoint_text):
    """`docker run imagem <comando>` continua com exec direto (sem medidor no meio)."""
    assert 'exec "$@"' in _function_body(entrypoint_text, "main")


def test_first_log_line_shows_image(entrypoint_text):
    main = _function_body(entrypoint_text, "main")
    assert main.find("log_image_info") < main.find("setup_directories")
    assert "python /app/image_info.py" in _function_body(entrypoint_text, "log_image_info")


def test_run_measured_keeps_exit_code(tmp_path):
    """run_measured devolve o exit code do comando, com e sem medição."""
    func = _function_body(ENTRYPOINT.read_text(encoding="utf-8"), "run_measured")
    script = tmp_path / "t.sh"
    script.write_text("run_measured() {\n" + func + "}\nrun_measured x bash -c 'exit 7'\n")
    for value in ("0", "1"):
        result = subprocess.run(["bash", str(script)], env={"RESOURCE_SUMMARY": value, "PATH": "/usr/bin:/bin"})
        assert result.returncode == 7


# --- limpeza entre iterações, timeout com SIGKILL, preflight na partida ---------------

def test_loop_timeout_kills_a_script_that_ignores_sigterm(entrypoint_text):
    """SIGTERM no WORKER_TIMEOUT e SIGKILL WORKER_KILL_AFTER depois. O bash da iteração segura o
    TERM (trap) para esperar o script: se ele morresse antes, o timeout voltaria na hora e o script
    seguiria rodando na próxima iteração."""
    loop = _function_body(entrypoint_text, "execute_with_loop")
    assert ('timeout --kill-after="${WORKER_KILL_AFTER}" "${WORKER_TIMEOUT}" '
            "bash -c 'trap : TERM; download_and_execute'") in loop
    assert "-eq 137" in loop


def test_loop_cleans_up_right_after_each_iteration(entrypoint_text):
    loop = _function_body(entrypoint_text, "execute_with_loop")
    assert loop.index("timeout --kill-after") < loop.index("cleanup_iteration") < loop.index("run_child sleep \"${delay}\"")
    body = _function_body(entrypoint_text, "cleanup_iteration")
    assert 'WORKER_CLEANUP}" = "1" ] || return 0' in body
    assert "kill -TERM" in body and "kill -KILL" in body


def test_cleanup_only_matches_browsers_and_drivers(entrypoint_text):
    """Serviços (Xvfb, OpenBox, PJeOffice, VNC, relay) nunca entram na limpeza."""
    body = _function_body(entrypoint_text, "browser_pids")
    patterns = re.search(r"case \"\$exe\" in\n\s*(.*?)\)", body).group(1)
    for wanted in ("/opt/chrome/*", "/opt/firefox/*", "*/chromedriver", "*/uc_driver", "*/geckodriver"):
        assert wanted in patterns
    for service in ("Xvfb", "openbox", "pjeoffice", "java", "vnc", "python"):
        assert service not in patterns


def _run_function(tmp_path, names, call, env=None, prelude=""):
    text = ENTRYPOINT.read_text(encoding="utf-8")
    script = tmp_path / "t.sh"
    funcs = "".join(f"{n}() {{\n{_function_body(text, n)}}}\n" for n in names)
    script.write_text("log_timestamp() { echo '[t]'; }\n" + prelude + funcs + call + "\n")
    return subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=60,
                          env={"PATH": "/usr/bin:/bin", **(env or {})})


@pytest.mark.parametrize("cleanup, survives", [("1", False), ("0", True)])
def test_cleanup_closes_leftover_driver(tmp_path, cleanup, survives):
    """Um "chromedriver" esquecido pela iteração é fechado; com WORKER_CLEANUP=0 fica."""
    # Uma cópia do bash chamada chromedriver: /proc/<pid>/exe termina em /chromedriver. (Uma cópia do
    # sleep não serve: no runner do CI ele sai na hora fora do lugar de origem.)
    fake = tmp_path / "bin" / "chromedriver"
    fake.parent.mkdir()
    fake.write_bytes(pathlib.Path(shutil.which("bash")).read_bytes())
    fake.chmod(0o755)
    proc = subprocess.Popen([str(fake), "-c", "while :; do sleep 0.2; done"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        time.sleep(0.3)
        assert proc.poll() is None, f"o chromedriver falso não ficou rodando: {proc.stdout.read()}"
        # O teste roda no host: rm vira no-op (perfis temporários de verdade ficam) e o kill só
        # alcança o processo falso (browsers/drivers de quem roda o pytest ficam)
        prelude = ("rm() { :; }\n"
                   f'kill() {{ local s="$1" p; shift; for p in "$@"; do [ "$p" = {proc.pid} ] && command kill "$s" "$p"; done; return 0; }}\n')
        result = _run_function(tmp_path, ["browser_pids", "cleanup_iteration"], "cleanup_iteration",
                               env={"WORKER_CLEANUP": cleanup}, prelude=prelude)
        assert result.returncode == 0, result.stderr
        time.sleep(0.2)
        assert (proc.poll() is None) == survives
        if not survives:
            assert re.search(r"Closing \d+ browser/driver process\(es\)", result.stdout)
    finally:
        proc.kill()
        proc.wait()


def test_preflight_on_start_runs_after_services_and_before_any_task(entrypoint_text):
    main = _function_body(entrypoint_text, "main")
    assert main.index("start_screen_recording") < main.index("preflight_on_start") < main.index("WORKER_MODE")
    body = _function_body(entrypoint_text, "preflight_on_start")
    assert 'PREFLIGHT_ON_START}" = "1" ] || return 0' in body
    assert "python /app/preflight.py --json /app/logs/preflight.json" in body


@pytest.mark.parametrize("enabled, preflight_rc, rc, calls", [
    ("0", 1, 0, ""),           # desligado (padrão): nem roda
    ("1", 0, 0, "--json /app/logs/preflight.json --browsers chrome --url https://x.example.com/a?b=1"),
    ("1", 1, 1, "--json /app/logs/preflight.json --browsers chrome --url https://x.example.com/a?b=1"),
])
def test_preflight_on_start_stops_the_container_when_it_fails(tmp_path, enabled, preflight_rc, rc, calls):
    calls_file = tmp_path / "calls"
    prelude = (f'python() {{ shift; echo "$*" > {calls_file}; return {preflight_rc}; }}\n')
    result = _run_function(tmp_path, ["preflight_on_start"], "preflight_on_start; echo SEGUIU",
                           env={"PREFLIGHT_ON_START": enabled,
                                "PREFLIGHT_ARGS": "--browsers chrome --url https://x.example.com/a?b=1"},
                           prelude=prelude)
    assert result.returncode == rc, result.stdout + result.stderr
    assert ("SEGUIU" in result.stdout) == (rc == 0)
    assert (calls_file.read_text().strip() if calls_file.exists() else "") == calls
    if rc:
        assert "Preflight failed: stopping before the first task" in result.stdout



# --- partida defensiva: locks velhos, Xvfb, -Xmx do PJeOffice, logs, VNC, SHA-256 ----------

def test_stale_locks_are_cleared_before_any_service(entrypoint_text):
    main = _function_body(entrypoint_text, "main")
    assert main.index("clear_stale_locks") < main.index("setup_firefox_profile") < main.index("start_xvfb")


def _fake_process(tmp_path, name):
    """Processo vivo com comm = name (cópia do bash em loop)."""
    exe = tmp_path / "fake" / name
    exe.parent.mkdir(exist_ok=True)
    exe.write_bytes(pathlib.Path(shutil.which("bash")).read_bytes())
    exe.chmod(0o755)
    proc = subprocess.Popen([str(exe), "-c", "while :; do sleep 0.2; done"])
    time.sleep(0.3)
    assert proc.poll() is None
    return proc


@pytest.mark.parametrize("owner, browsers, xlock_kept, profile_locks_kept", [
    ("gone", "", False, False),        # restart: dono do lock não existe mais
    ("other", "", False, False),       # PID reaproveitado por outro processo (o caso real)
    ("Xvfb", "", True, False),         # um Xvfb vivo é dono: fica
    ("gone", "4242", False, True),     # browser rodando: travas dos perfis ficam
])
def test_clear_stale_locks(tmp_path, owner, browsers, xlock_kept, profile_locks_kept):
    display = 900 + os.getpid() % 90  # display exclusivo do teste: o lock em /tmp é nosso
    xlock, xsock = pathlib.Path(f"/tmp/.X{display}-lock"), pathlib.Path(f"/tmp/.X11-unix/X{display}")
    proc = _fake_process(tmp_path, "Xvfb") if owner == "Xvfb" else (
        _fake_process(tmp_path, "openbox") if owner == "other" else None)
    pid = proc.pid if proc else 4_000_000
    profile = tmp_path / "perfil"
    profile.mkdir()
    (profile / "SingletonLock").symlink_to("host-123")
    firefox = tmp_path / "ff"
    firefox.mkdir()
    (firefox / "lock").symlink_to("127.0.0.1:+123")
    (firefox / ".parentlock").write_text("")
    try:
        xlock.write_text(f"{pid:>10}\n")
        xsock.parent.mkdir(exist_ok=True)
        xsock.write_text("")
        # find/browser_pids/remove_browser_temp de mentira: o teste nunca mexe no /tmp, /app, /root reais
        prelude = (f"find() {{ printf '%s\\0' '{profile / 'SingletonLock'}'; }}\n"
                   f"browser_pids() {{ [ -n '{browsers}' ] && echo {browsers}; return 0; }}\n"
                   "remove_browser_temp() { echo TEMP-LIMPO; }\n")
        result = _run_function(tmp_path, ["clear_display_lock", "clear_stale_locks"], "clear_stale_locks",
                               env={"DISPLAY": f":{display}", "FIREFOX_PROFILE_DIR": str(firefox)},
                               prelude=prelude)
        assert result.returncode == 0, result.stderr
        assert xlock.exists() == xlock_kept and xsock.exists() == xlock_kept
        assert ("Removed stale Xvfb lock" in result.stdout) == (not xlock_kept)
        assert (profile / "SingletonLock").is_symlink() == profile_locks_kept
        assert (firefox / "lock").is_symlink() == profile_locks_kept
        assert ("Removed 2 stale browser profile lock(s)" in result.stdout) == (not profile_locks_kept)
        assert ("TEMP-LIMPO" in result.stdout) == (not profile_locks_kept)
    finally:
        xlock.unlink(missing_ok=True)
        xsock.unlink(missing_ok=True)
        if proc:
            proc.kill()
            proc.wait()


def test_xvfb_start_fails_fast_and_reuses_a_live_display(entrypoint_text):
    body = _function_body(entrypoint_text, "start_xvfb")
    assert body.index('xdpyinfo -display "${DISPLAY}" >/dev/null 2>&1; then') < body.index("Xvfb \"${DISPLAY}\"")
    assert 'if ! kill -0 "$XVFB_PID"' in body and "Xvfb exited during startup" in body


def test_rotate_logs(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "egress_proxy.log").write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    (logs / "resources.jsonl").write_bytes(b"y" * 100)
    (logs / "egress_proxy.log.1").write_text("antigo")
    text = ENTRYPOINT.read_text(encoding="utf-8").replace("/app/logs/", f"{logs}/")
    func = _function_body(text, "rotate_logs")
    script = tmp_path / "r.sh"
    script.write_text("log_timestamp() { echo '[t]'; }\nrotate_logs() {\n" + func + "}\nrotate_logs\n")
    for max_mb, rotated in (("0", False), ("2", True)):
        result = subprocess.run(["bash", str(script)], capture_output=True, text=True,
                                env={"PATH": "/usr/bin:/bin", "LOG_MAX_MB": max_mb})
        assert result.returncode == 0, result.stderr
        assert ((logs / "egress_proxy.log").stat().st_size == 0) == rotated
    assert (logs / "egress_proxy.log.1").stat().st_size == 2 * 1024 * 1024 + 1
    assert (logs / "resources.jsonl").stat().st_size == 100  # abaixo do limite: intacto
    assert "Rotated" in result.stdout


def test_logs_rotate_at_start_and_between_iterations(entrypoint_text):
    assert "rotate_logs" in _function_body(entrypoint_text, "setup_directories")
    loop = _function_body(entrypoint_text, "execute_with_loop")
    assert loop.index("cleanup_iteration") < loop.index("rotate_logs") < loop.index('run_child sleep "${delay}"')


@pytest.mark.parametrize("xmx, ok", [("512m", True), ("1G", True), ("512", False), ("1g; rm -rf /", False)])
def test_pjeoffice_launcher_with_xmx(tmp_path, xmx, ok):
    launcher = tmp_path / "pjeoffice" / "pjeoffice-pro.sh"
    launcher.parent.mkdir()
    launcher.write_text('#!/bin/bash\nnohup ./jre/bin/java \\\n-Xms20m \\\n-Xmx2048m \\\n-jar pjeoffice-pro.jar &\n')
    result = _run_function(tmp_path, ["pjeoffice_launcher_with_xmx"], f"pjeoffice_launcher_with_xmx '{xmx}'",
                           env={"PJEOFFICE_EXECUTABLE": str(launcher)})
    assert (result.returncode == 0) == ok, result.stderr
    if ok:
        custom = pathlib.Path(result.stdout.strip())
        assert custom.parent == launcher.parent  # o launcher acha o jar pelo próprio diretório
        text = custom.read_text()
        assert f"-Xmx{xmx}" in text and "-Xmx2048m" not in text and "-Xms20m" in text
        assert os.access(custom, os.X_OK)
        assert "-Xmx2048m" in launcher.read_text()  # o original não muda
    else:
        assert "keeping the launcher's -Xmx" in result.stderr


def test_pjeoffice_uses_the_xmx_launcher_only_when_asked(entrypoint_text):
    body = _function_body(entrypoint_text, "start_pjeoffice")
    assert 'if [ -n "${PJEOFFICE_JAVA_XMX}" ]; then' in body
    assert '"${launcher}" &' in body


def test_vnc_password_never_in_argv_or_children(entrypoint_text):
    body = _function_body(entrypoint_text, "start_vnc")
    assert "auth=(-nopw)" in body  # sem senha: como sempre
    assert '-passwdfile "rm:${password_file}"' in body  # x11vnc lê e apaga o arquivo
    assert "umask 077" in body and "unset VNC_PASSWORD" in body
    assert '"${auth[@]}"' in body and "-nopw \\\n" not in body
    assert 'VNC_VIEW_ONLY}" = "1"' in body and "-viewonly" in body
    # a senha só passa por printf (builtin, fora do argv) e nunca vai para o log
    for line in body.splitlines():
        if "VNC_PASSWORD}" in line and "VNC_PASSWORD_FILE" not in line:
            assert line.strip().startswith(("printf", "if [", "elif", "unset")) or "-n \"${VNC_PASSWORD" in line \
                or line.strip().endswith('VNC_PASSWORD_KEPT="${VNC_PASSWORD}"'), line
        if line.strip().startswith("echo"):
            assert "VNC_PASSWORD}" not in line and "VNC_PASSWORD_KEPT" not in line
    # a cópia para reabrir o VNC junto com a tela (ensure_display) nunca vai para o ambiente dos scripts
    assert "export VNC_PASSWORD_KEPT" not in entrypoint_text and "unset VNC_PASSWORD_KEPT\n" in entrypoint_text


def test_script_hash_mismatch_is_not_retried(entrypoint_text):
    body = _function_body(entrypoint_text, "download_script_with_retry")
    assert 'if [ "$rc" -eq 3 ]; then' in body
    assert body.index('"$rc" -eq 3') < body.index("sleep $wait_time")


# --- observabilidade: LOG_POST_URL, telas, ping, espera sem trabalho, status.json ----------

@pytest.mark.parametrize("restart, cap, count, expected", [
    ("120", "1800", 1, "240"), ("120", "1800", 2, "480"), ("120", "1800", 4, "1800"),
    ("120", "1800", 10, "1800"), ("0", "1800", 3, "8"), ("120", "60", 3, "120"), ("120", "x", 2, "120"),
])
def test_idle_delay_doubles_up_to_the_cap(tmp_path, restart, cap, count, expected):
    result = _run_function(tmp_path, ["idle_delay"], f"idle_delay {count}",
                           env={"WORKER_RESTART_DELAY": restart, "WORKER_IDLE_MAX_DELAY": cap})
    assert result.stdout.strip() == expected, result.stderr


@pytest.mark.parametrize("code, valid", [("75", "75"), ("", ""), ("0", ""), ("124", ""), ("137", ""),
                                         ("256", ""), ("x", ""), ("1", "1")])
def test_idle_exit_code_validation(tmp_path, code, valid):
    result = _run_function(tmp_path, ["idle_exit_code"], "idle_exit_code", env={"WORKER_IDLE_EXIT_CODE": code})
    assert result.stdout.strip() == valid


def test_loop_treats_idle_exit_as_no_work(entrypoint_text):
    loop = _function_body(entrypoint_text, "execute_with_loop")
    assert '[ $exit_code -eq "$idle_code" ]' in loop
    assert 'delay="$(idle_delay "$idle_count")"' in loop and "idle_count=0" in loop
    # sem WORKER_IDLE_EXIT_CODE a espera é a de sempre
    assert 'local delay="${WORKER_RESTART_DELAY}"' in loop


def test_run_child_keeps_exit_code_and_stdin(tmp_path):
    for env in ({}, {"LOG_POST_URL": "http://x"}):
        result = _run_function(tmp_path, ["log_post_enabled", "stop_grace", "run_child"],
                               "echo entrada | run_child bash -c 'cat; exit 7'; echo rc=$?", env=env)
        assert result.stdout.split() == ["entrada", "rc=7"], (env, result.stdout, result.stderr)


@pytest.mark.parametrize("post, max_secs", [({"LOG_POST_URL": "http://x"}, 5), ({"WORKER_STOP_GRACE": "5"}, 5),
                                            ({}, None)])
def test_run_child_lets_sigterm_trap_run_with_log_post(tmp_path, post, max_secs):
    """Com LOG_POST_URL o trap do SIGTERM roda na hora (docker stop); sem ele, como sempre."""
    marker = tmp_path / "trapped"
    prelude = f"trap 'echo > {marker}; exit 0' TERM\n"
    text = ENTRYPOINT.read_text(encoding="utf-8")
    script = tmp_path / "t.sh"
    funcs = "".join(f"{n}() {{\n{_function_body(text, n)}}}\n" for n in ["log_post_enabled", "stop_grace", "run_child"])
    script.write_text(prelude + funcs + "run_child sleep 3\n")
    began = time.monotonic()
    proc = subprocess.Popen(["bash", str(script)], env={"PATH": "/usr/bin:/bin", **post},
                            start_new_session=True)
    try:
        time.sleep(0.5)
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=10)
        elapsed = time.monotonic() - began
        assert marker.exists()
        if max_secs:
            assert elapsed < 2, f"o trap esperou o comando terminar ({elapsed:.1f}s)"
        else:
            assert elapsed >= 2.5  # comportamento antigo: o trap só roda no fim do comando
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # o sleep que sobrou (só deste grupo)
        except ProcessLookupError:
            pass


def test_capture_output_tees_stdout_and_stderr(tmp_path):
    log = tmp_path / "worker.log"
    result = _run_function(tmp_path, ["log_post_enabled", "capture_output"],
                           "capture_output; echo para-stdout; echo para-stderr >&2; sleep 0.3",
                           env={"LOG_POST_URL": "http://x", "WORKER_LOG": str(log)})
    assert "para-stdout" in result.stdout and "para-stderr" not in result.stdout
    assert "para-stderr" in result.stderr
    content = log.read_text()
    assert "para-stdout" in content and "para-stderr" in content


def test_capture_output_is_off_without_log_post(tmp_path):
    log = tmp_path / "worker.log"
    _run_function(tmp_path, ["log_post_enabled", "capture_output"], "capture_output; echo x",
                  env={"WORKER_LOG": str(log)})
    assert not log.exists()


_FAKE_PYTHON = ('python() { echo "PY $*"; }\n'
                'timeout() { while [[ "$1" == -* || "$1" =~ ^[0-9]+$ ]]; do shift; done; "$@"; }\n')


@pytest.mark.parametrize("stopped, code", [("0", 3), ("1", 0), ("0", 0)])
def test_on_exit_posts_the_log_and_keeps_exit_code(tmp_path, stopped, code):
    result = _run_function(
        tmp_path, ["log_post_enabled", "worker_status", "on_exit"],
        f"STOPPED_BY_SIGNAL={stopped}; SCREEN_WATCH_PID=''; trap on_exit EXIT; (exit {code})",
        env={"LOG_POST_URL_FILE": "/run/secrets/x", "LOG_POST_TIMEOUT": "8", "WORKER_STATUS": "1",
             "WORKER_RUN_MODE": "script", "WORKER_STARTED_AT": "100"},
        prelude=_FAKE_PYTHON)
    assert result.returncode == code
    assert f"PY /app/worker_events.py status fase=encerrado exit_code={code}" in result.stdout
    post = next(line for line in result.stdout.splitlines() if " post " in line)
    assert f"--exit-code {code} --mode script --started-at 100 --timeout 8" in post
    assert ("--stopped" in post) == (stopped == "1")


def test_on_exit_does_nothing_without_options(tmp_path):
    result = _run_function(tmp_path, ["log_post_enabled", "worker_status", "on_exit"],
                           "STOPPED_BY_SIGNAL=0; SCREEN_WATCH_PID=''; trap on_exit EXIT; exit 5",
                           prelude=_FAKE_PYTHON, env={"WORKER_STATUS": "0"})
    assert result.returncode == 5 and "PY" not in result.stdout


@pytest.mark.parametrize("rc, idle, ping_code, counter", [
    ("0", "", "0", "ok"), ("3", "", "3", "falha"), ("124", "", "124", "tempo_esgotado"),
    ("137", "", "137", "tempo_esgotado"), ("75", "idle", "0", "sem_trabalho"),
])
def test_after_execution_reports_result(tmp_path, rc, idle, ping_code, counter):
    result = _run_function(
        tmp_path, ["ping_enabled", "worker_status", "worker_ping", "screen_watch_stop", "page_watch_stop",
                   "page_keep", "after_execution"],
        f"SCREEN_WATCH_PID=''; after_execution {rc} $(date +%s) '{idle}'",
        env={"PING_URL": "http://hc/abc", "WORKER_STATUS": "1"}, prelude=_FAKE_PYTHON)
    assert f"ping end --exit-code {ping_code}" in result.stdout, result.stdout
    assert f"+contadores.{counter}" in result.stdout and f"ultima.exit_code={rc}" in result.stdout


def test_single_run_keeps_the_script_exit_code(tmp_path):
    prelude = ("before_execution() { :; }\nafter_execution() { echo \"after $1\"; }\n"
               "download_and_execute() { return 3; }\n")
    result = _run_function(tmp_path, ["log_post_enabled", "stop_grace", "run_child", "duration_secs", "new_run_id",
                                       "single_run_deadline", "export_run_info", "run_single"],
                           "set -e; run_single; echo nunca", prelude=prelude)
    assert result.returncode == 3 and "after 3" in result.stdout and "nunca" not in result.stdout


def test_direct_command_still_uses_exec(entrypoint_text):
    main = _function_body(entrypoint_text, "main")
    assert '\n        exec "$@"\n' in main and "run_child exec" not in main


# --- prazo da execução, parada graciosa, exit code do docker stop, reciclagem ------------------------

@pytest.mark.parametrize("value, secs", [("3600", "3600"), ("90s", "90"), ("30m", "1800"), ("2h", "7200"),
                                         ("1d", "86400"), ("", ""), ("1.5h", ""), ("x", ""), ("-5", "")])
def test_duration_secs(tmp_path, value, secs):
    result = _run_function(tmp_path, ["duration_secs"], f"duration_secs '{value}'")
    assert result.stdout.strip() == secs


@pytest.mark.parametrize("grace, expected", [("", "0"), ("0", "0"), ("15", "15"), ("08", "8"), ("x", "0"), ("-1", "0")])
def test_stop_grace(tmp_path, grace, expected):
    result = _run_function(tmp_path, ["stop_grace"], "stop_grace", env={"WORKER_STOP_GRACE": grace})
    assert result.stdout.strip() == expected


@pytest.mark.parametrize("code, expected", [("", "0"), ("143", "143"), ("0", "0"), ("255", "255"), ("256", "0"),
                                            ("x", "0"), ("-1", "0")])
def test_stop_exit_code(tmp_path, code, expected):
    result = _run_function(tmp_path, ["stop_exit_code"], "stop_exit_code", env={"WORKER_STOP_EXIT_CODE": code})
    assert result.stdout.strip() == expected


@pytest.mark.parametrize("secs, expected", [("", ""), ("900", "1900"), ("15m", "1900"), ("0", ""), ("x", "")])
def test_single_run_deadline_counts_from_container_start(tmp_path, secs, expected):
    result = _run_function(tmp_path, ["duration_secs", "single_run_deadline"], "single_run_deadline",
                           env={"WORKER_DEADLINE_SECS": secs, "WORKER_STARTED_AT": "1000"})
    assert result.stdout.strip() == expected
    assert ("ignored" in result.stderr) == (secs in ("0", "x"))


@pytest.mark.parametrize("deadline", ["", "1700003600"])
def test_export_run_info(tmp_path, deadline):
    result = _run_function(
        tmp_path, ["new_run_id", "export_run_info"],
        f"export_run_info 3 1700000000 '{deadline}'; "
        "env | grep -E '^WORKER_(ITERATION|EXEC_STARTED_AT|EXEC_DEADLINE|RUN_ID)=' | sort")
    values = dict(line.split("=", 1) for line in result.stdout.splitlines() if line.startswith("WORKER_"))
    assert values["WORKER_ITERATION"] == "3" and values["WORKER_EXEC_STARTED_AT"] == "1700000000"
    assert values["WORKER_EXEC_DEADLINE"] == deadline
    assert re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", values["WORKER_RUN_ID"])
    assert ("deadline" in result.stdout) == bool(deadline) and "(3600s" in result.stdout if deadline else True


def test_every_run_exports_its_info(entrypoint_text):
    """Loop: prazo = início + WORKER_TIMEOUT; execução única e comando direto: WORKER_DEADLINE_SECS."""
    loop = _function_body(entrypoint_text, "execute_with_loop")
    assert 'export_run_info "${iteration}" "$began" "$deadline"' in loop
    assert loop.index("export_run_info") < loop.index("before_execution") < loop.index("run_child timeout")
    assert 'deadline=$((began + timeout_secs))' in loop
    single = _function_body(entrypoint_text, "run_single")
    assert 'deadline="$(single_run_deadline)"' in single and 'export_run_info 1 "$began" "$deadline"' in single
    main = _function_body(entrypoint_text, "main")
    assert main.index('export_run_info 1 "${WORKER_STARTED_AT}" "$(single_run_deadline)"') < main.index('exec "$@"')


@pytest.mark.parametrize("max_iter, max_up, done, up, recycle", [
    ("0", "0", 100, 10**6, False), ("3", "0", 2, 0, False), ("3", "0", 3, 0, True), ("x", "0", 9, 0, False),
    ("0", "1h", 1, 3599, False), ("0", "1h", 1, 3600, True), ("0", "3600", 1, 4000, True), ("0", "x", 1, 10**6, False),
])
def test_recycle_reason(tmp_path, max_iter, max_up, done, up, recycle):
    result = _run_function(tmp_path, ["duration_secs", "recycle_reason"], f"recycle_reason {done}",
                           env={"WORKER_MAX_ITERATIONS": max_iter, "WORKER_MAX_UPTIME": max_up,
                                "WORKER_STARTED_AT": str(int(time.time()) - up)})
    assert bool(result.stdout.strip()) == recycle, result.stdout


def test_loop_recycles_between_iterations(entrypoint_text):
    loop = _function_body(entrypoint_text, "execute_with_loop")
    recycle = loop.index('recycle="$(recycle_reason "${iteration}")"')
    # rindex: a iteração pulada por WORKER_ENV_REFRESH também avança o contador, antes
    assert loop.index("cleanup_iteration") < recycle < loop.rindex("iteration=$((iteration + 1))")
    assert "return 0" in loop[recycle:loop.rindex("iteration=$((iteration + 1))")]


def test_sigterm_handler_tells_the_script_before_services_and_uses_stop_exit_code(entrypoint_text):
    handler = _function_body(entrypoint_text, "handle_sigterm")
    assert handler.index("stop_script_gracefully") < handler.index('kill -TERM "$XVFB_PID"')
    assert handler.rstrip().endswith('exit "$(stop_exit_code)"')


_STOP_FUNCS = ["log_post_enabled", "stop_grace", "stop_exit_code", "process_alive", "script_pids",
               "stop_script_gracefully", "run_child", "handle_sigterm"]

_CHILD = """import os, pathlib, signal, sys, time
out = pathlib.Path(sys.argv[1])
def on_term(*_):
    service = os.environ["SERVICE_PID"]
    alive = pathlib.Path(f"/proc/{service}").exists()
    out.write_text(f"term servico_vivo={alive}")
    time.sleep(0.5)
    sys.exit(0)
signal.signal(signal.SIGTERM, on_term)
time.sleep(float(sys.argv[2]))
out.write_text("terminou sem sinal")
"""


@pytest.mark.parametrize("chain", ["direto", "funcao", "timeout_bash"])
@pytest.mark.parametrize("grace, exit_code", [("5", "143"), ("0", "")])
def test_docker_stop_tells_the_script_while_services_are_up(tmp_path, chain, grace, exit_code):
    """WORKER_STOP_GRACE: o script recebe o SIGTERM com o "Xvfb" ainda vivo e o container sai com
    WORKER_STOP_EXIT_CODE. Sem ele (0): o script não é avisado e o exit code é 0, como sempre."""
    child = tmp_path / "child.py"
    child.write_text(_CHILD)
    marker = tmp_path / "marker"
    text = ENTRYPOINT.read_text(encoding="utf-8")
    funcs = "".join(f"{n}() {{\n{_function_body(text, n)}}}\n" for n in _STOP_FUNCS)
    run = f"python3 {child} {marker} 4"
    prelude, call = {
        "direto": ("", f"run_child {run}"),
        "funcao": (f"job() {{ {run}; echo depois; }}\n", "run_child job"),
        "timeout_bash": ("", f"run_child timeout --kill-after=5 60 bash -c 'trap : TERM; {run}; true'"),
    }[chain]
    script = tmp_path / "t.sh"
    script.write_text(
        "log_timestamp() { echo '[t]'; }\n" + funcs + prelude +
        "sleep 30 & XVFB_PID=$!\nexport SERVICE_PID=$XVFB_PID\n"
        "CHILD_PID=''; FFMPEG_PID=''; STOPPED_BY_SIGNAL=0\n"
        "trap handle_sigterm TERM\n" + call + "\necho fim-normal\n")
    began = time.monotonic()
    proc = subprocess.Popen(["bash", str(script)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            env={"PATH": "/usr/bin:/bin", "WORKER_STOP_GRACE": grace,
                                 "WORKER_STOP_EXIT_CODE": exit_code}, start_new_session=True)
    try:
        time.sleep(1)
        proc.send_signal(signal.SIGTERM)
        out, _ = proc.communicate(timeout=20)
        elapsed = time.monotonic() - began
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if grace != "0":
        assert marker.read_text() == "term servico_vivo=True", out
        assert "Script stopped after" in out and "fim-normal" not in out, out
        assert proc.returncode == 143 and elapsed < 3.5, (proc.returncode, elapsed, out)
    else:
        # como sempre: o trap só roda quando o script termina, e ninguém avisa o script
        assert marker.read_text() == "terminou sem sinal", out
        assert proc.returncode == 0 and "Asking the script" not in out, out


def test_script_pids_skips_shells_and_the_resource_meter(tmp_path):
    """Da árvore do filho, só o script: shells, timeout e o resource_usage.py ficam de fora."""
    meter = tmp_path / "app" / "resource_usage.py"
    meter.parent.mkdir()
    meter.write_text("import subprocess, sys; sys.exit(subprocess.call(sys.argv[3:]))\n")
    text = ENTRYPOINT.read_text(encoding="utf-8")
    funcs = "".join(f"{n}() {{\n{_function_body(text, n)}}}\n" for n in ["script_pids"])
    script = tmp_path / "t.sh"
    # o caminho do medidor precisa terminar em /app/resource_usage.py run (como na imagem)
    script.write_text(funcs + f"timeout 30 bash -c 'python3 {meter} run -- python3 -c \"import time; time.sleep(20)\"; true' &\n"
                      "sleep 1.5\nfor pid in $(script_pids $!); do tr '\\0' ' ' < /proc/$pid/cmdline; echo; done\n"
                      "kill %1\n")
    result = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30,
                            env={"PATH": "/usr/bin:/bin"})
    assert result.stdout.splitlines() == ['python3 -c import time; time.sleep(20) '], result


# --- variáveis por JSON, causa, retorno do script, prazo aplicado ------------------------------------

APP_DIR = ENTRYPOINT.parent


def test_env_json_is_loaded_before_the_defaults(entrypoint_text):
    """Antes dos padrões: um padrão derivado (PJEOFFICE_CONFIG_FILE) segue o que veio do JSON."""
    top = entrypoint_text.index("\nif ! worker_env_load local; then")
    assert top < entrypoint_text.index("export PYTHONUNBUFFERED=1")
    assert top < entrypoint_text.index("export PJEOFFICE_CONFIG_FILE=")
    block = entrypoint_text[top:entrypoint_text.index("export PYTHONUNBUFFERED=1")]
    assert "exit 78" in block and "unset WORKER_ENV_JSON" in block
    assert entrypoint_text.index('WORKER_ENV_GIVEN=" $(compgen -e') < top


def test_env_url_is_loaded_after_the_relay_and_before_any_download(entrypoint_text):
    main = _function_body(entrypoint_text, "main")
    assert main.index("setup_egress_proxy") < main.index("load_env_url") < main.index("download_chrome_profile")
    assert main.index("load_env_url") < main.index("start_xvfb")
    assert "exit 78" in _function_body(entrypoint_text, "load_env_url")


def _env_loader(tmp_path, call, env):
    prelude = (f'python() {{ if [ "$1" = /app/worker_env.py ]; then shift; python3 {APP_DIR}/worker_env.py "$@"; '
               'else command python3 "$@"; fi; }\n'
               "WORKER_ENV_GIVEN=\" $(compgen -e | tr '\\n' ' ')\"\n"
               "declare -A WORKER_ENV_BASE=()\nWORKER_ENV_GIVEN_URL=\"\"\n")
    base = {"WORKER_ENV_SOURCES_FILE": str(tmp_path / "fontes.json")}
    return _run_function(tmp_path, ["worker_env_apply", "worker_env_load", "refresh_env_url"], call,
                         env={**base, **env}, prelude=prelude)


@pytest.mark.parametrize("mode, xvfb, velha", [("", "0", "fica"), ("substituir", "1", "<apagada>")])
def test_worker_env_load_exports_without_evaluating(tmp_path, mode, xvfb, velha):
    marker = tmp_path / "injetado"
    payload = {"USE_XVFB": True, "CLIENTE": "a b\nc", "SENHA_PORTAL": f"x=y;$(touch {marker})`touch {marker}`"}
    if mode:
        payload["VELHA"] = None
    env = {"WORKER_ENV_JSON": json.dumps(payload), "USE_XVFB": "0", "VELHA": "fica"}
    if mode:
        env["WORKER_ENV_MODE"] = mode
    result = _env_loader(tmp_path, 'worker_env_load local || echo "rc=$?"\n'
                         'printf "XVFB=%s\\nCLIENTE=[%s]\\nSENHA=[%s]\\nVELHA=%s\\n" "$USE_XVFB" "$CLIENTE" '
                         '"$SENHA_PORTAL" "${VELHA-<apagada>}"\n'
                         'bash -c \'printf "FILHO=%s\\n" "$CLIENTE"\'', env)
    out = result.stdout
    assert "rc=" not in out, result.stderr
    assert f"XVFB={xvfb}" in out and "CLIENTE=[a b\nc]" in out and f"VELHA={velha}" in out, out
    assert f"SENHA=[x=y;$(touch {marker})`touch {marker}`]" in out and not marker.exists()
    assert "FILHO=a b" in out, "as variáveis vão para os processos filhos (export)"


def test_worker_env_load_fails_with_78_and_applies_nothing(tmp_path):
    env = {"WORKER_ENV_JSON": json.dumps({"CLIENTE": "x", "USE_XVFB": "talvez"})}
    result = _env_loader(tmp_path, 'worker_env_load local || echo "rc=$?"; echo "CLIENTE=${CLIENTE-nada}"', env)
    assert "rc=78" in result.stdout and "CLIENTE=nada" in result.stdout, result
    assert "USE_XVFB: valor incompatível" in result.stderr


def test_worker_env_load_skips_without_variables(tmp_path):
    result = _env_loader(tmp_path, 'worker_env_load local; echo "rc=$?"; worker_env_load url; echo "rc=$?"', {})
    assert result.stdout.split() == ["rc=0", "rc=0"] and not result.stderr


@pytest.mark.parametrize("load, expected_rc", [("export LOG_POST_URL=http://x WORKER_STATUS=1", 0), ("return 78", 78)])
def test_load_env_url_starts_what_the_url_turned_on(tmp_path, load, expected_rc):
    prelude = (f"worker_env_load() {{ {load}; }}\ncapture_output() {{ echo CAPTURA; }}\n"
               "worker_status() { echo \"STATUS $*\"; }\nrun_mode() { echo loop; }\nsetup_directories() { :; }\n")
    result = _run_function(tmp_path, ["log_post_enabled", "load_env_url"], "load_env_url; echo fim",
                           env={"WORKER_ENV_URL": "http://env", "WORKER_STATUS": "0"}, prelude=prelude)
    assert result.returncode == expected_rc, result
    if expected_rc == 0:
        assert "CAPTURA" in result.stdout and "STATUS --init modo=loop fase=iniciando" in result.stdout
    else:
        assert "fim" not in result.stdout and "exit 78" in result.stdout


@pytest.mark.parametrize("mode", ["preencher", "substituir"])
def test_env_refresh_goes_back_to_the_base_then_applies_the_new_json(tmp_path, mode):
    """WORKER_ENV_REFRESH: cada iteração = ambiente de antes da URL + JSON atual; o que só vale na
    partida fica como estava (com aviso) e um JSON ruim não muda nada (78)."""
    import http.server
    import threading

    served = tmp_path / "www"
    served.mkdir()
    (served / "env.json").write_text(json.dumps(
        {"LOTE": "1", "WORKER_TIMEOUT": "60", "FICA": "json", "USE_VNC": True, "SO_NO_PRIMEIRO": "x"}))
    (tmp_path / "v2.json").write_text(json.dumps({"LOTE": "2", "USE_VNC": False, "FICA": "json2"}))
    (tmp_path / "v3.json").write_text('{"LOTE": "3", "USE_XVFB": "talvez"}')

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(served), **kwargs)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    show = ('printf "%s LOTE=%s TIMEOUT=%s FICA=%s VNC=%s PRIMEIRO=%s\\n" "$1" "${LOTE-nada}" "${WORKER_TIMEOUT-nada}" '
            '"${FICA-nada}" "${USE_VNC-nada}" "${SO_NO_PRIMEIRO-nada}"')
    call = (f"show() {{ {show}; }}\n"
            "export WORKER_TIMEOUT=3600\n"  # padrão do entrypoint: definido depois do compgen
            'WORKER_ENV_GIVEN_URL="$WORKER_ENV_GIVEN"; worker_env_load url || echo "url=$?"; show inicio\n'
            f"cp {tmp_path}/v2.json {served}/env.json\n"
            'refresh_env_url || echo "refresh=$?"; show iteracao2\n'
            f"cp {tmp_path}/v3.json {served}/env.json\n"
            'refresh_env_url || echo "refresh=$?"; show iteracao3\n'
            'bash -c \'echo "FILHO LOTE=$LOTE"\'')
    try:
        result = _env_loader(tmp_path, call, {
            "WORKER_ENV_URL": f"http://127.0.0.1:{server.server_address[1]}/env.json", "WORKER_ENV_MODE": mode,
            "WORKER_ENV_REFRESH": "1", "FICA": "docker", "USE_VNC": "0"})
    finally:
        server.shutdown()
    out = result.stdout
    fica, vnc = ("docker", "0") if mode == "preencher" else ("json", "1")
    assert f"inicio LOTE=1 TIMEOUT=60 FICA={fica} VNC={vnc} PRIMEIRO=x" in out, result
    fica2 = "docker" if mode == "preencher" else "json2"
    # WORKER_TIMEOUT volta ao padrão, SO_NO_PRIMEIRO some, USE_VNC (só da partida) fica como estava
    assert f"iteracao2 LOTE=2 TIMEOUT=3600 FICA={fica2} VNC={vnc} PRIMEIRO=nada" in out, result
    assert "refresh=78" in out and f"iteracao3 LOTE=2 TIMEOUT=3600 FICA={fica2}" in out, result
    assert "skipping this iteration (exit 78)" in out and "FILHO LOTE=2" in out
    assert ("só vale(m) na partida" in result.stderr and "USE_VNC" in result.stderr) == (mode == "substituir")
    assert "url=" not in out


def test_env_refresh_is_off_by_default(tmp_path):
    result = _env_loader(tmp_path, 'refresh_env_url; echo "rc=$?"', {"WORKER_ENV_URL": "http://127.0.0.1:9/x"})
    assert result.stdout.strip() == "rc=0" and not result.stderr


def test_loop_refreshes_before_each_iteration_after_the_first(entrypoint_text):
    loop = _function_body(entrypoint_text, "execute_with_loop")
    refresh = loop.index('[ "${iteration}" -gt 1 ] && ! refresh_env_url')
    assert loop.index("egress_ready") < refresh < loop.index("Starting iteration #")
    skipped = loop[refresh:loop.index("Starting iteration #")]
    assert "after_execution 78" in skipped and "continue" in skipped and "iteration=$((iteration + 1))" in skipped
    assert 'WORKER_ENV_GIVEN_URL="${WORKER_ENV_GIVEN}"' in _function_body(entrypoint_text, "load_env_url")


def test_export_run_info_clears_the_last_result(tmp_path):
    result_file = tmp_path / "retorno.json"
    result_file.write_text("{}")
    _run_function(tmp_path, ["new_run_id", "export_run_info"], "export_run_info 1 0 ''",
                  env={"WORKER_RESULT_FILE": str(result_file)})
    assert not result_file.exists()


@pytest.mark.parametrize("idle, causa, ping", [("", "@causa:124", "ping end --exit-code 124\n"),
                                               ("idle", "@causa:75:idle", "ping end --exit-code 0 --idle")])
@pytest.mark.parametrize("with_result", [True, False])
def test_after_execution_reports_causa_and_result(tmp_path, idle, causa, ping, with_result):
    rc = "75" if idle else "124"
    result_file = tmp_path / "retorno.json"
    if with_result:
        result_file.write_text('{"processos": 1}')
    result = _run_function(
        tmp_path, ["ping_enabled", "worker_status", "worker_ping", "screen_watch_stop", "page_watch_stop",
                   "page_keep", "after_execution"],
        f"SCREEN_WATCH_PID=''; after_execution {rc} $(date +%s) '{idle}'",
        env={"PING_URL": "http://hc/abc", "WORKER_STATUS": "1", "WORKER_RESULT_FILE": str(result_file)},
        prelude=_FAKE_PYTHON)
    out = result.stdout + "\n"
    assert f"ultima.causa={causa}" in out and ping in out, out
    retorno = f"ultima.retorno=@json:{result_file}" if with_result else "~ultima.retorno"
    assert retorno in out, out


_SINGLE = ["log_post_enabled", "stop_grace", "run_child", "duration_secs", "new_run_id", "single_run_deadline",
           "export_run_info", "run_single"]


def _single_prelude(job):
    return ("before_execution() { :; }\nafter_execution() { echo \"after $1\"; }\nmask_url() { :; }\n"
            "download_script_with_retry() { :; }\nrun_measured() { :; }\n"
            f"download_and_execute() {{ {job}; }}\n")


# exec: o script é o próprio filho do timeout. O GNU timeout (o da imagem) manda o SIGKILL ao grupo
# todo; o do uutils (runner Ubuntu 26.04 do CI) só ao filho, e um neto sobreviveria ao teste.
@pytest.mark.parametrize("job, rc, message", [
    ("exec python3 -c 'import time; time.sleep(30)'", 124, "script stopped with SIGTERM"),
    ("exec python3 -c 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)'", 137,
     "ignored SIGTERM"),
])
def test_deadline_enforce_stops_the_single_run(tmp_path, job, rc, message):
    began = time.monotonic()
    result = _run_function(tmp_path, _SINGLE, "set -e; run_single; echo nunca", prelude=_single_prelude(job),
                           env={"WORKER_DEADLINE_ENFORCE": "1", "WORKER_DEADLINE_SECS": "2", "WORKER_KILL_AFTER": "1",
                                "WORKER_STARTED_AT": str(int(time.time())),
                                "WORKER_RESULT_FILE": str(tmp_path / "r.json")})
    elapsed = time.monotonic() - began
    assert result.returncode == rc and f"after {rc}" in result.stdout and message in result.stdout, result
    assert elapsed < 8, elapsed


def test_deadline_enforce_does_not_start_after_the_deadline(tmp_path):
    marker = tmp_path / "rodou"
    result = _run_function(tmp_path, _SINGLE, "run_single", prelude=_single_prelude(f"touch {marker}"),
                           env={"WORKER_DEADLINE_ENFORCE": "1", "WORKER_DEADLINE_SECS": "2",
                                "WORKER_STARTED_AT": str(int(time.time()) - 10),
                                "WORKER_RESULT_FILE": str(tmp_path / "r.json")})
    assert result.returncode == 124 and not marker.exists() and "not running it" in result.stdout, result


@pytest.mark.parametrize("enforce, secs", [("1", ""), ("0", "2")])
def test_without_enforce_or_deadline_the_script_runs_as_always(tmp_path, enforce, secs):
    result = _run_function(tmp_path, _SINGLE, "run_single", prelude=_single_prelude("sleep 3; return 3"),
                           env={"WORKER_DEADLINE_ENFORCE": enforce, "WORKER_DEADLINE_SECS": secs,
                                "WORKER_STARTED_AT": str(int(time.time())),
                                "WORKER_RESULT_FILE": str(tmp_path / "r.json")})
    assert result.returncode == 3 and "after 3" in result.stdout, result
    assert ("needs WORKER_DEADLINE_SECS" in result.stdout) == (enforce == "1" and not secs)


# --- URLs fora do log e proxy definido à mão -------------------------------------------------

def test_profile_url_is_masked_and_never_in_curl_argv(entrypoint_text):
    body = _function_body(entrypoint_text, "download_chrome_profile")
    assert '$(mask_url "$CHROME_PROFILE_URL")' in body
    assert 'curl_config_url "$CHROME_PROFILE_URL" | curl -fsSL --config -' in body
    assert not re.search(r'curl [^|\n]*"\$CHROME_PROFILE_URL"', body)
    for line in body.splitlines():
        if line.strip().startswith("echo"):
            assert "$CHROME_PROFILE_URL" not in re.sub(r'\$\(mask_url "[^"]*"\)', "", line), line


@pytest.mark.skipif(shutil.which("curl") is None, reason="curl não instalado")
def test_curl_config_url_round_trip(tmp_path):
    """A URL vai pelo stdin do curl (nunca no argv); aspas e barra invertida escapadas."""
    source = tmp_path / "perfil.zip"
    source.write_bytes(b"PK-conteudo")
    out = tmp_path / "out.zip"
    result = _run_function(tmp_path, ["curl_config_url"],
                           f'curl_config_url "$U" | curl -fsS --config - -o "{out}"; curl_config_url \'a"b\\c\'',
                           env={"U": f"file://{source}"})
    assert result.returncode == 0, result.stderr
    assert result.stdout == 'url = "a\\"b\\\\c"\n'
    assert out.read_bytes() == b"PK-conteudo"


def _python_shim(app_dir) -> str:
    """`python /app/x.py` do entrypoint roda o arquivo do repositório."""
    return (f'python() {{ if [ "${{1#/app/}}" != "$1" ]; then local f="{app_dir}/${{1#/app/}}"; shift; '
            f'command python3 "$f" "$@"; else command python3 "$@"; fi; }}\n')


def test_setup_egress_proxy_guards_manual_proxy_first(entrypoint_text):
    body = _function_body(entrypoint_text, "setup_egress_proxy")
    assert body.index("guard_manual_proxy") < body.index("EGRESS_PROXY_URL:-")
    assert body.index("check_manual_proxy") < body.index("EGRESS_PROXY_URL not set, using the server")
    assert "egress_fail" in _function_body(entrypoint_text, "check_manual_proxy")


@pytest.mark.parametrize("env, no_proxy, logged", [
    ({"HTTP_PROXY": "https://pc:SEGREDO@relay.example.com:8080",
      "HTTPS_PROXY": "https://pc:SEGREDO@relay.example.com:8080"},
     "localhost,127.0.0.1,::1", "HTTP_PROXY HTTPS_PROXY"),
    ({"https_proxy": "http://p:3128", "NO_PROXY": ".jus.br"}, ".jus.br,localhost,127.0.0.1,::1", "https_proxy"),
    ({"HTTP_PROXY": "http://127.0.0.1:3128"}, "", ""),  # o repassador local não conta
    ({}, "", ""),
])
def test_guard_manual_proxy(tmp_path, app_dir, env, no_proxy, logged):
    result = _run_function(tmp_path, ["guard_manual_proxy"],
                           'guard_manual_proxy; echo "NP=${NO_PROXY:-}|np=${no_proxy:-}|M=${MANUAL_PROXY_VARS}"',
                           env={"EGRESS_LOCAL_PORT": "3128", **env}, prelude=_python_shim(app_dir))
    assert result.returncode == 0, result.stderr
    assert f"NP={no_proxy}|np={no_proxy}|M={logged}" in result.stdout
    assert "SEGREDO" not in result.stdout + result.stderr
    assert ("bypass it (NO_PROXY)" in result.stdout) == bool(logged)


@pytest.mark.parametrize("required, rc, ran", [("1", 1, False), ("0", 0, True)])
def test_unreachable_manual_proxy_stops_the_container(tmp_path, app_dir, required, rc, ran):
    """Relay fora do alcance do servidor: para na partida (EGRESS_REQUIRED=1), não no webdriver."""
    result = _run_function(
        tmp_path, ["guard_manual_proxy", "check_manual_proxy", "egress_fail", "setup_egress_proxy"],
        "setup_egress_proxy; echo RAN",
        env={"EGRESS_LOCAL_PORT": "3128", "EGRESS_REQUIRED": required, "EGRESS_CHECK_URL": "off",
             "HTTPS_PROXY": "http://pc:SEGREDO@127.0.0.1:9"},
        prelude=_python_shim(app_dir).replace("command python3 \"$f\" \"$@\"",
                                              'case "$1" in unconfigure) return 0;; esac; command python3 "$f" "$@"'))
    assert result.returncode == rc, result.stdout + result.stderr
    assert ("RAN" in result.stdout.splitlines()) == ran
    assert "does not work from this server" in result.stdout and "inacessível" in result.stdout
    assert "SEGREDO" not in result.stdout + result.stderr


@pytest.mark.parametrize("hide", ["0", "1"])
def test_download_urls_only_filtered_in_script(tmp_path, hide):
    keys = ("SCRIPT_URL", "HELPER_URLS", "CHROME_PROFILE_URL")
    urls = {k: "private" for k in (*keys, *(key + "_FILE" for key in keys))}
    child = tmp_path / "child.py"
    child.write_text(f"""import os, subprocess
keys = {list(urls)!r}
assert os.environ['LOTE'] == '42'
for env in (os.environ, dict(line.split('=', 1) for line in subprocess.check_output(['env'], text=True).splitlines())):
    assert all((key in env) == {hide == '0'} for key in keys)
""")
    call = f'''for i in 1 2 3; do
    run_measured job python3 "{child}" || exit 1
    test "$SCRIPT_URL" = private && test "$HELPER_URLS" = private || exit 2
done'''
    result = _run_function(tmp_path, ["run_measured"], call, {**urls, "LOTE": "42", "SCRIPT_HIDE_URLS": hide})
    assert result.returncode == 0, result.stderr


# --- página da falha (PAGE_ON_FAIL) -------------------------------------------------------------------

@pytest.mark.parametrize("rc, idle, page_file, kept", [
    ("3", "", "p.json", True), ("124", "", "p.json", True), ("0", "", "p.json", False),
    ("75", "idle", "p.json", False), ("3", "", "", False)])
def test_page_is_kept_only_when_the_script_fails(tmp_path, rc, idle, page_file, kept):
    page = tmp_path / page_file if page_file else None
    if page:
        page.write_text("{}")
    result = _run_function(
        tmp_path, ["ping_enabled", "worker_status", "worker_ping", "screen_watch_stop", "page_watch_stop",
                   "page_keep", "after_execution"],
        f"SCREEN_WATCH_PID=''; PAGE_WATCH_PID=''; after_execution {rc} $(date +%s) '{idle}'; echo FIM $?",
        env={"WORKER_PAGE_FILE": str(page or ""), "SCREENSHOT_KEEP": "7"}, prelude=_FAKE_PYTHON)
    assert ("page_summary.py keep --keep 7 --stamp 2" in result.stdout) is kept, result.stdout + result.stderr
    assert "FIM 0" in result.stdout and not (page and page.exists())


@pytest.mark.parametrize("page_file, script, expected", [
    ("/x/p.json", "echo PP=$PYTHONPATH; exit 7", "PP=/app/hooks:/app"), ("", "echo PP=$PYTHONPATH; exit 7", "PP=/app")])
def test_hook_reaches_only_the_script(tmp_path, page_file, script, expected):
    result = _run_function(tmp_path, ["run_measured"], f"run_measured x bash -c '{script}'; echo RC=$? FORA=$PYTHONPATH",
                           env={"RESOURCE_SUMMARY": "0", "WORKER_PAGE_FILE": page_file, "PYTHONPATH": "/app"})
    assert result.stdout.split() == [expected, "RC=7", "FORA=/app"], result.stdout + result.stderr


@pytest.mark.parametrize("deadline, loop, enforce, started", [
    (4, "0", "1", True), (4, "1", "0", True), (4, "0", "0", False), (None, "1", "1", False), (1, "1", "1", False)])
def test_page_is_read_before_an_enforced_deadline(tmp_path, deadline, loop, enforce, started):
    """O SIGTERM do prazo fecha o browser junto: a leitura vem antes."""
    fake = tmp_path / "python"
    fake.write_text(f"#!/bin/bash\necho \"$*\" >> {tmp_path}/chamadas\n")
    fake.chmod(0o755)
    end = f"$(( $(date +%s) + {deadline} ))" if deadline else ""
    _run_function(tmp_path, ["page_watch_start", "page_watch_stop"],
                  f"export PATH={tmp_path}:$PATH WORKER_EXEC_DEADLINE={end}; PAGE_WATCH_PID=''; page_watch_start; "
                  "[ -z \"$PAGE_WATCH_PID\" ] || sleep 3.6; page_watch_stop",
                  env={"WORKER_PAGE_FILE": "/x/p.json", "WORKER_LOOP": loop, "WORKER_DEADLINE_ENFORCE": enforce})
    calls = tmp_path / "chamadas"
    assert calls.exists() is started
    if started:
        assert calls.read_text().strip() == "/app/page_summary.py deadline"


@pytest.mark.parametrize("on, expected", [("1", "/app/tmp/pagina.json"), ("0", "nada")])
def test_export_run_info_sets_the_page_file(tmp_path, on, expected):
    result = _run_function(tmp_path, ["new_run_id", "export_run_info"],
                           'export_run_info 1 100 ""; echo "${WORKER_PAGE_FILE:-nada}"',
                           env={"PAGE_ON_FAIL": on, "WORKER_RESULT_FILE": str(tmp_path / "r"), "WORKER_PAGE_FILE": "/velho"})
    assert result.stdout.strip() == expected, result.stderr
