#!/bin/bash
# Entrypoint script for RPA Worker Selenium with script downloading
# Handles downloading scripts from URLs and executing them
# Optionally starts Xvfb, OpenBox, and PJeOffice services
# Supports loop execution with auto-restart and runtime Chrome profile download

set -e

# --- Variables from a JSON (optional; see /app/worker_env.py) -----------------------------------
# WORKER_ENV_FILE / WORKER_ENV_JSON are read here, before the defaults below (so a derived default,
# e.g. PJEOFFICE_CONFIG_FILE, follows them); WORKER_ENV_URL is downloaded in main(), after the egress
# relay. WORKER_ENV_GIVEN: names already set (docker run -e, then each source), which
# WORKER_ENV_MODE=preencher (the default) never overrides. An invalid JSON stops the container (78).
WORKER_ENV_GIVEN=" $(compgen -e | tr '\n' ' ')"
# WORKER_ENV_REFRESH=1: what each variable the URL changes was before it ("=value", or "" = unset),
# kept only in this shell's memory; each iteration goes back to it before the new JSON
declare -A WORKER_ENV_BASE=()
WORKER_ENV_GIVEN_URL=""

# Applies the NUL-separated records written by worker_env.py: "NAME=value" sets, "NAME" unsets,
# "?NAME" remembers the value before the URL (WORKER_ENV_BASE). Never sourced or evaluated.
worker_env_apply() {
    local records="$1" record name
    while IFS= read -r -d '' record; do
        if [[ "$record" == \?* ]]; then
            name="${record#\?}"
            [[ "$name" =~ ^[A-Z][A-Z0-9_]*$ ]] || continue
            if [ -z "${WORKER_ENV_BASE[$name]+x}" ]; then
                if [ -n "${!name+x}" ]; then WORKER_ENV_BASE[$name]="=${!name}"; else WORKER_ENV_BASE[$name]=""; fi
            fi
            continue
        fi
        name="${record%%=*}"
        [[ "$name" =~ ^[A-Z][A-Z0-9_]*$ ]] || continue
        if [[ "$record" == *=* ]]; then
            export "${name}=${record#*=}"
        else
            unset "$name"
        fi
        WORKER_ENV_GIVEN+="${name} "
    done < "$records"
}

# $1 = local | url | refresh (see worker_env.py)
worker_env_load() {
    local stage="$1" records rc=0 given="${WORKER_ENV_GIVEN}" name
    if [ "$stage" = "local" ]; then
        [ -n "${WORKER_ENV_JSON:-}" ] || [ -n "${WORKER_ENV_FILE:-}" ] || return 0
    else
        [ -n "${WORKER_ENV_URL:-}" ] || [ -n "${WORKER_ENV_URL_FILE:-}" ] || return 0
    fi
    # The refresh decides against the names set before the URL: what the URL itself set may change
    [ "$stage" = "refresh" ] && given="${WORKER_ENV_GIVEN_URL}"
    records="$(mktemp)"
    WORKER_ENV_GIVEN="$given" python /app/worker_env.py load --stage "$stage" --out "$records" || rc=$?
    if [ "$rc" -ne 0 ]; then
        rm -f "$records"
        return "$rc"
    fi
    if [ "$stage" = "refresh" ]; then
        for name in "${!WORKER_ENV_BASE[@]}"; do
            if [[ "${WORKER_ENV_BASE[$name]}" == =* ]]; then
                export "${name}=${WORKER_ENV_BASE[$name]#=}"
            else
                unset "$name"
            fi
        done
    fi
    worker_env_apply "$records"
    rm -f "$records"
}

if ! worker_env_load local; then
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] ❌ WORKER_ENV_JSON/WORKER_ENV_FILE invalid: stopping (exit 78) so nothing runs with half the configuration"
    exit 78
fi
# The JSON may carry secrets: the script gets the variables, not the whole JSON
unset WORKER_ENV_JSON

# Export environment variables for child processes
export PYTHONUNBUFFERED=1
export PYTHONDONTWRITEBYTECODE=1
export LANG=${LANG:-pt_BR.UTF-8}
export LC_ALL=${LC_ALL:-pt_BR.UTF-8}
export TZ=${TZ:-America/Sao_Paulo}
export DISPLAY=${DISPLAY:-:99}
export PYTHONPATH="/app:/app/src${PYTHONPATH:+:${PYTHONPATH}}"

# PJeOffice paths - configurable via environment variables
export PJEOFFICE_CONFIG_DIR=${PJEOFFICE_CONFIG_DIR:-/app/.pjeoffice-pro}
export PJEOFFICE_CONFIG_FILE=${PJEOFFICE_CONFIG_FILE:-${PJEOFFICE_CONFIG_DIR}/pjeoffice-pro.config}
export PJEOFFICE_EXECUTABLE=${PJEOFFICE_EXECUTABLE:-/opt/pjeoffice/pjeoffice-pro.sh}
# Max Java heap of PJeOffice (e.g. 512m). Empty keeps the launcher's own -Xmx2048m.
export PJEOFFICE_JAVA_XMX=${PJEOFFICE_JAVA_XMX:-}
# Seconds to wait for PJeOffice to answer on 127.0.0.1:8800 before the first script (it only warns
# when the time runs out). 0 = do not wait.
export PJEOFFICE_WAIT=${PJEOFFICE_WAIT:-20}

# Screen recording configuration
export RECORDING_DIR=${RECORDING_DIR:-/app/recordings}
export RECORDING_FILENAME=${RECORDING_FILENAME:-recording_$(date +%Y%m%d_%H%M%S).mp4}

# Worker configuration
export WORKER_MODE=${WORKER_MODE:-pull}
export WORKER_LOOP=${WORKER_LOOP:-0}
export WORKER_TIMEOUT=${WORKER_TIMEOUT:-3600}  # 1 hour default
export WORKER_RESTART_DELAY=${WORKER_RESTART_DELAY:-120}  # 2 minutes default
# Loop mode: seconds between SIGTERM and SIGKILL when an iteration hits WORKER_TIMEOUT
export WORKER_KILL_AFTER=${WORKER_KILL_AFTER:-30}
# Loop mode: close browsers/drivers left behind by an iteration (0 keeps them)
export WORKER_CLEANUP=${WORKER_CLEANUP:-1}

# Each run tells the script when it started and when it will be stopped (WORKER_EXEC_STARTED_AT,
# WORKER_EXEC_DEADLINE, epoch seconds; see /app/worker_time.py), plus WORKER_ITERATION and
# WORKER_RUN_ID. Loop and standby: the deadline is WORKER_TIMEOUT after the run starts. Single run
# or direct command: WORKER_DEADLINE_SECS after the container starts (e.g. the orchestrator's
# timeout); empty = no deadline.
export WORKER_DEADLINE_SECS=${WORKER_DEADLINE_SECS:-}
# docker stop: seconds the script gets to finish (it receives SIGTERM) before the services (Xvfb,
# PJeOffice...) go down. 0 = as always: services go down at once and the script is not told.
export WORKER_STOP_GRACE=${WORKER_STOP_GRACE:-0}
# Exit code of the container when it is stopped by a signal (docker stop); empty = 0, as always
export WORKER_STOP_EXIT_CODE=${WORKER_STOP_EXIT_CODE:-}
# Loop mode: end the container cleanly (exit 0) after this many iterations / this long (seconds,
# or 30m, 12h, 2d), between iterations, so the restart policy starts a fresh one. 0 = never.
export WORKER_MAX_ITERATIONS=${WORKER_MAX_ITERATIONS:-0}
export WORKER_MAX_UPTIME=${WORKER_MAX_UPTIME:-0}
# Loop mode: end the container (exit 1) after this many failed iterations in a row, so the restart
# policy starts a fresh one instead of repeating the same failure forever. 0 = never.
export WORKER_MAX_FAILURES=${WORKER_MAX_FAILURES:-0}
# Single run (SCRIPT_URL, no loop): 1 = the image itself sends SIGTERM at WORKER_EXEC_DEADLINE
# (WORKER_DEADLINE_SECS) and SIGKILL WORKER_KILL_AFTER seconds later, exit 124/137 as in the loop.
# 0 = the deadline only informs the script, as always.
export WORKER_DEADLINE_ENFORCE=${WORKER_DEADLINE_ENFORCE:-0}
# The script may write a small JSON here (counts, ids...): it goes to status.json (ultima.retorno)
# and to the POST at the end (retorno). Removed before each run.
export WORKER_RESULT_FILE=${WORKER_RESULT_FILE:-/app/tmp/retorno.json}

# Loop mode with WORKER_ENV_URL: 1 = download it again before each iteration (from the second on);
# the variables go back to what they were before the URL, then the new JSON (see worker_env.py)
export WORKER_ENV_REFRESH=${WORKER_ENV_REFRESH:-0}

# Run /app/preflight.py after the services start and stop the container if it fails
# (off by default). PREFLIGHT_ARGS: extra options, e.g. "--browsers chrome --url https://...".
export PREFLIGHT_ON_START=${PREFLIGHT_ON_START:-0}
export PREFLIGHT_ARGS=${PREFLIGHT_ARGS:-}

# Resource summary after each script run (CPU/memory average and peaks, for sizing).
# See /app/resource_usage.py; RESOURCE_LOG="" keeps only the log lines.
export RESOURCE_SUMMARY=${RESOURCE_SUMMARY:-1}
export RESOURCE_SAMPLE_SECS=${RESOURCE_SAMPLE_SECS:-1}
export RESOURCE_LOG=${RESOURCE_LOG:-/app/logs/resources.jsonl}
export RESOURCE_PROCESSES=${RESOURCE_PROCESSES:-1}  # 0: no per-process breakdown

# Files in /app/logs above this size (MB) are rotated (one .1 copy kept); 0 (default) never rotates
export LOG_MAX_MB=${LOG_MAX_MB:-0}

# End of the container (optional): LOG_POST_URL_FILE (preferred) or LOG_POST_URL receives a POST
# with the last LOG_POST_LINES lines, exit code and duration; LOG_POST_FULL=1 attaches the whole
# log (worker.txt). See /app/worker_events.py.
export LOG_POST_LINES=${LOG_POST_LINES:-100}
export LOG_POST_FULL=${LOG_POST_FULL:-0}
export LOG_POST_TIMEOUT=${LOG_POST_TIMEOUT:-8}  # seconds; docker stop waits 10 s by default
export WORKER_LOG=/app/logs/worker.log

# Screenshots of the Xvfb screen when a script fails (off by default): one every
# SCREENSHOT_INTERVAL seconds while it runs, the last ones kept in /app/logs/falhas/<date>/
export SCREENSHOT_ON_FAIL=${SCREENSHOT_ON_FAIL:-0}
export SCREENSHOT_INTERVAL=${SCREENSHOT_INTERVAL:-10}
export SCREENSHOT_KEEP=${SCREENSHOT_KEEP:-20}

# Page as text when a script fails (on by default): address, visible text, messages, console errors and
# the elements with a selector for each, in /app/logs/falhas/<date>/pagina.json. 0 turns it off.
# See /app/page_summary.py.
export PAGE_ON_FAIL=${PAGE_ON_FAIL:-1}

# Loop mode: a script exiting with WORKER_IDLE_EXIT_CODE had nothing to do; each such iteration
# in a row doubles the wait (WORKER_RESTART_DELAY x2, x4...) up to WORKER_IDLE_MAX_DELAY seconds
export WORKER_IDLE_EXIT_CODE=${WORKER_IDLE_EXIT_CODE:-}
export WORKER_IDLE_MAX_DELAY=${WORKER_IDLE_MAX_DELAY:-1800}

