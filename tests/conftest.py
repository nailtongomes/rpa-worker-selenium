"""
Fixtures compartilhadas pelos testes.

Layout:
    tests/unit/   -> rodam no host, sem Docker, em segundos
    tests/image/  -> rodam DENTRO da imagem (browsers, display, PJeOffice)
"""

import os
import pathlib
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
APP_DIR = REPO_ROOT / "image" / "app"          # copiado para /app na imagem
DOCKERFILE = REPO_ROOT / "Dockerfile.trixie"
ENTRYPOINT = APP_DIR / "entrypoint.sh"


@pytest.fixture(scope="session")
def repo_root() -> pathlib.Path:
    return REPO_ROOT


@pytest.fixture(scope="session")
def app_dir() -> pathlib.Path:
    return APP_DIR


@pytest.fixture(scope="session")
def dockerfile_text() -> str:
    return DOCKERFILE.read_text(encoding="utf-8")


@pytest.fixture(scope="session")
def entrypoint_text() -> str:
    return ENTRYPOINT.read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _isolated_cache_dir(tmp_path, monkeypatch):
    """smoke_test.py cria CACHE_DIR no import; nunca deixe isso cair em /data."""
    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "cache"))


@pytest.fixture(autouse=True)
def _isolated_runs_dir(tmp_path, monkeypatch):
    """Resultados do standby (run_records.py) longe de /app/logs, aqui e nos processos filhos."""
    monkeypatch.setenv("WORKER_RUNS_DIR", str(tmp_path / "runs"))
    if "run_records" in sys.modules:
        monkeypatch.setattr(sys.modules["run_records"], "RUNS_DIR", tmp_path / "runs")


def pytest_terminal_summary(terminalreporter):
    """Identifica falhas no GitHub sem copiar parâmetros, mensagens ou segredos para anotações."""
    if os.getenv("GITHUB_ACTIONS") != "true":
        return
    for report in terminalreporter.stats.get("failed", ()):
        path, line, test = report.location
        crash = getattr(report.longrepr, "reprcrash", None)
        lineno = crash.lineno if crash and crash.path == path else line + 1
        terminalreporter.write_line(f"::error file={path},line={lineno}::{test.split('[')[0]} failed")
