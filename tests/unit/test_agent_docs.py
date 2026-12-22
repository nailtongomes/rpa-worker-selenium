"""Documentação lida por agentes: AGENTS.md curto, regras por assunto e guia de scripts batendo com o código."""

import importlib
import re

import pytest

import worker_events

AGENTS_MAX = 11_000  # caracteres: é carregado em toda sessão; o que é de um assunto só vai para docs/agents/
GUIDE_MAX = 7_500


def _links(text):
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    return [u.split("#")[0] for u in re.findall(r"\]\(([^)\s]+)\)", text) if not re.match(r"https?:|mailto:|#", u)]


def test_agents_is_short_and_points_to_every_topic(repo_root):
    text = (repo_root / "AGENTS.md").read_text(encoding="utf-8")
    assert len(text) <= AGENTS_MAX, "mova a regra para docs/agents/ e deixe só o ponteiro"
    for topic in (repo_root / "docs" / "agents").glob("*.md"):
        assert f"docs/agents/{topic.name}" in text, f"{topic.name} não está na tabela do AGENTS.md"


def test_links_exist(repo_root):
    files = [repo_root / "AGENTS.md", *(repo_root / "docs" / "agents").glob("*.md")]
    broken = [f"{f.name}: {u}" for f in files for u in _links(f.read_text(encoding="utf-8"))
              if not (f.parent / u).exists()]
    assert not broken


@pytest.fixture(scope="module")
def guide(app_dir):
    return (app_dir / "GUIA_SCRIPTS.md").read_text(encoding="utf-8")


def test_guide_is_one_page_without_relative_links(guide):
    """Vai para /app e para o llms.txt: um link relativo quebraria nos dois."""
    assert len(guide) <= GUIDE_MAX and _links(guide) == []


def test_guide_code_compiles(guide):
    blocks = re.findall(r"```python\n(.*?)```", guide, re.S)
    assert blocks
    for block in blocks:
        compile(block, "guia", "exec")


def test_guide_apis_exist(guide):
    names = re.findall(r"from (\w+) import ([\w, ]+)`", guide)
    assert {m for m, _ in names} == {"page_summary", "worker_time", "handoff"}
    for module, functions in names:
        for function in functions.split(","):
            assert callable(getattr(importlib.import_module(module), function.strip()))
    a1cert = importlib.import_module("a1cert")
    for function in set(re.findall(r"a1cert\.(\w+)\(", guide)):
        assert callable(getattr(a1cert, function)), function


def test_guide_packages_and_causes(guide, repo_root):
    requirements = (repo_root / "requirements.txt").read_text().lower()
    listed = re.search(r"Já vêm: (.*?)\.\n", guide, re.S).group(1)
    for package in re.split(r",\s*", listed):
        assert package in ("seleniumbase", "selenium") or re.search(rf"^{re.escape(package.lower())}", requirements, re.M), package
    causes = {worker_events.causa(code) for code in (0, 1, 124, 137, 78, 69)}
    assert all(f"`{cause}`" in guide for cause in causes)