# /app/logs/status.json with phase, iteration, last run, counters and startup times (off by default)
export WORKER_STATUS=${WORKER_STATUS:-0}
# PING_URL / PING_URL_FILE (optional): healthchecks.io-style ping before and after each run

# VNC: VNC_PASSWORD_FILE (preferred) or VNC_PASSWORD asks for a password; VNC_VIEW_ONLY=1
# lets viewers watch without clicking or typing. Without a password VNC stays open, as always.
export VNC_VIEW_ONLY=${VNC_VIEW_ONLY:-0}

# Task server configuration (for standby mode)
export TASK_SERVER_PORT=${TASK_SERVER_PORT:-8080}
export TASK_AUTH_TOKEN=${TASK_AUTH_TOKEN:-}

# Firefox Profile
export FIREFOX_PROFILE_DIR=${FIREFOX_PROFILE_DIR:-/root/.mozilla/firefox/selenium.default-release}

# Egress relay (optional, off by default): all outbound traffic leaves through
# EGRESS_PROXY_URL (socks5://, http:// or https://, with user:password) instead of
# the server's own connection. See docs/EGRESS_RELAY.md.
export EGRESS_REQUIRED=${EGRESS_REQUIRED:-1}
export EGRESS_LOCAL_PORT=${EGRESS_LOCAL_PORT:-3128}

# PIDs for background processes
XVFB_PID=""
XVFB_OURS=0  # 1 once the entrypoint started the display itself: ensure_display brings it back
OPENBOX_PID=""
PJEOFFICE_PID=""
FFMPEG_PID=""
VNC_PID=""
NOVNC_PID=""
EGRESS_PID=""
CHILD_PID=""
PAGE_WATCH_PID=""
SCREEN_WATCH_PID=""
STOPPED_BY_SIGNAL=0
# VNC_PASSWORD leaves the environment on the first start; kept here (never exported) in case x11vnc
# has to be started again with the display (ensure_display): it must not come back without a password
unset VNC_PASSWORD_KEPT
VNC_PASSWORD_KEPT=""

# Timestamp function for logging
log_timestamp() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')]"
}

# Which image is running (revision, build, architecture, browsers): /app/image_info.json
log_image_info() {
    local info
    info="$(python /app/image_info.py 2>/dev/null)" || info="🏷️  Imagem: versão desconhecida"
    echo "$(log_timestamp) ${info}"
}

# Values the image cannot use. A wrong duration used to be silent and harmful: `sleep 2min` fails at once,
# so the loop ran with no pause; `timeout 1hora` never ran the script. Those go back to the default. A flag
# that is not 0 or 1 (true, yes...) stays off, as always, but the log now says so.
check_env_values() {
    local entry name default value
    for entry in WORKER_TIMEOUT=3600 WORKER_KILL_AFTER=30 WORKER_RESTART_DELAY=120; do
        name="${entry%%=*}"
        default="${entry#*=}"
        value="${!name}"
        if ! [[ "$value" =~ ^[0-9]+([.][0-9]+)?[smhd]?$ ]]; then
            echo "$(log_timestamp) ⚠️  ${name} is not a duration (use seconds, or 30s, 5m, 2h): using ${default}s"
            export "${name}=${default}"
        fi
    done
    for name in USE_XVFB USE_OPENBOX USE_VNC USE_NOVNC USE_PJEOFFICE USE_SCREEN_RECORDING WORKER_LOOP \
        WORKER_CLEANUP WORKER_STATUS WORKER_DEADLINE_ENFORCE WORKER_ENV_REFRESH RESOURCE_SUMMARY PREFLIGHT_ON_START \
        LOG_POST_FULL SCREENSHOT_ON_FAIL VNC_VIEW_ONLY PAGE_ON_FAIL EGRESS_REQUIRED SCRIPT_HIDE_URLS SCRIPT_CLEANUP; do
        case "${!name:-}" in
            ""|0|1) ;;
            *) echo "$(log_timestamp) ⚠️  ${name} only accepts 1 or 0: the value given counts as OFF (use ${name}=1 to turn it on)" ;;
        esac
    done
    case "${WORKER_MODE}" in
        pull|standby) ;;
        *) echo "$(log_timestamp) ⚠️  WORKER_MODE only accepts pull or standby: running as pull" ;;
    esac
}

# Setup directories with proper permissions
setup_directories() {
    echo "$(log_timestamp) 🖥️  Setting up directories..."
    local dirs=("/app/logs" "/app/tmp" "/app/src" "${RECORDING_DIR}")
    
    for dir in "${dirs[@]}"; do
        if [ ! -d "$dir" ]; then
            mkdir -p "$dir" 2>/dev/null || true
        fi
    done
    
    # Setup PJeOffice directory if PJeOffice is installed
    if [ -d "/opt/pjeoffice" ]; then
        mkdir -p "${PJEOFFICE_CONFIG_DIR}" 2>/dev/null || true
        chmod 755 "${PJEOFFICE_CONFIG_DIR}" 2>/dev/null || true
    fi
    
    # Setup PKI directory for runtime certificate management
    # Note: .pki/nssdb subdirectory is NOT created here - Python manages it at runtime
    # This ensures full control over the NSS database lifecycle (create/reset/import/delete)
    if [ ! -d "/app/.pki" ]; then
        mkdir -p /app/.pki 2>/dev/null || true
        chmod 700 /app/.pki 2>/dev/null || true
    fi
    
    # Same for root user's PKI directory (when running as root)
    if [ ! -d "/root/.pki" ]; then
        mkdir -p /root/.pki 2>/dev/null || true
        chmod 700 /root/.pki 2>/dev/null || true
    fi

    rotate_logs
    return 0
}

