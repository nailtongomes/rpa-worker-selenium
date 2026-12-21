#!/usr/bin/env python3
"""
Roda um script seu na imagem, como em produção, e devolve um JSON com o que aconteceu.

    scripts/try-script.py meu.py
    scripts/try-script.py meu.py --helper util.py --env CLIENTE=12 --env API_TOKEN --timeout 300
    scripts/try-script.py meu.py --pfx a1.pfx --password-file senha.txt --image rpa-worker:local

O log do container vai para o stderr; o stdout tem só o JSON, para um agente (ou um jq) ler:

    ok, exit_code, causa        como terminou (causa: ok, falha, tempo_esgotado, ajuda_humana...)
    erro                        exceção que derrubou o script: tipo, mensagem, arquivo e linha
    paginas                     página da falha em texto, com um seletor para cada elemento
    retorno                     o JSON que o script gravou em WORKER_RESULT_FILE
    log                         últimas linhas do script
    recursos, telas, arquivos   CPU e memória, imagens da falha e a cópia de /app/logs

O script é copiado para dentro do container e baixado de lá por SCRIPT_URL, então passa pelo mesmo caminho da
produção (helpers, prazo, medidor, limpeza). Só precisa do Docker. Sobe com Xvfb e OpenBox; ``--env USE_XVFB=0``
muda isso. Os valores de ``--env`` não entram na linha de comando do docker; ``--env NOME`` (sem valor) usa o do
seu ambiente, melhor para segredos.

Exit: o do script; 2 = argumentos inválidos ou Docker indisponível.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import quote

IMAGE = "ghcr.io/nailtongomes/rpa-worker-selenium:latest"
PORT = 8765
ENV_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
FILE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.py")
LOG_LINES = 100
# Servidor de arquivos dentro do container e, quando ele responde, o entrypoint normal da imagem
START = (f"python3 -m http.server {PORT} -b 127.0.0.1 -d /trabalho >/dev/null 2>&1 & "
         f"for _ in $(seq 50); do curl -sf -o /dev/null http://127.0.0.1:{PORT}/ && break; sleep 0.1; done; "
         "exec /app/entrypoint.sh")


class UsageError(ValueError):
    pass


def parse_env(items: list, environ: dict) -> dict:
    env = {}
    for item in items:
        name, has_value, value = item.partition("=")
        if not ENV_KEY.fullmatch(name):
            raise UsageError(f"--env: nome inválido: {name!r}")
        if not has_value:
            if name not in environ:
                raise UsageError(f"--env {name}: não está no seu ambiente (use {name}=valor)")
            value = environ[name]
        env[name] = value
    return env


def build(args, environ: dict) -> tuple[list, dict, dict]:
    """(argv do ``docker create``, variáveis do container, {arquivo local: destino})."""
    files = {}
    for path in [args.script, *args.helper]:
        if not path.is_file():
            raise UsageError(f"arquivo não encontrado: {path}")
        if not FILE_NAME.fullmatch(path.name):
            raise UsageError(f"{path.name}: use um nome .py com letras, números, _ e -")
        files[path] = f"/trabalho/{path.name}"
    base = f"http://127.0.0.1:{PORT}"
    env = {"USE_XVFB": "1", "USE_OPENBOX": "1", "SCREENSHOT_ON_FAIL": "1",
           **parse_env(args.env, environ),
           "SCRIPT_URL": f"{base}/{quote(args.script.name)}", "WORKER_MODE": "pull", "WORKER_LOOP": "0",
           "WORKER_STATUS": "1", "WORKER_DEADLINE_SECS": str(args.timeout), "WORKER_DEADLINE_ENFORCE": "1",
           "WORKER_KILL_AFTER": "10"}
    if args.helper:
        env["HELPER_URLS"] = ",".join(f"{base}/{quote(p.name)}" for p in args.helper)
    if (args.pfx is None) != (args.password_file is None):
        raise UsageError("--pfx e --password-file andam juntos")
    if args.pfx is not None:
        for path, name, target in ((args.pfx, "A1_PFX_PATH", "/run/a1.pfx"),
                                   (args.password_file, "A1_PFX_PASSWORD_FILE", "/run/a1-senha")):
            if not path.is_file():
                raise UsageError(f"arquivo não encontrado: {path}")
            files[path] = target
            env[name] = target
    argv = ["docker", "create", "--init", f"--shm-size={args.shm}", "--name", f"try-{uuid.uuid4().hex[:8]}"]
    for name in env:
        argv += ["-e", name]
    argv += [*args.docker_arg, "--entrypoint", "bash", args.image, "-c", START]
    return argv, env, files


def script_log(text: str) -> str:
    """Só o que o script escreveu: sem a partida da imagem nem o resumo do fim."""
    lines = text.splitlines()
    start = next((i + 1 for i, line in enumerate(lines) if "▶️  Executing downloaded script" in line), 0)
    end = next((i for i in range(start, len(lines)) if "📊 Recursos de " in lines[i]), len(lines))
    return "\n".join(lines[start:end][-LOG_LINES:])


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def collect(exit_code: int, text: str, out: Path) -> dict:
    """Junta status.json, página da falha, recursos e log num resultado só."""
    logs = out / "logs"
    last = read_json(logs / "status.json").get("ultima") or {}
    result = {"ok": exit_code == 0, "exit_code": exit_code, "causa": last.get("causa") or "nao_executou",
              "duracao_s": last.get("duracao_s"), "retorno": last.get("retorno")}
    if last.get("pagina"):
        page = read_json(logs / "falhas" / Path(last["pagina"]).parent.name / "pagina.json")
        result.update(erro=page.get("erro"), paginas=page.get("paginas"))
    result["log"] = script_log(text)
    summaries = [line for line in text.splitlines() if line.startswith("RESOURCE_SUMMARY ")]
    if summaries:
        summary = json.loads(summaries[-1].split(" ", 1)[1])
        result["recursos"] = {k: summary[k] for k in ("cpu", "memoria", "sugestao") if k in summary}
    result["telas"] = sorted(str(p) for p in (logs / "falhas").glob("*/tela-*.jpg"))
    result["arquivos"] = str(out)
    return {k: v for k, v in result.items() if v not in (None, [], "")}


def run(argv: list, env: dict, files: dict, timeout: int, out: Path) -> dict:
    name = argv[argv.index("--name") + 1]
    created = subprocess.run(argv, env={**os.environ, **env}, stdout=subprocess.DEVNULL)
    if created.returncode != 0:
        raise UsageError("o docker não criou o container (mensagem acima)")
    try:
        with tempfile.TemporaryDirectory() as empty:  # docker cp não cria a pasta de destino
            subprocess.run(["docker", "cp", f"{empty}/.", f"{name}:/trabalho"], check=True, capture_output=True)
        for source, target in files.items():
            subprocess.run(["docker", "cp", str(source.resolve()), f"{name}:{target}"], check=True, capture_output=True)
        lines = []
        proc = subprocess.Popen(["docker", "start", "-a", name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace")
        # O prazo é do próprio worker (WORKER_DEADLINE_ENFORCE); isto só cobre um container que não termina
        guard = subprocess.Popen([sys.executable, "-c", "import subprocess, sys, time; time.sleep(int(sys.argv[1])); "
                                  "subprocess.run(['docker', 'kill', sys.argv[2]], capture_output=True)",
                                  str(timeout + 120), name])
        try:
            for line in proc.stdout:
                lines.append(line)
                sys.stderr.write(line)
                sys.stderr.flush()
            code = proc.wait()
        finally:
            guard.kill()
            guard.wait()
        out.mkdir(parents=True, exist_ok=True)
        (out / "worker.txt").write_text("".join(lines), encoding="utf-8")
        subprocess.run(["docker", "cp", f"{name}:/app/logs", str(out)], capture_output=True)
        return collect(code, "".join(lines), out)
    except subprocess.CalledProcessError as exc:
        raise UsageError(f"docker cp falhou: {exc.stderr.decode(errors='replace').strip()}") from None
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("script", type=Path)
    parser.add_argument("--helper", type=Path, action="append", default=[], help="módulo .py importado pelo script")
    parser.add_argument("--env", action="append", default=[], metavar="NOME[=VALOR]", help="variável do script")
    parser.add_argument("--timeout", type=int, default=600, help="prazo do script em segundos (padrão: 600)")
    parser.add_argument("--pfx", type=Path, help="certificado A1 (A1_PFX_PATH no script)")
    parser.add_argument("--password-file", type=Path, help="arquivo com a senha (A1_PFX_PASSWORD_FILE)")
    parser.add_argument("--image", default=IMAGE)
    parser.add_argument("--shm", default="2g", help="--shm-size do container (padrão: 2g)")
    parser.add_argument("--out", type=Path, help="pasta do resultado (padrão: uma temporária)")
    parser.add_argument("--docker-arg", action="append", default=[], help="argumento extra do docker create")
    args = parser.parse_args(argv)
    try:
        if args.timeout < 1:
            raise UsageError("--timeout precisa ser maior que zero")
        command, env, files = build(args, dict(os.environ))
        out = args.out or Path(tempfile.gettempdir()) / f"try-script-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        result = run(command, env, files, args.timeout, out)
    except (UsageError, FileNotFoundError) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return result["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
