#!/usr/bin/env python3
"""
Task Server for RPA Worker Selenium - HTTP Standby Mode
Provides an HTTP endpoint to receive task payloads and trigger script execution on demand.

This server runs in standby mode waiting for POST requests with task payloads.
After receiving a valid task, it downloads and executes the script, then restarts
the container to clear memory and prepare for the next task.

Environment Variables:
- TASK_SERVER_PORT: Port to listen on (default: 8080)
- TASK_AUTH_TOKEN: Optional Bearer token for authentication
- WORKER_TIMEOUT: Timeout for script execution in seconds (default: 3600)
- The script receives WORKER_EXEC_STARTED_AT / WORKER_EXEC_DEADLINE (epoch; the deadline is
  WORKER_TIMEOUT after the task starts), WORKER_ITERATION=1 and WORKER_RUN_ID (see /app/worker_time.py)
- SIGTERM (docker stop with WORKER_STOP_GRACE) is passed on to the running script; the server exits
  when it ends
- RESOURCE_SUMMARY: 1 (default) prints CPU/memory average and peaks after the script
  (/app/resource_usage.py)
- "env" in the task (optional): variables for that script only, validated like WORKER_ENV_JSON
  (/app/worker_env.py); "env_mode" preencher (default, only what is not set) or substituir. What only
  the startup or the loop uses (USE_*, WORKER_TIMEOUT, SCRIPT_URL...) is refused with 400. Values are
  never logged nor echoed back, and secrets among them are masked in the script's output.

Result of each task: the 202 of POST /task brings "run_id" (the script's WORKER_RUN_ID);
GET /task/<run_id> returns its state, exit code, cause, the script's return, last log lines, resources
and, on failure, the exception and the page as text (/app/run_records.py, /app/page_summary.py). It is kept
in /app/logs/runs, so it survives the restart after the task. GET /tasks lists the latest ones.
"""

import os
import re
import signal
import sys
import json
import subprocess
import threading
import time
import pathlib
import tempfile
import uuid
from datetime import datetime
from flask import Flask, request, jsonify
import page_summary
import run_records
import script_protection as protection
from script_downloader import download_file, get_filename_from_url, is_empty, is_permanent, mask_text, mask_url
import worker_env
import worker_events

app = Flask(__name__)

# Global state to track if a task is currently executing
task_executing = False
task_lock = threading.Lock()
# The running script (for SIGTERM) and whether a stop was asked while it ran
current_proc = None
current_run_id = None
stop_requested = threading.Event()

# Configuration from environment variables
TASK_SERVER_PORT = int(os.getenv("TASK_SERVER_PORT", "8080"))
TASK_AUTH_TOKEN = os.getenv("TASK_AUTH_TOKEN", "")
DOWNLOAD_WAITS = (2, 5)  # seconds before the 2nd and the 3rd try


def duration_seconds(value, default=3600) -> int:
    """Seconds from "3600", "90s", "30m", "2h" or "1d" (as the loop takes them); ``default`` otherwise."""
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([smhd]?)", str(value or "").strip())
    if not match:
        return default
    return int(float(match.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)])


WORKER_TIMEOUT = duration_seconds(os.getenv("WORKER_TIMEOUT"))
PAGE_FILE = "/app/tmp/pagina.json"
RESOURCE_USAGE = pathlib.Path(__file__).resolve().parent / "resource_usage.py"


def script_command(destination):
    """Command that runs the script; with RESOURCE_SUMMARY=1 (default) it goes through
    resource_usage.py, which prints CPU/memory average and peaks at the end."""
    cmd = ["python", str(destination)]
    if os.getenv("RESOURCE_SUMMARY", "1") == "1" and RESOURCE_USAGE.is_file():
        return ["python", str(RESOURCE_USAGE), "run", "--label", pathlib.Path(destination).name, "--", *cmd]
    return cmd


def run_info(timeout: int, started: int = None) -> dict:
    """WORKER_* of this run, as the entrypoint sets them in the loop (see /app/worker_time.py)."""
    started = int(time.time()) if started is None else started
    return {
        "WORKER_EXEC_STARTED_AT": str(started),
        "WORKER_EXEC_DEADLINE": str(started + timeout) if timeout > 0 else "",
        "WORKER_ITERATION": "1",
        "WORKER_RUN_ID": str(uuid.uuid4()),
    }