# Logs in /app/logs (relay, VNC, resources.jsonl, the scripts' own) grow forever in a
# long-running worker: above LOG_MAX_MB the file is copied to <file>.1 and emptied in place
# (copy + truncate, so a process still writing to it keeps working).
rotate_logs() {
    local max="${LOG_MAX_MB}" file size
    [ "${max}" -gt 0 ] 2>/dev/null || return 0
    for file in /app/logs/*.log /app/logs/*.jsonl; do
        [ -f "$file" ] || continue
        size="$(stat -c %s "$file" 2>/dev/null)" || continue
        if [ "$size" -gt $((max * 1024 * 1024)) ]; then
            cp -f "$file" "${file}.1" && : > "$file"
            echo "$(log_timestamp) 🗂️  Rotated ${file} ($((size / 1024 / 1024)) MB > ${max} MB; previous content in ${file}.1)"
        fi
    done
    return 0
}

# Locks left by a previous run of this same container (docker restart, restart policy):
# /tmp survives a restart and the PID written in a lock usually belongs to another live
# process in the new run (PIDs repeat in containers, often it is the new Xvfb's own PID),
# so Xvfb refuses to start ("Server is already active for display") and Chrome/Firefox
# think the profile is in use. Runs before any service or browser starts; a lock whose
# owner is really running (an Xvfb on the display, any browser) is left alone.
clear_display_lock() {
    local display_num lock pid
    display_num="${DISPLAY#*:}"
    display_num="${display_num%%.*}"
    lock="/tmp/.X${display_num}-lock"
    [ -e "$lock" ] || return 0
    pid="$(tr -dc '0-9' < "$lock" 2>/dev/null)" || pid=""
    if [ -z "$pid" ] || [ "$(cat "/proc/${pid}/comm" 2>/dev/null)" != "Xvfb" ]; then
        rm -f "$lock" "/tmp/.X11-unix/X${display_num}"
        echo "$(log_timestamp) 🧹 Removed stale Xvfb lock ${lock} (from a previous run)"
    fi
}

clear_stale_locks() {
    local file
    local removed=0
    clear_display_lock

    [ -z "$(browser_pids)" ] || return 0
    # Chrome: Singleton* in any profile (tmp, /app, /root, volumes under them);
    # Firefox: the "lock" symlink of the profile
    while IFS= read -r -d '' file; do
        rm -f "$file"
        removed=$((removed + 1))
    done < <(find /tmp /app /root -maxdepth 6 \( -name SingletonLock -o -name SingletonSocket \
        -o -name SingletonCookie \) -print0 2>/dev/null)
    if [ -L "${FIREFOX_PROFILE_DIR}/lock" ] || [ -e "${FIREFOX_PROFILE_DIR}/lock" ]; then
        rm -f "${FIREFOX_PROFILE_DIR}/lock" "${FIREFOX_PROFILE_DIR}/.parentlock"
        removed=$((removed + 1))
    fi
    if [ "$removed" -gt 0 ]; then
        echo "$(log_timestamp) 🧹 Removed ${removed} stale browser profile lock(s) (from a previous run)"
    fi
    remove_browser_temp
    return 0
}

# `url = "..."` line for `curl --config -`: the URL goes through stdin, not argv
curl_config_url() {
    local url="$1"
    url="${url//\\/\\\\}"
    url="${url//\"/\\\"}"
    printf 'url = "%s"\n' "$url"
}

# Download Chrome profile at runtime if not done at build time
download_chrome_profile() {
    if [ -z "$CHROME_PROFILE_URL" ]; then
        echo "$(log_timestamp) ℹ️  CHROME_PROFILE_URL not set, skipping profile download"
        return 0
    fi

    mkdir -p /usr/local/share

    local ZIP_NAME
    local DEST

    # Resolve ZIP name
    if [[ "$CHROME_PROFILE_URL" == *.zip ]]; then
        ZIP_NAME="$(basename "$CHROME_PROFILE_URL")"
    else
        ZIP_NAME="ProfileChrome.zip"
    fi

    DEST="/usr/local/share/$ZIP_NAME"

    # Export canonical path for downstream scripts
    export CHROME_PROFILE_ZIP_PATH="$DEST"

    # If already present, skip download
    if [ -s "$DEST" ]; then
        echo "$(log_timestamp) ✅ Chrome profile ZIP already present: $DEST"
        echo "$(log_timestamp) 📦 CHROME_PROFILE_ZIP_PATH=$CHROME_PROFILE_ZIP_PATH"
        return 0
    fi

    echo "$(log_timestamp) ⬇️  Downloading Chrome profile ZIP from $(mask_url "$CHROME_PROFILE_URL") to $DEST ..."

    # URL through curl's stdin config, never in argv (ps, /proc/<pid>/cmdline)
    if curl_config_url "$CHROME_PROFILE_URL" | curl -fsSL --config - -o "$DEST"; then
        if unzip -tq "$DEST" >/dev/null 2>&1; then
            echo "$(log_timestamp) ✅ Chrome profile ZIP downloaded successfully"
            echo "$(log_timestamp) 📦 CHROME_PROFILE_ZIP_PATH=$CHROME_PROFILE_ZIP_PATH"
            return 0
        else
            echo "$(log_timestamp) ❌ Downloaded file is not a valid ZIP"
            rm -f "$DEST"
            unset CHROME_PROFILE_ZIP_PATH
            return 1
        fi
    else
        echo "$(log_timestamp) ❌ Failed to download Chrome profile ZIP"
        unset CHROME_PROFILE_ZIP_PATH
        return 1
    fi
}

# Stop (EGRESS_REQUIRED=1) or warn when the egress relay does not work
egress_fail() {
    echo "$(log_timestamp) ❌ Egress relay failed: $1"
    if [ "${EGRESS_REQUIRED}" = "1" ]; then
        echo "$(log_timestamp) ❌ EGRESS_REQUIRED=1: stopping so no traffic leaves through the server's own connection"
        exit 1
    fi
    echo "$(log_timestamp) ⚠️  EGRESS_REQUIRED=0: continuing; outbound traffic fails until the relay works"
}

# HTTP(S)_PROXY/ALL_PROXY set by hand: localhost never goes to the proxy. Selenium talks to the
# ChromeDriver at http://localhost:<port> and follows http_proxy unless no_proxy has localhost; a relay
# refuses it ("localhost:35585 is on this PC's own network") and the webdriver never opens.
# Sets MANUAL_PROXY_VARS (names only, never the values).
guard_manual_proxy() {
    local lines
    MANUAL_PROXY_VARS=""
    lines="$(python /app/egress_proxy.py manual-env --port "${EGRESS_LOCAL_PORT}" 2>/dev/null)" || return 0
    MANUAL_PROXY_VARS="$(printf '%s\n' "$lines" | head -n 1)"
    [ -n "${MANUAL_PROXY_VARS}" ] || return 0
    # Only `export NO_PROXY=...`/`no_proxy=...` lines, quoted by shlex
    eval "$(printf '%s\n' "$lines" | tail -n +2 | grep -E '^export (NO_PROXY|no_proxy)=' || true)"
    echo "$(log_timestamp) 🧭 Proxy set by hand (${MANUAL_PROXY_VARS}): localhost/127.0.0.1/::1 always bypass it (NO_PROXY)"
}

# Without EGRESS_PROXY_URL but with HTTP(S)_PROXY set by hand: does that proxy answer from this server?
# Same check as the relay (EGRESS_CHECK_URL; "off" only reaches the proxy), stopping with EGRESS_REQUIRED=1
check_manual_proxy() {
    local result
    echo "$(log_timestamp) 🔎 Checking the proxy set by hand (${MANUAL_PROXY_VARS})..."
    if result="$(python /app/egress_proxy.py check-manual 2>&1)"; then
        echo "$(log_timestamp) ✅ Proxy set by hand answers (${result})"
        echo "$(log_timestamp) 💡 Prefer EGRESS_PROXY_URL: the image then also routes Chrome, Firefox and Java and keeps the password out of the browser"
    else
        egress_fail "proxy set by hand (${MANUAL_PROXY_VARS}) does not work from this server: ${result#egress: }"
    fi
}

# Route all outbound traffic through the egress relay (optional)
setup_egress_proxy() {
    guard_manual_proxy
    if [ -z "${EGRESS_PROXY_URL:-}" ] && [ -z "${EGRESS_PROXY_URL_FILE:-}" ]; then
        python /app/egress_proxy.py unconfigure >/dev/null 2>&1 || true
        if [ -n "${MANUAL_PROXY_VARS}" ]; then
            check_manual_proxy
            return 0
        fi
        echo "$(log_timestamp) ℹ️  EGRESS_PROXY_URL not set, using the server's internet connection"
        return 0
    fi
    if [ -n "${MANUAL_PROXY_VARS}" ]; then
        echo "$(log_timestamp) ℹ️  ${MANUAL_PROXY_VARS} replaced by the EGRESS_PROXY_URL forwarder (127.0.0.1:${EGRESS_LOCAL_PORT})"
    fi

    local env_lines result
    if ! env_lines="$(python /app/egress_proxy.py env --port "${EGRESS_LOCAL_PORT}" 2>&1)"; then
        egress_fail "${env_lines}"
        return 0
    fi

    echo "$(log_timestamp) 🌐 Starting egress relay forwarder on 127.0.0.1:${EGRESS_LOCAL_PORT}..."
    # Restarted automatically if it ever exits; clients never fall back to a direct connection
    (
        while true; do
            python /app/egress_proxy.py serve --listen "127.0.0.1:${EGRESS_LOCAL_PORT}" >> /app/logs/egress_proxy.log 2>&1
            sleep 1
        done
    ) &
    EGRESS_PID=$!

    # HTTP(S)_PROXY, NO_PROXY and JAVA_TOOL_OPTIONS for every child process
    eval "${env_lines}"
    python /app/egress_proxy.py configure --port "${EGRESS_LOCAL_PORT}" >/dev/null

    if result="$(python /app/egress_proxy.py check --port "${EGRESS_LOCAL_PORT}" 2>&1)"; then
        echo "$(log_timestamp) ✅ Outbound traffic via egress relay (exit: ${result})"
    else
        egress_fail "${result}"
    fi
}

setup_firefox_profile() {
    echo "$(log_timestamp) 🦊 Setting up Firefox profile..."

    mkdir -p /root/.mozilla/firefox
    mkdir -p "${FIREFOX_PROFILE_DIR}"

    # Inicializa NSS do perfil se ainda não existir
    if [ ! -f "${FIREFOX_PROFILE_DIR}/cert9.db" ]; then
        certutil -d "sql:${FIREFOX_PROFILE_DIR}" -N --empty-password || true
    fi

    echo "$(log_timestamp) ✅ Firefox profile ready: ${FIREFOX_PROFILE_DIR}"
}

# Signal handling for graceful shutdown
handle_sigterm() {
    STOPPED_BY_SIGNAL=1
    echo "$(log_timestamp) 🛑 Received shutdown signal, cleaning up..."
    stop_script_gracefully || true
    [ -n "$SCREEN_WATCH_PID" ] && kill -TERM "$SCREEN_WATCH_PID" 2>/dev/null || true
    [ -n "$PAGE_WATCH_PID" ] && kill -TERM "$PAGE_WATCH_PID" 2>/dev/null || true
    [ -n "$NOVNC_PID" ] && kill -TERM "$NOVNC_PID" 2>/dev/null || true
    [ -n "$VNC_PID" ] && kill -TERM "$VNC_PID" 2>/dev/null || true
    [ -n "$FFMPEG_PID" ] && kill -TERM "$FFMPEG_PID" 2>/dev/null || true
    [ -n "$XVFB_PID" ] && kill -TERM "$XVFB_PID" 2>/dev/null || true
    [ -n "$OPENBOX_PID" ] && kill -TERM "$OPENBOX_PID" 2>/dev/null || true
    [ -n "$PJEOFFICE_PID" ] && kill -TERM "$PJEOFFICE_PID" 2>/dev/null || true
    [ -n "$EGRESS_PID" ] && kill -TERM "$EGRESS_PID" 2>/dev/null || true
    
    # Wait a moment for FFmpeg to finalize the recording
    if [ -n "$FFMPEG_PID" ]; then
        sleep 2
    fi

    exit "$(stop_exit_code)"
}

# --- Deadline and graceful stop -----------------------------------------------------------------

# Seconds from "N", "Ns", "Nm", "Nh" or "Nd" (as `timeout` takes them); empty if it is not one
duration_secs() {
    local value="$1" number unit
    [[ "$value" =~ ^([0-9]+)([smhd]?)$ ]] || return 0
    number="${BASH_REMATCH[1]}"
    unit="${BASH_REMATCH[2]}"
    case "$unit" in
        m) number=$((number * 60)) ;;
        h) number=$((number * 3600)) ;;
        d) number=$((number * 86400)) ;;
    esac
    echo "$number"
}

# WORKER_STOP_GRACE as a whole number of seconds (anything else: 0, the old behaviour)
stop_grace() {
    local grace="${WORKER_STOP_GRACE:-0}"
    if [[ "$grace" =~ ^[0-9]+$ ]]; then
        echo "$((10#${grace}))"
    else
        echo 0
    fi
}

# Exit code after docker stop: WORKER_STOP_EXIT_CODE (0-255) or 0, as always
stop_exit_code() {
    local code="${WORKER_STOP_EXIT_CODE:-}"
    if [[ "$code" =~ ^[0-9]{1,3}$ ]] && [ "$code" -le 255 ]; then
        echo "$((10#${code}))"
    else
        echo 0
    fi
}

# A fresh id for each run (UUID, as healthchecks.io takes it in ?rid=)
new_run_id() {
    cat /proc/sys/kernel/random/uuid 2>/dev/null || python -c 'import uuid; print(uuid.uuid4())'
}

# Single run or direct command: WORKER_STARTED_AT + WORKER_DEADLINE_SECS, or empty
single_run_deadline() {
    local secs
    [ -n "${WORKER_DEADLINE_SECS}" ] || return 0
    secs="$(duration_secs "${WORKER_DEADLINE_SECS}")"
    if [ -z "$secs" ] || [ "$secs" -eq 0 ]; then
        echo "$(log_timestamp) ⚠️  WORKER_DEADLINE_SECS=${WORKER_DEADLINE_SECS} ignored (use seconds, or 30m, 2h)" >&2
        return 0
    fi
    echo $(( ${WORKER_STARTED_AT:-$(date +%s)} + secs ))
}

# What the script can read about this run: $1 = iteration, $2 = start (epoch), $3 = deadline or empty
export_run_info() {
    export WORKER_ITERATION="$1" WORKER_EXEC_STARTED_AT="$2" WORKER_EXEC_DEADLINE="${3:-}" WORKER_RUN_ID
    WORKER_RUN_ID="$(new_run_id)"
    rm -f "${WORKER_RESULT_FILE}" 2>/dev/null || true
    # Only the script's own process loads the hook that writes this file (PYTHONPATH in run_measured)
    if [ "${PAGE_ON_FAIL:-1}" = "1" ]; then
        export WORKER_PAGE_FILE=/app/tmp/pagina.json
        rm -f "${WORKER_PAGE_FILE}" 2>/dev/null || true
    else
        unset WORKER_PAGE_FILE
    fi
    if [ -n "${WORKER_EXEC_DEADLINE}" ]; then
        echo "$(log_timestamp) ⏳ Run ${WORKER_RUN_ID}: deadline $(date -d "@${WORKER_EXEC_DEADLINE}" '+%Y-%m-%d %H:%M:%S') ($(( WORKER_EXEC_DEADLINE - $2 ))s, WORKER_EXEC_DEADLINE)"
    fi
}

# Alive and not a zombie
process_alive() {
    local stat
    stat="$(cat "/proc/$1/stat" 2>/dev/null)" || return 1
    stat="${stat##*) }"
    [ "${stat:0:1}" != "Z" ]
}

# Processes to tell when the container stops: under $1, the first one of each branch that is not a
# shell, `timeout` or the resource meter (which does not pass signals on under the entrypoint), i.e.
# the script itself. Browsers and drivers below it are left for the script to close.
script_pids() {
    local queue=("$1") pid comm cmdline stat line rest
    while [ "${#queue[@]}" -gt 0 ]; do
        pid="${queue[0]}"
        queue=("${queue[@]:1}")
        comm="$(cat "/proc/${pid}/comm" 2>/dev/null)" || continue
        cmdline="$(tr '\0' ' ' < "/proc/${pid}/cmdline" 2>/dev/null)"
        case "$comm" in
            bash|sh|timeout|*.sh) ;;
            *)
                if [[ "$cmdline" != *"/app/resource_usage.py run "* ]]; then
                    echo "$pid"
                    continue
                fi
                ;;
        esac
        for stat in /proc/[0-9]*/stat; do
            line="$(cat "$stat" 2>/dev/null)" || continue
            rest="${line##*) }"
            read -r _ rest _ <<< "$rest"
            if [ "$rest" = "$pid" ]; then
                line="${stat#/proc/}"
                queue+=("${line%/stat}")
            fi
        done
    done
}

# docker stop with WORKER_STOP_GRACE: SIGTERM to the script, then up to WORKER_STOP_GRACE seconds
# for it to finish while the display, PJeOffice and the relay are still up
stop_script_gracefully() {
    local grace tenths=0 pid pids
    grace="$(stop_grace)"
    [ "$grace" -gt 0 ] && [ -n "$CHILD_PID" ] && process_alive "$CHILD_PID" || return 0
    pids="$(script_pids "$CHILD_PID" || true)"
    echo "$(log_timestamp) ⏳ Asking the script to stop (SIGTERM), up to ${grace}s before the services go down..."
    for pid in $pids; do
        kill -TERM "$pid" 2>/dev/null || true
    done
    while process_alive "$CHILD_PID" && [ "$tenths" -lt $((grace * 10)) ]; do
        sleep 0.1
        tenths=$((tenths + 1))
    done
    if process_alive "$CHILD_PID"; then
        echo "$(log_timestamp) ⚠️  The script did not stop within ${grace}s: stopping the services anyway"
    else
        echo "$(log_timestamp) ✅ Script stopped after $((tenths / 10)).$((tenths % 10))s"
    fi
}

# Loop: time to hand over to a fresh container? $1 = iterations done
recycle_reason() {
    local max_uptime up
    if [[ "${WORKER_MAX_ITERATIONS}" =~ ^[0-9]+$ ]] && [ "${WORKER_MAX_ITERATIONS}" -gt 0 ] \
        && [ "$1" -ge "${WORKER_MAX_ITERATIONS}" ]; then
        echo "$1 iterations (WORKER_MAX_ITERATIONS=${WORKER_MAX_ITERATIONS})"
        return 0
    fi
    max_uptime="$(duration_secs "${WORKER_MAX_UPTIME}")"
    if [ -n "$max_uptime" ] && [ "$max_uptime" -gt 0 ]; then
        up=$(( $(date +%s) - ${WORKER_STARTED_AT:-$(date +%s)} ))
        if [ "$up" -ge "$max_uptime" ]; then
            echo "${up}s running (WORKER_MAX_UPTIME=${WORKER_MAX_UPTIME})"
        fi
    fi
}

unset _WORKER_RUN_DIR
trap handle_sigterm SIGTERM SIGINT
trap on_exit EXIT

# --- What happened, for whoever watches from outside (all optional, off by default) ---

log_post_enabled() {
    [ -n "${LOG_POST_URL:-}" ] || [ -n "${LOG_POST_URL_FILE:-}" ]
}

ping_enabled() {
    [ -n "${PING_URL:-}" ] || [ -n "${PING_URL_FILE:-}" ]
}

# LOG_POST_URL: the entrypoint's output (and the scripts') also goes to /app/logs/worker.log, read
# by the POST at the end. docker logs keeps receiving everything, stdout and stderr apart. The tee
# processes ignore INT/TERM: if they died first, the next echo would kill the entrypoint (SIGPIPE).
capture_output() {
    log_post_enabled || return 0
    mkdir -p "$(dirname "${WORKER_LOG}")" 2>/dev/null || true
    : > "${WORKER_LOG}" 2>/dev/null || return 0
    exec > >(trap '' INT TERM; exec tee -a "${WORKER_LOG}") 2> >(trap '' INT TERM; exec tee -a "${WORKER_LOG}" >&2)
}

# Runs "$@" and returns its exit code. With LOG_POST_URL or WORKER_STOP_GRACE, "$@" runs in the
# background and the shell waits with `wait`: bash only runs the SIGTERM trap after a foreground
# command ends, which on `docker stop` is too late (everything is killed 10 s later) for the POST at
# the end and for telling the script to stop.
run_child() {
    if ! log_post_enabled && [ "$(stop_grace)" -eq 0 ]; then
        "$@"
        return $?
    fi
    "$@" <&0 &
    CHILD_PID=$!
    local rc=0
    wait "$CHILD_PID" || rc=$?
    CHILD_PID=""
    return "$rc"
}

# WORKER_STATUS=1: updates /app/logs/status.json (see worker_events.py status)
worker_status() {
    [ "${WORKER_STATUS}" = "1" ] || return 0
    python /app/worker_events.py status "$@" || true
}

# PING_URL: start | end <exit code> [idle]. Never stops the worker.
worker_ping() {
    ping_enabled || return 0
    if [ "$1" = "start" ]; then
        timeout 15 python /app/worker_events.py ping start || true
    elif [ -n "${3:-}" ]; then
        timeout 15 python /app/worker_events.py ping end --exit-code "$2" --idle || true
    else
        timeout 15 python /app/worker_events.py ping end --exit-code "$2" || true
    fi
}

# SCREENSHOT_ON_FAIL=1: screenshots while the script runs (needs the Xvfb display)
screen_watch_start() {
    [ "${SCREENSHOT_ON_FAIL}" = "1" ] || return 0
    if ! xdpyinfo -display "${DISPLAY}" >/dev/null 2>&1; then
        echo "$(log_timestamp) ⚠️  SCREENSHOT_ON_FAIL=1 needs a display (USE_XVFB=1): no screenshots"
        return 0
    fi
    rm -rf /app/tmp/telas
    python /app/worker_events.py screens watch --dir /app/tmp/telas --interval "${SCREENSHOT_INTERVAL}" &
    SCREEN_WATCH_PID=$!
}

# $1 = exit code, $2 = <date>: a failure keeps the screenshots (plus one taken now) in /app/logs/falhas/<date>/
screen_watch_stop() {
    [ -n "$SCREEN_WATCH_PID" ] || return 0
    kill -TERM "$SCREEN_WATCH_PID" 2>/dev/null || true
    wait "$SCREEN_WATCH_PID" 2>/dev/null || true
    SCREEN_WATCH_PID=""
    if [ "$1" -ne 0 ]; then
        python /app/worker_events.py screens keep --dir /app/tmp/telas --keep "${SCREENSHOT_KEEP}" --stamp "${2:-}" || true
    fi
    rm -rf /app/tmp/telas
}

# PAGE_ON_FAIL=1 with a deadline that stops the script (loop, WORKER_DEADLINE_ENFORCE): the SIGTERM at the
# deadline also closes the browser, so the page is read a few seconds before it.
page_watch_start() {
    [ -n "${WORKER_PAGE_FILE:-}" ] && [ -n "${WORKER_EXEC_DEADLINE:-}" ] || return 0
    [ "${WORKER_LOOP}" = "1" ] || [ "${WORKER_DEADLINE_ENFORCE}" = "1" ] || return 0
    local left=$(( WORKER_EXEC_DEADLINE - $(date +%s) )) lead=8
    [ "$left" -ge 24 ] || lead=$(( left / 3 ))
    [ "$left" -ge 3 ] || return 0
    (
        trap 'kill "$nap" 2>/dev/null; exit 0' TERM
        sleep $(( left - lead )) &
        nap=$!
        wait "$nap"
        exec python /app/page_summary.py deadline
    ) >/dev/null 2>&1 &
    PAGE_WATCH_PID=$!
}

page_watch_stop() {
    [ -n "$PAGE_WATCH_PID" ] || return 0
    kill -TERM "$PAGE_WATCH_PID" 2>/dev/null || true
    wait "$PAGE_WATCH_PID" 2>/dev/null || true
    PAGE_WATCH_PID=""
}

# PAGE_ON_FAIL=1: $1 = exit code, $2 = <date>. A failure keeps the page as text next to the screenshots;
# browsers the script left open (timeout) are read here, before cleanup_iteration closes them.
page_keep() {
    page_watch_stop
    [ -n "${WORKER_PAGE_FILE:-}" ] || return 0
    if [ "$1" -ne 0 ]; then
        timeout -k 1 20 python /app/page_summary.py keep --keep "${SCREENSHOT_KEEP}" --stamp "$2" || true
    fi
    rm -f "${WORKER_PAGE_FILE}" 2>/dev/null || true
}

finish_download() {
    python /app/script_protection.py "$_WORKER_RUN_DIR" || true
    unset _WORKER_RUN_DIR
}

# Before each run of the script (single run or loop iteration)
before_execution() {
    if [ "${SCRIPT_CLEANUP:-0}" = 1 ] && [ -n "${SCRIPT_URL:-}" ]; then
        _WORKER_RUN_DIR=$(mktemp -d /tmp/.worker-run-XXXXXXXX) || return 1
        export _WORKER_RUN_DIR
    fi
    local prazo=()
    if [ -n "${WORKER_EXEC_DEADLINE:-}" ]; then
        prazo=("execucao.prazo=@at:${WORKER_EXEC_DEADLINE}")
    fi
    worker_status fase=executando "iteracao=$1" execucao.inicio=@now "execucao.id=${WORKER_RUN_ID:-}" "${prazo[@]}"
    worker_ping start
    screen_watch_start
    page_watch_start
}

# After each run: $1 = exit code, $2 = start (epoch), $3 = "idle" when the script had nothing to do
after_execution() {
    if [ -n "${_WORKER_RUN_DIR:-}" ]; then finish_download; fi
    local rc="$1" duration=$(( $(date +%s) - $2 )) result stamp
    stamp="$(date +%Y%m%d-%H%M%S)"
    case "$rc" in
        0) result=ok ;;
        124|137) result=tempo_esgotado ;;
        *) result=falha ;;
    esac
    [ "${3:-}" = "idle" ] && result=sem_trabalho
    if [ "$result" = "sem_trabalho" ]; then
        page_keep 0 "$stamp"
        screen_watch_stop 0
        worker_ping end 0 idle
    else
        page_keep "$rc" "$stamp"
        screen_watch_stop "$rc" "$stamp"
        worker_ping end "$rc"
    fi
    # ultima.causa: the exit code in words (see worker_events.causa); ultima.retorno: WORKER_RESULT_FILE
    local retorno="~ultima.retorno"
    [ -f "${WORKER_RESULT_FILE}" ] && retorno="ultima.retorno=@json:${WORKER_RESULT_FILE}"
    local pagina="~ultima.pagina"
    [ -f "/app/logs/falhas/${stamp}/pagina.json" ] && pagina="ultima.pagina=/app/logs/falhas/${stamp}/pagina.json"
    worker_status "ultima.exit_code=${rc}" "ultima.resultado=${result}" "ultima.duracao_s=${duration}" \
        "ultima.causa=@causa:${rc}${3:+:idle}" "$retorno" "$pagina" \
        ultima.fim=@now "ultima.id=${WORKER_RUN_ID:-}" "+contadores.${result}" "~execucao"
}

# EXIT trap: final status and, with LOG_POST_URL, the POST with the log (within LOG_POST_TIMEOUT)
on_exit() {
    local rc=$?
    trap - EXIT
    if [ -n "${_WORKER_RUN_DIR:-}" ]; then finish_download; fi
    [ -n "$SCREEN_WATCH_PID" ] && kill -TERM "$SCREEN_WATCH_PID" 2>/dev/null
    worker_status fase=encerrado "exit_code=${rc}"
    if log_post_enabled; then
        local post_timeout="${LOG_POST_TIMEOUT}"
        [ "$post_timeout" -ge 1 ] 2>/dev/null || post_timeout=8
        local args=(--exit-code "$rc" --mode "${WORKER_RUN_MODE:-}" --started-at "${WORKER_STARTED_AT:-0}"
                    --timeout "${post_timeout}")
        [ "${STOPPED_BY_SIGNAL}" = "1" ] && args+=(--stopped)
        timeout -k 1 "$(( post_timeout + 1 ))" python /app/worker_events.py post "${args[@]}" || true
    fi
    exit "$rc"
}