def clear_result() -> None:
    """WORKER_RESULT_FILE of an earlier run must not be reported as this one's (see worker_events)."""
    path = os.getenv("WORKER_RESULT_FILE", "")
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


def page_env(env):
    """Environment of the script with the page-of-the-failure hook (PAGE_ON_FAIL=1, default)."""
    current = os.environ if env is None else env
    if current.get("PAGE_ON_FAIL", "1") != "1" or not current.get("WORKER_PAGE_FILE"):
        return env
    path = current.get("PYTHONPATH") or str(RESOURCE_USAGE.parent)
    return {**current, "PYTHONPATH": f"{RESOURCE_USAGE.parent / 'hooks'}:{path}"}


def download_with_retry(url, destination) -> bool:
    """download_file, with short retries for a network hiccup (not for 404, 403 or a web page)."""
    for wait in (*DOWNLOAD_WAITS, None):
        if download_file(url, destination):
            return True
        if wait is None or is_permanent(url) or stop_requested.wait(wait):
            return False
        print(f"{log_timestamp()} 🔄 Trying the download again...")
    return False


def failure_page():
    """What page_summary kept (or the browsers still open); never breaks the task."""
    try:
        return page_summary.collect()
    except Exception as exc:  # noqa: BLE001
        print(f"{log_timestamp()} ⚠️  Page of the failure not kept: {type(exc).__name__}")
        return None


def handle_sigterm(signum, _frame):
    """docker stop: a running script gets the SIGTERM and the server exits when it ends;
    with no script running, the server exits now."""
    proc = current_proc
    if proc is not None and proc.poll() is None:
        stop_requested.set()
        print(f"{log_timestamp()} 🛑 SIGTERM: passed on to the script; exiting when it ends", flush=True)
        try:
            proc.send_signal(signal.SIGTERM)
        except OSError:
            pass
        return
    sys.stdout.flush()
    os._exit(128 + signum)


def end_server(code: int) -> None:
    """Ends the whole server process (the container then restarts clean, with a restart policy).

    The task runs in a thread, where ``sys.exit`` only ends that thread and the server would keep
    running with the memory of the previous task: ``os._exit`` ends the process."""
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def log_timestamp():
    """Return formatted timestamp for logging."""
    return f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}]"


def validate_auth():
    """
    Validate authentication token if TASK_AUTH_TOKEN is set.
    
    Returns:
        tuple: (bool, str) - (is_valid, error_message)
    """
    if not TASK_AUTH_TOKEN:
        return True, None
    
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return False, "Missing or invalid Authorization header"
    
    token = auth_header[7:]  # Remove "Bearer " prefix
    if token != TASK_AUTH_TOKEN:
        return False, "Invalid authentication token"
    
    return True, None


def validate_payload(payload):
    """
    Validate the task payload.
    
    Args:
        payload: JSON payload from the request
        
    Returns:
        tuple: (bool, str) - (is_valid, error_message)
    """
    # Check required fields
    if not payload:
        return False, "Empty payload"
    
    if "script_url" not in payload:
        return False, "Missing required field: script_url"
    
    if "script_name" not in payload:
        return False, "Missing required field: script_name"
    
    script_url = payload["script_url"]
    script_name = payload["script_name"]
    
    # Validate script_url is HTTPS
    if not script_url.startswith("https://"):
        return False, "script_url must use HTTPS protocol"
    
    # Validate script_name matches the URL
    url_filename = get_filename_from_url(script_url)
    if script_name != url_filename:
        return False, f"script_name '{script_name}' does not match URL filename '{url_filename}'"
    
    # Validate payload field if present
    if "payload" in payload:
        if not isinstance(payload["payload"], dict):
            return False, "payload field must be a JSON object"

    if "env" in payload or "env_mode" in payload:
        try:
            task_env(payload)
        except worker_env.ConfigError as exc:
            return False, f"env: {exc}"

    return True, None


def task_env(payload):
    """(environment of the script, names applied, names kept) for the task's optional "env"."""
    if "env" not in payload and "env_mode" not in payload:
        return None, [], []
    mode = payload.get("env_mode") or ""
    if not isinstance(mode, str):
        raise worker_env.ConfigError("env_mode: use preencher ou substituir")
    return worker_env.task_environment(payload.get("env", {}), mode)


def download_and_execute_script(script_url, script_name, task_payload=None, script_env=None, run_id=None):
    """
    Download and execute the specified script.
    After execution completes, triggers container restart.
    
    Args:
        script_url: URL of the script to download
        script_name: Name of the script file
        task_payload: Optional payload to pass to the script
        script_env: Optional environment of the script (the task's "env" applied)
        run_id: Identification of the run (new one when missing)
    """
    global task_executing, current_proc, current_run_id
    run_dir = None
    destination = None
    info = run_info(WORKER_TIMEOUT)
    if run_id:
        info["WORKER_RUN_ID"] = run_id
    began = time.time()
    url_secrets = [(script_url, mask_url(script_url))]
    # What GET /task/<run_id> says if nothing below gets to replace it
    outcome = {"exit_code": None, "causa": "erro_do_servidor", "secrets": worker_events.secret_values() + url_secrets}

    def record_end():
        run_records.finish(info["WORKER_RUN_ID"], started=began, ended=time.time(), **outcome)

    try:
        os.environ.update(info)
        current_run_id = info["WORKER_RUN_ID"]
        if not run_id:  # POST /task records it before answering
            run_records.start(current_run_id, script_name, began, WORKER_TIMEOUT)
        clear_result()
        if os.getenv("PAGE_ON_FAIL", "1") == "1":
            os.environ["WORKER_PAGE_FILE"] = PAGE_FILE
            page_summary.discard()
        print(f"{log_timestamp()} ⏳ Run {info['WORKER_RUN_ID']}: deadline in {WORKER_TIMEOUT}s (WORKER_EXEC_DEADLINE)")
        print(f"{log_timestamp()} ⬇️  Downloading script from: {mask_url(script_url)}")
        
        # Download the script to /tmp
        temp_path = pathlib.Path("/tmp")
        destination = temp_path / script_name
        
        hide = os.getenv("SCRIPT_HIDE_URLS") == "1"
        if not hide:
            os.environ["SCRIPT_URL"] = script_url
        if os.getenv("SCRIPT_CLEANUP") == "1":
            run_dir = tempfile.mkdtemp(prefix=".worker-run-", dir=temp_path)
        
        if protection.mode() == "off" and not run_dir:
            if not download_with_retry(script_url, str(destination)):
                print(f"{log_timestamp()} ❌ Failed to download script")
                outcome["causa"] = "download_falhou"
                record_end()
                return
            os.chmod(destination, 0o755)
        else:
            prepared = protection.prepare(script_url, destination, download_with_retry, run_dir=run_dir)
            if not prepared:
                outcome["causa"] = "download_falhou"
                raise protection.ProtectionError("Script download failed")
            destination = pathlib.Path(prepared)
        print(f"{log_timestamp()} ✅ Script downloaded successfully: {destination}")
        
        if is_empty(script_url):
            print(f"{log_timestamp()} ⚠️  The downloaded script is EMPTY: none of your code will run")

        # If there's a payload, save it to a JSON file that the script can read
        if task_payload:
            payload_file = temp_path / "task_payload.json"
            with open(payload_file, 'w') as f:
                json.dump(task_payload, f, indent=2)
            os.environ["TASK_PAYLOAD_FILE"] = str(payload_file)
            print(f"{log_timestamp()} 📄 Task payload saved to: {payload_file}")
        
        print(f"{log_timestamp()} ▶️  Executing script with timeout {WORKER_TIMEOUT}s...")

        env = None
        secrets = []
        if script_env is not None:
            # The run's WORKER_* and TASK_PAYLOAD_FILE were set above in os.environ
            env = {**script_env, **{k: os.environ[k] for k in (*info, "SCRIPT_URL", "TASK_PAYLOAD_FILE",
                                                               "WORKER_PAGE_FILE") if k in os.environ}}
            secrets = worker_events.secret_values(env)
            outcome["secrets"] = secrets + outcome["secrets"]

        if hide:
            if env is None:
                env = os.environ.copy()
            for key in ("SCRIPT_URL", "HELPER_URLS", "CHROME_PROFILE_URL"):
                env.pop(key, None)
                env.pop(key + "_FILE", None)

        env = page_env(env)

        # Execute the script with timeout
        # Own process group: on timeout the whole tree (script, browsers) is killed
        proc = subprocess.Popen(
            script_command(destination),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",  # a stray Latin-1 byte in the output must not lose the task's result
            start_new_session=True,
            env=env,
        )
        current_proc = proc
        try:
            stdout, stderr = proc.communicate(timeout=WORKER_TIMEOUT or None)
            stopped = stop_requested.is_set()
            code = proc.returncode if proc.returncode >= 0 else 128 - proc.returncode
            outcome.update(exit_code=code, causa=worker_events.causa(code, stopped=stopped), stdout=stdout,
                           stderr=stderr, page=failure_page() if code != 0 else None)
            if secrets:
                stdout, stderr = worker_events.mask(stdout, secrets), worker_events.mask(stderr, secrets)

            if proc.returncode == 0:
                print(f"{log_timestamp()} ✅ Script completed successfully")
                print(stdout)
            else:
                print(f"{log_timestamp()} ❌ Script failed with exit code: {proc.returncode}")
                print(stdout)
                print(stderr)

        except subprocess.TimeoutExpired:
            page = failure_page()  # before the kill: the browser is still on the page
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            stdout, stderr = proc.communicate()
            outcome.update(exit_code=124, causa=worker_events.causa(124), stdout=stdout, stderr=stderr, page=page)
            print(f"{log_timestamp()} ⏱️  Script timed out after {WORKER_TIMEOUT}s")
        
        record_end()
        page_summary.discard()
        protection.cleanup(run_dir, destination)
        print(f"{log_timestamp()} 📋 Result: GET /task/{info['WORKER_RUN_ID']}")
        print(f"{log_timestamp()} 🔄 Triggering container restart...")
        
        # Wait a moment to ensure logs are flushed
        time.sleep(2)
        
        # Exit with code 0 to trigger container restart (if restart policy is set)
        # The container orchestrator (Docker, Kubernetes) will restart the container
        end_server(0)
        
    except Exception as e:
        # The exception (and its traceback) may repeat the whole URL: masked like every other log line
        print(f"{log_timestamp()} ❌ Error executing script: {mask_text(e, script_url)}")
        import traceback
        details = mask_text(traceback.format_exc(), script_url)
        print(details, file=sys.stderr)
        outcome.setdefault("stderr", details)
        record_end()
        
        # Still trigger restart even on error to clear memory
        print(f"{log_timestamp()} 🔄 Triggering container restart after error...")
        time.sleep(2)
        protection.cleanup(run_dir, destination)
        end_server(1)
    
    finally:
        current_proc = None
        current_run_id = None
        with task_lock:
            task_executing = False
        if stop_requested.is_set():
            print(f"{log_timestamp()} 🛑 Script ended after SIGTERM: stopping the server", flush=True)
            end_server(0)