# Start Xvfb virtual display
start_xvfb() {
    if [ "${USE_XVFB}" != "1" ]; then
        echo "$(log_timestamp) ℹ️  Xvfb disabled (USE_XVFB=${USE_XVFB})"
        return 0
    fi
    
    echo "$(log_timestamp) 🖥️  Starting Xvfb on display ${DISPLAY}..."
    
    # Create X11 socket directory
    mkdir -p /tmp/.X11-unix 2>/dev/null || true
    chmod 1777 /tmp/.X11-unix 2>/dev/null || true
    
    # An X server already answering on this display (shared /tmp/.X11-unix, entrypoint run
    # twice): use it instead of failing to start a second one
    if xdpyinfo -display "${DISPLAY}" >/dev/null 2>&1; then
        echo "$(log_timestamp) ✅ X server already running on ${DISPLAY}, using it"
        return 0
    fi

    # Get screen dimensions
    local width=${SCREEN_WIDTH:-1366}
    local height=${SCREEN_HEIGHT:-768}
    
    # Start Xvfb in background
    Xvfb "${DISPLAY}" -screen 0 "${width}x${height}x24" -nolisten tcp &
    XVFB_PID=$!
    
    # Wait for Xvfb to be ready (if it exits, its error is right above in the log)
    local attempt=0
    while ! xdpyinfo -display "${DISPLAY}" >/dev/null 2>&1; do
        if ! kill -0 "$XVFB_PID" 2>/dev/null; then
            echo "$(log_timestamp) ❌ Xvfb exited during startup (see its error above)"
            XVFB_PID=""
            return 1
        fi
        sleep 0.1
        attempt=$((attempt + 1))
        if [ $attempt -ge 100 ]; then
            echo "$(log_timestamp) ❌ Xvfb failed to start"
            return 1
        fi
    done
    
    XVFB_OURS=1
    echo "$(log_timestamp) ✅ Xvfb started successfully (PID: ${XVFB_PID})"
    return 0
}

openbox_ready() {
    xprop -display "${DISPLAY}" -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q 0x
}

# Something listening on 127.0.0.1:$1?
port_open() {
    (exec 3<> "/dev/tcp/127.0.0.1/$1") 2>/dev/null
}

# Start OpenBox window manager
start_openbox() {
    if [ "${USE_OPENBOX}" != "1" ]; then
        echo "$(log_timestamp) ℹ️  OpenBox disabled (USE_OPENBOX=${USE_OPENBOX})"
        return 0
    fi
    
    # OpenBox requires Xvfb to be running
    if [ "${USE_XVFB}" != "1" ]; then
        echo "$(log_timestamp) ⚠️  OpenBox requires Xvfb (USE_XVFB=1), skipping OpenBox"
        return 0
    fi
    
    echo "$(log_timestamp) 🪟 Setting up OpenBox configuration..."
    
    # Create OpenBox configuration directory
    mkdir -p "${HOME}/.config/openbox" 2>/dev/null || true
    
    # Create a minimal menu.xml if it doesn't exist
    if [ ! -f "${HOME}/.config/openbox/menu.xml" ]; then
        cat > "${HOME}/.config/openbox/menu.xml" << 'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<openbox_menu xmlns="http://openbox.org/3.4/menu">
    <menu id="root-menu" label="Openbox 3">
        <item label="Terminal">
            <action name="Execute">
                <command>xterm</command>
            </action>
        </item>
        <separator />
        <item label="Exit">
            <action name="Exit">
                <prompt>no</prompt>
            </action>
        </item>
    </menu>
</openbox_menu>
EOF
    fi
    
    echo "$(log_timestamp) 🪟 Starting OpenBox window manager..."
    openbox --sm-disable &
    OPENBOX_PID=$!
    
    # Ready when it announces itself on the display (up to 2 s, the fixed wait there used to be)
    local attempt=0
    while [ "$attempt" -lt 20 ] && ! openbox_ready; do
        sleep 0.1
        attempt=$((attempt + 1))
    done
    
    echo "$(log_timestamp) ✅ OpenBox started (PID: ${OPENBOX_PID})"
    return 0
}

# Start PJeOffice
start_pjeoffice() {
    if [ "${USE_PJEOFFICE}" != "1" ]; then
        echo "$(log_timestamp) ℹ️  PJeOffice disabled (USE_PJEOFFICE=${USE_PJEOFFICE})"
        return 0
    fi
    
    if [ ! -f "${PJEOFFICE_EXECUTABLE}" ]; then
        echo "$(log_timestamp) ⚠️  PJeOffice not installed at ${PJEOFFICE_EXECUTABLE}, skipping"
        return 0
    fi
    
    local launcher="${PJEOFFICE_EXECUTABLE}"
    if [ -n "${PJEOFFICE_JAVA_XMX}" ]; then
        launcher="$(pjeoffice_launcher_with_xmx "${PJEOFFICE_JAVA_XMX}")" || launcher="${PJEOFFICE_EXECUTABLE}"
    fi

    echo "$(log_timestamp) 📄 Starting PJeOffice from ${launcher}..."
    "${launcher}" &
    PJEOFFICE_PID=$!
    
    echo "$(log_timestamp) ✅ PJeOffice started (PID: ${PJEOFFICE_PID})"
    return 0
}

# The PJeOffice launcher hardcodes -Xmx2048m (as much as a 2 GB container): with
# PJEOFFICE_JAVA_XMX the same launcher runs from a copy next to it (it finds its files by its
# own directory) with only -Xmx changed. Prints the launcher to run; fails (with a warning) when
# the value or the launcher is not what we expect, and the original launcher is used.
pjeoffice_launcher_with_xmx() {
    local xmx="$1" custom
    if ! [[ "$xmx" =~ ^[0-9]+[mMgG]$ ]]; then
        echo "$(log_timestamp) ⚠️  PJEOFFICE_JAVA_XMX=${xmx} is not like 512m or 1g; keeping the launcher's -Xmx" >&2
        return 1
    fi
    if ! grep -q -- '-Xmx[0-9]*[mMgG]' "${PJEOFFICE_EXECUTABLE}"; then
        echo "$(log_timestamp) ⚠️  no -Xmx in ${PJEOFFICE_EXECUTABLE}; PJEOFFICE_JAVA_XMX ignored" >&2
        return 1
    fi
    custom="$(dirname "${PJEOFFICE_EXECUTABLE}")/.pjeoffice-xmx.sh"
    sed "s/-Xmx[0-9]*[mMgG]/-Xmx${xmx}/" "${PJEOFFICE_EXECUTABLE}" > "$custom" && chmod 755 "$custom" || return 1
    echo "$(log_timestamp) ☕ PJeOffice Java heap limited to ${xmx} (PJEOFFICE_JAVA_XMX)" >&2
    echo "$custom"
}

# PJeOffice takes a second or so to open 127.0.0.1:8800: a script that signs right away would not find
# it. Waits up to PJEOFFICE_WAIT seconds, then only warns.
wait_pjeoffice() {
    [ "${USE_PJEOFFICE}" = "1" ] && [ -n "${PJEOFFICE_PID}" ] || return 0
    if ! [[ "${PJEOFFICE_WAIT}" =~ ^[0-9]+$ ]]; then
        echo "$(log_timestamp) ⚠️  PJEOFFICE_WAIT is not a whole number of seconds: using 20"
        PJEOFFICE_WAIT=20
    fi
    local limit=$((10#${PJEOFFICE_WAIT})) began=$SECONDS
    [ "$limit" -gt 0 ] || return 0
    until curl -s --noproxy '*' -m 2 -o /dev/null http://127.0.0.1:8800/pjeOffice/; do
        if [ $((SECONDS - began)) -ge "$limit" ]; then
            echo "$(log_timestamp) ⚠️  PJeOffice did not answer on 127.0.0.1:8800 within ${limit}s: continuing anyway"
            return 0
        fi
        sleep 0.2
    done
    echo "$(log_timestamp) ✅ PJeOffice answering on 127.0.0.1:8800"
}

# Services that only help (VNC, noVNC, recording): a failure is a warning, never the end of the worker.
# optional_service <name> <command...>
optional_service() {
    local name="$1"
    shift
    if ! "$@"; then
        echo "$(log_timestamp) ⚠️  Continuing without ${name}: the script does not depend on it"
    fi
}

# Loop: is the display started by this entrypoint still answering? Xvfb that died (memory, crash) takes
# OpenBox, x11vnc and PJeOffice with it, and every following iteration would fail without a screen.
ensure_display() {
    [ "$XVFB_OURS" = 1 ] || return 0
    local attempt pid
    for attempt in 1 2 3; do
        [ -n "$XVFB_PID" ] || break
        if process_alive "$XVFB_PID" && timeout 10 xdpyinfo -display "${DISPLAY}" >/dev/null 2>&1; then
            return 0
        fi
        process_alive "$XVFB_PID" || break
        sleep "$attempt"
    done
    echo "$(log_timestamp) 🩹 Display ${DISPLAY} is gone (Xvfb died or stopped answering): starting it again..."
    [ "${USE_PJEOFFICE}" != "1" ] || pkill -TERM -f 'pjeoffice-pro\.jar' 2>/dev/null || true
    for pid in "$FFMPEG_PID" "$VNC_PID" "$PJEOFFICE_PID" "$OPENBOX_PID"; do
        [ -z "$pid" ] || kill -TERM "$pid" 2>/dev/null || true
    done
    sleep 1
    # Whoever ignored it would still hold its port (VNC)
    for pid in "$FFMPEG_PID" "$VNC_PID" "$PJEOFFICE_PID" "$OPENBOX_PID"; do
        [ -z "$pid" ] || kill -KILL "$pid" 2>/dev/null || true
    done
    [ "${USE_PJEOFFICE}" != "1" ] || pkill -KILL -f 'pjeoffice-pro\.jar' 2>/dev/null || true
    if [ -n "$XVFB_PID" ]; then
        kill -KILL "$XVFB_PID" 2>/dev/null || true
        wait "$XVFB_PID" 2>/dev/null || true
    fi
    XVFB_PID="" OPENBOX_PID="" PJEOFFICE_PID="" VNC_PID="" FFMPEG_PID=""
    clear_display_lock
    if ! start_xvfb; then
        [ -z "$XVFB_PID" ] || kill -KILL "$XVFB_PID" 2>/dev/null || true
        XVFB_PID=""  # tried again before the next iteration
        echo "$(log_timestamp) ⚠️  The display did not come back: this iteration runs without it"
        return 0
    fi
    optional_service OpenBox start_openbox
    optional_service PJeOffice start_pjeoffice
    optional_service VNC start_vnc
    if [ -n "$NOVNC_PID" ] && ! kill -0 "$NOVNC_PID" 2>/dev/null; then
        optional_service noVNC start_novnc
    fi
    if [ "${USE_SCREEN_RECORDING}" = "1" ]; then
        export RECORDING_FILENAME="${RECORDING_FILENAME%.mp4}_$(date +%H%M%S).mp4"
        optional_service "screen recording" start_screen_recording
    fi
    wait_pjeoffice
}

# Start screen recording
start_screen_recording() {
    if [ "${USE_SCREEN_RECORDING}" != "1" ]; then
        echo "$(log_timestamp) ℹ️  Screen recording disabled (USE_SCREEN_RECORDING=${USE_SCREEN_RECORDING})"
        return 0
    fi
    
    # Screen recording requires Xvfb to be running
    if [ "${USE_XVFB}" != "1" ]; then
        echo "$(log_timestamp) ⚠️  Screen recording requires Xvfb (USE_XVFB=1), skipping recording"
        return 0
    fi
    
    echo "$(log_timestamp) 🎥 Starting screen recording..."
    
    # Ensure recording directory exists
    mkdir -p "${RECORDING_DIR}" 2>/dev/null || true
    
    # Get screen dimensions
    local width=${SCREEN_WIDTH:-1366}
    local height=${SCREEN_HEIGHT:-768}
    
    # Construct full output path
    local output_file="${RECORDING_DIR}/${RECORDING_FILENAME}"
    
    # Start FFmpeg to record the screen
    # Using x11grab to capture from the Xvfb display
    # Options:
    #   -video_size: screen resolution
    #   -framerate: frames per second (15 fps for smaller file size)
    #   -f x11grab: use X11 screen capture
    #   -i :99: capture from display :99
    #   -c:v libx264: use H.264 codec for good compression
    #   -preset ultrafast: fastest encoding (lower CPU usage)
    #   -pix_fmt yuv420p: pixel format for compatibility
    ffmpeg -video_size "${width}x${height}" \
           -framerate 15 \
           -f x11grab \
           -i "${DISPLAY}" \
           -c:v libx264 \
           -preset ultrafast \
           -pix_fmt yuv420p \
           "${output_file}" \
           > /dev/null 2>&1 &
    
    FFMPEG_PID=$!
    
    # Wait a moment to ensure FFmpeg started successfully
    sleep 1
    
    if ps -p "$FFMPEG_PID" > /dev/null 2>&1; then
        echo "$(log_timestamp) ✅ Screen recording started (PID: ${FFMPEG_PID})"
        echo "$(log_timestamp) 📁 Recording to: ${output_file}"
        return 0
    else
        echo "$(log_timestamp) ❌ Failed to start screen recording"
        FFMPEG_PID=""
        return 1
    fi
}

# Start VNC server for remote debugging
start_vnc() {
    if [ "${USE_VNC}" != "1" ]; then
        echo "$(log_timestamp) ℹ️  VNC server disabled (USE_VNC=${USE_VNC})"
        return 0
    fi
    
    # VNC requires Xvfb to be running
    if [ "${USE_XVFB}" != "1" ]; then
        echo "$(log_timestamp) ⚠️  WARNING: VNC server requires Xvfb (USE_XVFB=1), skipping VNC"
        return 0
    fi
    
    echo "$(log_timestamp) 🖥️  Starting VNC server..."
    
    # Get VNC port configuration
    local vnc_port=${VNC_PORT:-5900}
    # First of all: if this start fails, a later one (ensure_display) must still ask for the password
    [ -z "${VNC_PASSWORD:-}" ] || VNC_PASSWORD_KEPT="${VNC_PASSWORD}"
    unset VNC_PASSWORD
    # With IPv6 and only the IPv4 port taken, x11vnc starts on [::] alone and reports success, while
    # whoever connects reaches the other service
    if port_open "$vnc_port"; then
        echo "$(log_timestamp) ⚠️  Failed to start VNC server: port ${vnc_port} already in use"
        return 1
    fi

    # Password (optional): written to a 0600 file that x11vnc reads and deletes (rm:), never
    # in argv; the variable is dropped so the scripts do not inherit it
    local auth=(-nopw) auth_note="no password"
    local password_file=/tmp/.x11vnc-passwd
    if [ -n "${VNC_PASSWORD_FILE:-}" ] || [ -n "${VNC_PASSWORD_KEPT}" ]; then
        (
            umask 077
            if [ -n "${VNC_PASSWORD_FILE:-}" ]; then
                head -n 1 "${VNC_PASSWORD_FILE}"
            else
                printf '%s\n' "${VNC_PASSWORD_KEPT}"
            fi
        ) > "$password_file" 2>/dev/null
        if [ -s "$password_file" ]; then
            auth=(-passwdfile "rm:${password_file}")
            auth_note="password required"
        else
            rm -f "$password_file"
            echo "$(log_timestamp) ⚠️  VNC_PASSWORD_FILE unreadable or empty: skipping VNC (it would be open without a password)"
            return 0
        fi
    fi
    if [ "${VNC_VIEW_ONLY}" = "1" ]; then
        auth+=(-viewonly)
        auth_note="${auth_note}, view only"
    fi
    
    # Start x11vnc server
    # Options:
    #   -display: specify X display to connect to
    #   -forever: keep listening for new connections (don't exit after first client disconnects)
    #   -shared: allow multiple VNC clients to connect simultaneously
    #   -rfbport: VNC server port
    #   -nopw / -passwdfile: no password (trusted networks only) or VNC_PASSWORD(_FILE)
    #   -viewonly: VNC_VIEW_ONLY=1
    #   -bg: run in background
    #   -o: log file location
    x11vnc -display "${DISPLAY}" \
           -forever \
           -shared \
           -rfbport "${vnc_port}" \
           "${auth[@]}" \
           -bg \
           -o /app/logs/x11vnc.log
    
    # -bg returns once x11vnc is set up (or failed); the PID shows up right after
    local attempt=0
    VNC_PID=""
    while [ -z "$VNC_PID" ] && [ "$attempt" -lt 10 ]; do
        VNC_PID=$(pgrep -f "x11vnc.*${DISPLAY}" | head -1)
        [ -n "$VNC_PID" ] || sleep 0.1
        attempt=$((attempt + 1))
    done
    
    if [ -n "$VNC_PID" ] && ps -p "$VNC_PID" > /dev/null 2>&1; then
        echo "$(log_timestamp) ✅ VNC server started successfully (PID: ${VNC_PID})"
        echo "$(log_timestamp) 🌐 VNC server listening on port: ${vnc_port} (${auth_note})"
        echo "$(log_timestamp) 💡 Connect with: vncviewer <container-ip>:${vnc_port}"
        return 0
    else
        rm -f "$password_file"
        echo "$(log_timestamp) ⚠️  Failed to start VNC server (port ${vnc_port} in use? see /app/logs/x11vnc.log)"
        VNC_PID=""
        return 1
    fi
}

# Start noVNC with websockify for browser-based VNC access
start_novnc() {
    if [ "${USE_NOVNC}" != "1" ]; then
        echo "$(log_timestamp) ℹ️  noVNC disabled (USE_NOVNC=${USE_NOVNC})"
        return 0
    fi
    
    # noVNC requires VNC to be running
    if [ "${USE_VNC}" != "1" ]; then
        echo "$(log_timestamp) ⚠️  noVNC requires VNC server (USE_VNC=1), skipping noVNC"
        return 0
    fi
    
    if [ -z "$VNC_PID" ]; then
        echo "$(log_timestamp) ⚠️  VNC server is not running, skipping noVNC"
        return 0
    fi
    
    # Check if noVNC is installed
    if [ ! -d "/opt/novnc" ] || ! command -v websockify &> /dev/null; then
        echo "$(log_timestamp) ⚠️  noVNC or websockify not installed, skipping noVNC"
        return 0
    fi
    
    echo "$(log_timestamp) 🌐 Starting noVNC with websockify..."
    
    # Get configuration
    local vnc_port=${VNC_PORT:-5900}
    local novnc_port=${NOVNC_PORT:-6080}
    if port_open "$novnc_port"; then
        echo "$(log_timestamp) ⚠️  Failed to start noVNC: port ${novnc_port} already in use"
        return 1
    fi
    
    # Start websockify to proxy VNC through WebSocket for noVNC
    # Options:
    #   --web: path to noVNC web files
    #   localhost:5900: VNC server to connect to
    #   0.0.0.0:6080: WebSocket server to listen on (accessible from outside container)
    /usr/local/bin/websockify --web /opt/novnc 0.0.0.0:${novnc_port} localhost:${vnc_port} > /app/logs/novnc.log 2>&1 &
    
    NOVNC_PID=$!
    
    # Ready when the port answers and websockify is still there
    local attempt=0
    while [ "$attempt" -lt 50 ] && kill -0 "$NOVNC_PID" 2>/dev/null && ! port_open "$novnc_port"; do
        sleep 0.1
        attempt=$((attempt + 1))
    done
    
    if [ -n "$NOVNC_PID" ] && ps -p "$NOVNC_PID" > /dev/null 2>&1; then
        echo "$(log_timestamp) ✅ noVNC started successfully (PID: ${NOVNC_PID})"
        echo "$(log_timestamp) 🌐 noVNC listening on port: ${novnc_port}"
        echo "$(log_timestamp) 💡 Access via browser: http://<container-ip>:${novnc_port}/vnc.html"
        return 0
    else
        echo "$(log_timestamp) ⚠️  Failed to start noVNC (port ${novnc_port} in use? see /app/logs/novnc.log)"
        NOVNC_PID=""
        return 1
    fi
}

# URL safe for logs: hides user:password and every query value (tokens, signatures).
# The URL goes through stdin so it never shows up in `ps`.
mask_url() {
    printf '%s' "$1" | python /app/script_downloader.py --mask 2>/dev/null || echo "***"
}

# Function to download script with retry and backoff
download_script_with_retry() {
    local url="$1"
    local max_time=90
    local attempt=1
    local refused=0
    local wait_time=5
    local start_time
    start_time=$(date +%s)

    echo "$(log_timestamp) ⬇️  Downloading script from: $(mask_url "$url")"

    while true; do
        local current_time
        current_time=$(date +%s)
        local elapsed=$((current_time - start_time))

        if [ $elapsed -ge $max_time ]; then
            echo "$(log_timestamp) ❌ Download timeout after ${elapsed}s (max ${max_time}s)"
            return 1
        fi

        echo "$(log_timestamp) 🔄 Download attempt $attempt (elapsed: ${elapsed}s)..."

        # Run the script downloader (exit 3: SCRIPT_SHA256 mismatch, retrying does not help)
        local rc=0
        python /app/script_downloader.py || rc=$?
        if [ "$rc" -eq 0 ]; then
            echo "$(log_timestamp) ✅ Script downloaded successfully"
            return 0
        fi
        if [ "$rc" -eq 6 ]; then
            return 6  # downloaded, but empty: the caller runs the smoke test
        fi
        if [ "$rc" -eq 4 ]; then
            echo "$(log_timestamp) SCRIPT_PROTECTION failed"
            return 1
        fi
        if [ "$rc" -eq 3 ]; then
            echo "$(log_timestamp) ❌ The downloaded script does not match SCRIPT_SHA256: not running it"
            return 1
        fi

        # Exit 5: the address answered, but without the script (401/403/404/410, or a web page such as a
        # login screen). Worth two more tries, not the whole 90 s.
        if [ "$rc" -eq 5 ]; then
            refused=$((refused + 1))
            if [ "$refused" -ge 3 ]; then
                echo "$(log_timestamp) ❌ The address answers but does not deliver the script (see above): check SCRIPT_URL and its token"
                return 1
            fi
        else
            refused=0
        fi

        attempt=$((attempt + 1))

        # Exponential backoff: 5s, 10s, 20s, 40s
        echo "$(log_timestamp) ⏳ Waiting ${wait_time}s before retry..."
        sleep $wait_time
        wait_time=$((wait_time * 2))

        # Cap wait time at 40s
        if [ $wait_time -gt 40 ]; then
            wait_time=40
        fi
    done
}

# Runs "$@" and, with RESOURCE_SUMMARY=1, prints how much CPU/memory the container used
# meanwhile (average, p95, peak). The exit code is the command's own.
run_measured() {
    local label="$1"
    shift
    local -a filtered=()
    if [ "${SCRIPT_HIDE_URLS:-0}" = 1 ]; then
        filtered=(env -u SCRIPT_URL -u HELPER_URLS -u CHROME_PROFILE_URL
                  -u SCRIPT_URL_FILE -u HELPER_URLS_FILE -u CHROME_PROFILE_URL_FILE -u _WORKER_RUN_DIR)
    elif [ -n "${_WORKER_RUN_DIR:-}" ]; then
        filtered=(env -u _WORKER_RUN_DIR)
    fi
    if [ -n "${WORKER_PAGE_FILE:-}" ]; then
        [ "${#filtered[@]}" -gt 0 ] || filtered=(env)
        filtered+=("PYTHONPATH=/app/hooks:${PYTHONPATH}")
    fi
    if [ "${RESOURCE_SUMMARY}" = "1" ] && [ -f /app/resource_usage.py ]; then
        "${filtered[@]}" python /app/resource_usage.py run --label "${label}" -- "$@"
    else
        "${filtered[@]}" "$@"
    fi
}

# Function to download and execute a script
download_and_execute() {
    echo "$(log_timestamp) 🔍 Checking for SCRIPT_URL environment variable..."

    if [ -n "$SCRIPT_URL" ]; then
        echo "$(log_timestamp) 🎯 SCRIPT_URL detected: $(mask_url "$SCRIPT_URL")"

        # Download with retry logic
        local download=0
        download_script_with_retry "$SCRIPT_URL" || download=$?
        if [ "$download" -eq 6 ]; then
            echo "$(log_timestamp) ⚠️  The downloaded script is EMPTY: running the default smoke test (/app/smoke_test.py), none of your code runs"
            run_measured smoke_test.py python /app/smoke_test.py
            return $?
        fi
        if [ "$download" -ne 0 ]; then
            echo "$(log_timestamp) ❌ ERROR: Script download failed after retries"
            return 1
        fi

        # Determine the downloaded script path
        SCRIPT_PATH=$(python -c "
import os
import sys
sys.path.insert(0, '/app')
from script_downloader import get_filename_from_url
from script_protection import artifact_name

url = os.getenv('SCRIPT_URL')
if url:
    print(f'/tmp/{artifact_name(get_filename_from_url(url))}')
else:
    sys.exit(1)
")

        # Validate script exists
        if [ -z "$SCRIPT_PATH" ]; then
            echo "$(log_timestamp) ❌ ERROR: Failed to determine script path"
            return 1
        fi

        if [ ! -f "$SCRIPT_PATH" ]; then
            echo "$(log_timestamp) ❌ ERROR: Downloaded script not found at $SCRIPT_PATH"
            return 1
        fi

        echo "$(log_timestamp) ▶️  Executing downloaded script: $SCRIPT_PATH"
        run_measured "$(basename "$SCRIPT_PATH")" python "$SCRIPT_PATH"
        return $?
    else
        echo "$(log_timestamp) ⚠️  SCRIPT_URL is empty: running the default smoke test (/app/smoke_test.py), none of your code runs"
        run_measured smoke_test.py python /app/smoke_test.py
        return $?
    fi
}

# Before each loop iteration: with the egress relay on, is it still working?
# Same check as at startup (EGRESS_CHECK_URL; "off" only probes the relay itself).
# Without the relay this is a no-op.
egress_ready() {
    [ -n "${EGRESS_PID}" ] || return 0
    local result
    if result="$(python /app/egress_proxy.py check --port "${EGRESS_LOCAL_PORT}" 2>&1)"; then
        return 0
    fi
    echo "$(log_timestamp) ⚠️  Egress relay unavailable, skipping this iteration: ${result}"
    return 1
}

# PIDs of browsers and drivers (Chrome, Firefox, chromedriver, uc_driver, geckodriver).
# Matched by executable, so services (Xvfb, OpenBox, PJeOffice, VNC, relay) never match.
browser_pids() {
    local link exe pid
    for link in /proc/[0-9]*/exe; do
        exe="$(readlink "$link" 2>/dev/null)" || continue
        case "$exe" in
            /opt/chrome/*|/opt/firefox/*|*/chromedriver|*/chromedriver\ *|*/uc_driver|*/uc_driver\ *|*/geckodriver|*/geckodriver\ *) ;;
            *) continue ;;
        esac
        pid="${link#/proc/}"
        echo "${pid%/exe}"
    done
}

# After each loop iteration: browsers/drivers the script left open (crash, timeout, no quit())
# keep using CPU and memory in the next one. Close them (TERM, then KILL after 5s) and remove
# their temporary profiles. WORKER_CLEANUP=0 skips this.
cleanup_iteration() {
    [ "${WORKER_CLEANUP}" = "1" ] || return 0
    local pids count waited=0
    pids="$(browser_pids)"
    if [ -n "$pids" ]; then
        count="$(echo "$pids" | wc -l)"
        echo "$(log_timestamp) 🧹 Closing ${count} browser/driver process(es) left by the iteration..."
        # shellcheck disable=SC2086
        kill -TERM $pids 2>/dev/null || true
        while [ -n "$(browser_pids)" ] && [ "$waited" -lt 5 ]; do
            sleep 1
            waited=$((waited + 1))
        done
        pids="$(browser_pids)"
        if [ -n "$pids" ]; then
            # shellcheck disable=SC2086
            kill -KILL $pids 2>/dev/null || true
            sleep 1
        fi
    fi
    if [ -z "$(browser_pids)" ]; then
        remove_browser_temp
    fi
    return 0
}

# Temporary profiles of browsers that are no longer running (chromedriver/geckodriver create
# them per session; killed browsers leave them behind, and /dev/shm counts as memory). Chrome used to
# name them .org.chromium.Chromium.*; since the 15x series there is no leading dot. SeleniumBase (UC)
# keeps its profile in a Python temporary directory (/tmp/tmpxxxxxxxx): removed only when it is a
# browser profile inside. Only call it when no browser is running.
remove_browser_temp() {
    rm -rf /tmp/{,.}org.chromium.Chromium.* /tmp/{,.}com.google.Chrome.* /tmp/rust_mozprofile* \
        /dev/shm/{,.}org.chromium.Chromium.* /dev/shm/{,.}com.google.Chrome.* 2>/dev/null || true
    local dir
    for dir in /tmp/tmp????????; do
        [ -d "$dir" ] && [ ! -L "$dir" ] || continue
        if [ -f "$dir/Local State" ] || [ -f "$dir/DevToolsActivePort" ] || [ -f "$dir/Default/Preferences" ]; then
            rm -rf "$dir" 2>/dev/null || true
        fi
    done
}

# PREFLIGHT_ON_START=1: is the worker ready (browsers, A1, relay, PJeOffice)? Runs once, after
# the services start and before the first task; a failure stops the container (exit 1).
preflight_on_start() {
    [ "${PREFLIGHT_ON_START}" = "1" ] || return 0
    local args=()
    read -r -a args <<< "${PREFLIGHT_ARGS}"
    echo "$(log_timestamp) 🩺 PREFLIGHT_ON_START=1: checking the worker before the first task..."
    if python /app/preflight.py --json /app/logs/preflight.json "${args[@]}"; then
        echo "$(log_timestamp) ✅ Preflight passed (report: /app/logs/preflight.json)"
        return 0
    fi
    echo "$(log_timestamp) ❌ Preflight failed: stopping before the first task (report: /app/logs/preflight.json)"
    exit 1
}

# WORKER_IDLE_EXIT_CODE: a valid exit code (1-255, not 124/137 used by the timeout), or empty
idle_exit_code() {
    local code="${WORKER_IDLE_EXIT_CODE}"
    [ -n "$code" ] || return 0
    if [[ "$code" =~ ^[0-9]+$ ]] && [ "$code" -ge 1 ] && [ "$code" -le 255 ] \
        && [ "$code" -ne 124 ] && [ "$code" -ne 137 ]; then
        echo "$code"
    fi
}

# Wait after $1 idle iterations in a row: WORKER_RESTART_DELAY doubled once per idle iteration,
# never above WORKER_IDLE_MAX_DELAY (nor below WORKER_RESTART_DELAY)
idle_delay() {
    local count="$1" delay="${WORKER_RESTART_DELAY}" cap="${WORKER_IDLE_MAX_DELAY}"
    [ "$delay" -ge 1 ] 2>/dev/null || delay=1
    [ "$cap" -ge "$delay" ] 2>/dev/null || cap="$delay"
    while [ "$count" -gt 0 ] && [ "$delay" -lt "$cap" ]; do
        delay=$((delay * 2))
        count=$((count - 1))
    done
    [ "$delay" -le "$cap" ] || delay="$cap"
    echo "$delay"
}

# Execute script in loop mode with restart
execute_with_loop() {
    echo "$(log_timestamp) 🔁 Worker loop mode enabled (timeout: ${WORKER_TIMEOUT}s + ${WORKER_KILL_AFTER}s to stop, restart delay: ${WORKER_RESTART_DELAY}s)"

    # The iteration runs in a child bash (so `timeout` can kill it) using the same
    # functions as single-run mode
    export -f log_timestamp mask_url download_script_with_retry run_measured download_and_execute

    local iteration=1 idle_code idle_count=0 failures=0
    idle_code="$(idle_exit_code)"
    if [ -n "${WORKER_IDLE_EXIT_CODE}" ] && [ -z "$idle_code" ]; then
        echo "$(log_timestamp) ⚠️  WORKER_IDLE_EXIT_CODE=${WORKER_IDLE_EXIT_CODE} ignored (use 1-255, except 124 and 137)"
    elif [ -n "$idle_code" ]; then
        echo "$(log_timestamp) 💤 Exit code ${idle_code} means \"nothing to do\": waits double up to ${WORKER_IDLE_MAX_DELAY}s"
    fi
    if [ -n "${WORKER_DEADLINE_SECS}" ]; then
        echo "$(log_timestamp) ℹ️  WORKER_DEADLINE_SECS does not apply to the loop: each iteration's deadline is WORKER_TIMEOUT"
    fi

    while true; do
        echo ""
        if ! egress_ready; then
            local retry_delay="${WORKER_RESTART_DELAY}"
            [ "${retry_delay}" -ge 10 ] 2>/dev/null || retry_delay=10
            echo "$(log_timestamp) 💤 Checking the egress relay again in ${retry_delay}s..."
            run_child sleep "${retry_delay}" || true
            continue
        fi

        local began exit_code=0 idle="" deadline="" timeout_secs recycle
        if [ "${iteration}" -gt 1 ] && ! refresh_env_url; then
            began=$(date +%s)
            export_run_info "${iteration}" "$began" ""
            after_execution 78 "$began"
            iteration=$((iteration + 1))
            echo "$(log_timestamp) 💤 Trying WORKER_ENV_URL again in ${WORKER_RESTART_DELAY}s..."
            worker_status fase=esperando "proxima_em=@in:${WORKER_RESTART_DELAY}"
            run_child sleep "${WORKER_RESTART_DELAY}" || true
            continue
        fi

        ensure_display

        echo "$(log_timestamp) 🚀 Starting iteration #${iteration}..."
        began=$(date +%s)
        timeout_secs="$(duration_secs "${WORKER_TIMEOUT}")"
        if [ -n "$timeout_secs" ]; then
            deadline=$((began + timeout_secs))
        fi
        export_run_info "${iteration}" "$began" "$deadline"
        before_execution "${iteration}"

        # Execute script with timeout: SIGTERM to the whole iteration at WORKER_TIMEOUT,
        # SIGKILL WORKER_KILL_AFTER seconds later if it is still running. The child bash
        # traps TERM so it waits for the script: if bash died first, timeout would return
        # at once and a script that ignores SIGTERM would keep running into the next iteration.
        run_child timeout --kill-after="${WORKER_KILL_AFTER}" "${WORKER_TIMEOUT}" bash -c 'trap : TERM; download_and_execute' || exit_code=$?
        if [ $exit_code -eq 0 ]; then
            echo "$(log_timestamp) ✅ Script completed successfully"
        elif [ $exit_code -eq 124 ]; then
            echo "$(log_timestamp) ⏱️  Script timed out after ${WORKER_TIMEOUT}s (stopped with SIGTERM)"
        elif [ $exit_code -eq 137 ]; then
            echo "$(log_timestamp) ⏱️  Script timed out after ${WORKER_TIMEOUT}s and ignored SIGTERM: killed after ${WORKER_KILL_AFTER}s more"
        elif [ -n "$idle_code" ] && [ $exit_code -eq "$idle_code" ]; then
            idle=idle
        else
            echo "$(log_timestamp) ❌ Script failed with exit code: $exit_code"
        fi

        after_execution "$exit_code" "$began" "$idle"
        cleanup_iteration
        rotate_logs

        recycle="$(recycle_reason "${iteration}")"
        if [ -n "$recycle" ]; then
            echo "$(log_timestamp) ♻️  Ending the container after ${recycle}: the restart policy starts a fresh one"
            worker_status fase=reciclando
            return 0
        fi

        if [ $exit_code -eq 0 ] || [ -n "$idle" ]; then
            failures=0
        else
            failures=$((failures + 1))
            if [[ "${WORKER_MAX_FAILURES}" =~ ^[0-9]+$ ]] && [ "${WORKER_MAX_FAILURES}" -gt 0 ] \
                && [ "$failures" -ge "${WORKER_MAX_FAILURES}" ]; then
                echo "$(log_timestamp) ♻️  ${failures} failures in a row (WORKER_MAX_FAILURES=${WORKER_MAX_FAILURES}): ending the container (exit 1) so the restart policy starts a fresh one"
                worker_status fase=reciclando
                return 1
            fi
        fi

        iteration=$((iteration + 1))

        local delay="${WORKER_RESTART_DELAY}"
        if [ -n "$idle" ]; then
            idle_count=$((idle_count + 1))
            delay="$(idle_delay "$idle_count")"
            echo "$(log_timestamp) 💤 Nothing to do (exit ${exit_code}, ${idle_count} in a row): next iteration in ${delay}s"
        else
            idle_count=0
            echo "$(log_timestamp) 💤 Waiting ${delay}s before next iteration..."
        fi
        worker_status fase=esperando "proxima_em=@in:${delay}"
        run_child sleep "${delay}" || true
    done
}

# Main execution
# How the container will run (status.json and the POST at the end)
run_mode() {
    if [ "${WORKER_MODE}" = "standby" ]; then
        echo standby
    elif [ "${WORKER_LOOP}" = "1" ]; then
        echo loop
    elif [ -n "$SCRIPT_URL" ]; then
        echo script
    else
        echo comando
    fi
}

# WORKER_STATUS=1: how long each enabled service took to start (status.json "partida").
# timed_start <name> <its USE_* value> <function>
STARTUP_TIMES=()
timed_start() {
    local name="$1" enabled="$2" began elapsed
    shift 2
    if [ "${WORKER_STATUS}" != "1" ] || [ "$enabled" != "1" ]; then
        "$@"
        return
    fi
    began=$(date +%s%N)
    "$@"
    elapsed=$(( ($(date +%s%N) - began) / 1000000 ))
    STARTUP_TIMES+=("partida.${name}_s=$((elapsed / 1000)).$(( (elapsed % 1000) / 100 ))")
}

# Single run with SCRIPT_URL: the container's exit code is the script's
run_single() {
    local began exit_code=0 deadline remaining
    began=$(date +%s)
    deadline="$(single_run_deadline)"
    export_run_info 1 "$began" "$deadline"
    before_execution 1
    if [ "${WORKER_DEADLINE_ENFORCE}" = "1" ] && [ -z "$deadline" ]; then
        echo "$(log_timestamp) ⚠️  WORKER_DEADLINE_ENFORCE=1 needs WORKER_DEADLINE_SECS: the script runs with no deadline"
    fi
    if [ "${WORKER_DEADLINE_ENFORCE}" = "1" ] && [ -n "$deadline" ]; then
        remaining=$(( deadline - $(date +%s) ))
        if [ "$remaining" -lt 1 ]; then
            echo "$(log_timestamp) ⏱️  The deadline (WORKER_DEADLINE_SECS) passed before the script started: not running it"
            exit_code=124
        else
            # Same as a loop iteration: SIGTERM at the deadline, SIGKILL WORKER_KILL_AFTER seconds later;
            # the child bash traps TERM so it waits for the script
            export -f log_timestamp mask_url download_script_with_retry run_measured download_and_execute
            run_child timeout --kill-after="${WORKER_KILL_AFTER}" "$remaining" bash -c 'trap : TERM; download_and_execute' || exit_code=$?
            if [ $exit_code -eq 124 ]; then
                echo "$(log_timestamp) ⏱️  Deadline reached (WORKER_DEADLINE_SECS=${WORKER_DEADLINE_SECS}): script stopped with SIGTERM"
            elif [ $exit_code -eq 137 ]; then
                echo "$(log_timestamp) ⏱️  Deadline reached and the script ignored SIGTERM: killed after ${WORKER_KILL_AFTER}s more"
            fi
        fi
    else
        run_child download_and_execute || exit_code=$?
    fi
    after_execution "$exit_code" "$began"
    return "$exit_code"
}

# WORKER_ENV_URL (optional): downloaded after the egress relay, so nothing leaves directly. A
# variable it brings that the startup already used is honoured where possible (LOG_POST_URL starts
# the log capture, WORKER_STATUS starts status.json); EGRESS_*, DISPLAY and FIREFOX_PROFILE_DIR are
# refused by worker_env.py. Invalid or unavailable: the container stops with 78.
load_env_url() {
    [ -n "${WORKER_ENV_URL:-}" ] || [ -n "${WORKER_ENV_URL_FILE:-}" ] || return 0
    local post_before=0 status_before="${WORKER_STATUS}" rc=0
    log_post_enabled && post_before=1
    WORKER_ENV_GIVEN_URL="${WORKER_ENV_GIVEN}"
    echo "$(log_timestamp) 🧩 Downloading variables from WORKER_ENV_URL..."
    worker_env_load url || rc=$?
    if [ "$rc" -ne 0 ]; then
        echo "$(log_timestamp) ❌ WORKER_ENV_URL invalid or unavailable: stopping (exit 78) so nothing runs with half the configuration"
        exit 78
    fi
    WORKER_RUN_MODE="$(run_mode)"
    setup_directories >/dev/null
    if [ "$post_before" = "0" ] && log_post_enabled; then
        capture_output
    fi
    if [ "${status_before}" != "1" ] && [ "${WORKER_STATUS}" = "1" ]; then
        worker_status --init "modo=${WORKER_RUN_MODE}" fase=iniciando
    fi
}

# WORKER_ENV_REFRESH=1 (loop): WORKER_ENV_URL again before an iteration. Fails (invalid JSON, URL
# down): returns non-zero and the iteration does not run (exit 78, causa config_invalida); the
# variables stay as in the last good JSON.
refresh_env_url() {
    [ "${WORKER_ENV_REFRESH}" = "1" ] || return 0
    [ -n "${WORKER_ENV_URL:-}" ] || [ -n "${WORKER_ENV_URL_FILE:-}" ] || return 0
    local rc=0
    worker_env_load refresh || rc=$?
    if [ "$rc" -ne 0 ]; then
        echo "$(log_timestamp) ❌ WORKER_ENV_URL invalid or unavailable: skipping this iteration (exit 78)"
        return 78
    fi
}

main() {
    export WORKER_STARTED_AT WORKER_RUN_MODE
    WORKER_STARTED_AT="$(date +%s)"
    WORKER_RUN_MODE="$(run_mode)"
    capture_output
    echo "$(log_timestamp) 🚀 Starting RPA Worker Selenium..."
    log_image_info
    check_env_values
    
    # Setup directories
    setup_directories
    worker_status --init "modo=${WORKER_RUN_MODE}" fase=iniciando
    clear_stale_locks
    setup_firefox_profile

    # Optional egress relay: must come before any download
    setup_egress_proxy
    load_env_url

    # Download Chrome profile at runtime if needed
    download_chrome_profile
    
    # Start optional services
    local services_began
    services_began=$(date +%s%N)
    timed_start xvfb "${USE_XVFB}" start_xvfb
    timed_start openbox "${USE_OPENBOX}" start_openbox
    timed_start pjeoffice "${USE_PJEOFFICE}" start_pjeoffice
    timed_start vnc "${USE_VNC}" optional_service VNC start_vnc
    timed_start novnc "${USE_NOVNC}" optional_service noVNC start_novnc
    optional_service "screen recording" start_screen_recording
    wait_pjeoffice

    # Optional: stop here if the worker is not ready (PREFLIGHT_ON_START=1)
    timed_start preflight "${PREFLIGHT_ON_START}" preflight_on_start
    if [ "${WORKER_STATUS}" = "1" ]; then
        local total_ms=$(( ($(date +%s%N) - services_began) / 1000000 ))
        worker_status fase=pronto "${STARTUP_TIMES[@]}" \
            "partida.total_s=$((total_ms / 1000)).$(( (total_ms % 1000) / 100 ))"
    fi
    
    # Check if we're in standby mode (HTTP server)
    if [ "${WORKER_MODE}" = "standby" ]; then
        echo "$(log_timestamp) 🌐 Worker mode: STANDBY (HTTP server)"
        echo "$(log_timestamp) 🚀 Starting task server on port ${TASK_SERVER_PORT}..."
        worker_status fase=standby
        local rc=0
        run_child python /app/task_server.py || rc=$?
        exit "$rc"
    fi
    
    # Check if we're in loop mode or single execution mode
    if [ "${WORKER_LOOP}" = "1" ]; then
        execute_with_loop
    elif [ -n "$SCRIPT_URL" ]; then
        # Single execution with SCRIPT_URL
        run_single
    else
        # No SCRIPT_URL and no loop mode, execute arguments as normal
        if log_post_enabled; then
            echo "$(log_timestamp) ⚠️  LOG_POST_URL does not apply to a direct command (it replaces the entrypoint): nothing is sent at the end"
        fi
        if [ "${WORKER_DEADLINE_ENFORCE}" = "1" ]; then
            echo "$(log_timestamp) ⚠️  WORKER_DEADLINE_ENFORCE does not apply to a direct command (it replaces the entrypoint)"
        fi
        echo "$(log_timestamp) ▶️  Executing command: $*"
        export_run_info 1 "${WORKER_STARTED_AT}" "$(single_run_deadline)"
        exec "$@"
    fi
}

main "$@"