@app.route('/health', methods=['GET'])
def health():
    """Health check endpoint."""
    return jsonify({
        "status": "healthy",
        "mode": "standby",
        "task_executing": task_executing,
        "run_id": current_run_id,
        "timestamp": datetime.now().isoformat()
    }), 200


@app.route('/task/<run_id>', methods=['GET'])
def task_result(run_id):
    """State and result of a task (see run_records.py). 404: unknown, or older than the ones kept."""
    auth_valid, auth_error = validate_auth()
    if not auth_valid:
        return jsonify({"error": auth_error}), 401
    record = run_records.read(run_id)
    if record is None:
        return jsonify({"error": "Unknown run_id"}), 404
    return jsonify(record), 200


@app.route('/tasks', methods=['GET'])
def task_list():
    """Latest tasks, newest first (without log and pages)."""
    auth_valid, auth_error = validate_auth()
    if not auth_valid:
        return jsonify({"error": auth_error}), 401
    return jsonify({"tasks": run_records.recent()}), 200


@app.route('/task', methods=['POST'])
def receive_task():
    """
    Receive and execute a task.
    
    Expected JSON payload:
    {
        "script_url": "https://example.com/script.py",
        "script_name": "script.py",
        "payload": {
            "key": "value"
        }
    }
    
    Returns:
        JSON response with status
    """
    global task_executing
    
    print(f"{log_timestamp()} 🚀 Task received")
    
    # Validate authentication
    auth_valid, auth_error = validate_auth()
    if not auth_valid:
        print(f"{log_timestamp()} ❌ Authentication failed: {auth_error}")
        return jsonify({"error": auth_error}), 401
    
    # Check if another task is already executing
    with task_lock:
        if task_executing:
            print(f"{log_timestamp()} ⚠️  Task already executing")
            return jsonify({
                "error": "Another task is already executing",
                "status": "conflict",
                "run_id": current_run_id
            }), 409
        
        # Mark as executing
        task_executing = True
    
    try:
        # Get JSON payload
        try:
            payload = request.get_json()
        except Exception as e:
            with task_lock:
                task_executing = False
            print(f"{log_timestamp()} ❌ Invalid JSON: {e}")
            return jsonify({"error": f"Invalid JSON: {str(e)}"}), 400
        
        # Validate payload
        valid, error = validate_payload(payload)
        if not valid:
            with task_lock:
                task_executing = False
            print(f"{log_timestamp()} ❌ Invalid payload: {error}")
            return jsonify({"error": error}), 400
        
        script_url = payload["script_url"]
        script_name = payload["script_name"]
        task_payload = payload.get("payload")
        script_env, applied, kept = task_env(payload)

        print(f"{log_timestamp()} ✅ Task validated successfully")
        print(f"{log_timestamp()} 📝 Script URL: {mask_url(script_url)}")
        print(f"{log_timestamp()} 📝 Script Name: {script_name}")
        if script_env is not None:
            # Names only, never the values
            print(f"{log_timestamp()} 🧩 Task env: {len(applied)} variable(s): {worker_env.names(applied)}"
                  + (f"; {len(kept)} already set, kept (preencher): {worker_env.names(kept)}" if kept else ""))

        # Start execution in a background thread
        # This allows us to return immediately while the script executes
        run_id = str(uuid.uuid4())
        run_records.start(run_id, script_name, time.time(), WORKER_TIMEOUT)
        execution_thread = threading.Thread(
            target=download_and_execute_script,
            args=(script_url, script_name, task_payload, script_env, run_id),
            daemon=True
        )
        execution_thread.start()
        
        return jsonify({
            "status": "accepted",
            "message": "Task accepted and execution started",
            "run_id": run_id,
            "status_url": f"/task/{run_id}",
            "script_url": script_url,
            "script_name": script_name
        }), 202
        
    except Exception as e:
        with task_lock:
            task_executing = False
        print(f"{log_timestamp()} ❌ Error processing task: {mask_text(e)}")
        import traceback
        print(mask_text(traceback.format_exc()), file=sys.stderr)
        return jsonify({"error": f"Internal server error: {str(e)}"}), 500


def main():
    """Start the Flask server."""
    signal.signal(signal.SIGTERM, handle_sigterm)
    run_records.mark_interrupted()
    print(f"{log_timestamp()} 🚀 Starting Task Server in standby mode...")
    print(f"{log_timestamp()} 🌐 Listening on 0.0.0.0:{TASK_SERVER_PORT}")
    
    if TASK_AUTH_TOKEN:
        print(f"{log_timestamp()} 🔒 Authentication enabled (Bearer token required)")
    else:
        print(f"{log_timestamp()} ⚠️  Authentication disabled (TASK_AUTH_TOKEN not set)")
    
    print(f"{log_timestamp()} ⏱️  Script timeout: {WORKER_TIMEOUT}s")
    print(f"{log_timestamp()} 💡 Ready to receive tasks at POST /task")
    print(f"{log_timestamp()} 💡 Health check available at GET /health")
    
    # Run Flask server
    app.run(
        host='0.0.0.0',
        port=TASK_SERVER_PORT,
        debug=False,
        threaded=True
    )


if __name__ == "__main__":
    main()
