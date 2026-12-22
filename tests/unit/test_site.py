"""Página do projeto (GitHub Pages): site/ + scripts/build-site.py + .github/workflows/pages.yml."""

import importlib.util
import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "site"
PAGES_WORKFLOW = ROOT / ".github" / "workflows" / "pages.yml"
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "build-push-ghcr.yml"
REPO_URL = "https://github.com/nailtongomes/rpa-worker-selenium"

spec = importlib.util.spec_from_file_location("build_site", ROOT / "scripts" / "build-site.py")
build_site = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_site)

DIGEST = "sha256:" + "ab" * 32
RELEASE = {
    "tag_name": "release-20261202-101010",
    "html_url": f"{REPO_URL}/releases/tag/release-20261202-101010",
    "published_at": "2026-12-02T10:30:00Z",
    "body": f"## Imagem\n\n- `ghcr.io/nailtongomes/rpa-worker-selenium:latest` → `{DIGEST}`\n",
}


class Page(HTMLParser):
    """Ids, links, cartões, blocos de código e o lang de uma página."""

    def __init__(self, text):
        super().__init__()
        self.ids, self.links, self.cards, self.pres, self.lang, self.hreflang = [], [], 0, 0, "", []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.append(attrs["id"])
        if tag == "html":
            self.lang = attrs.get("lang", "")
        if tag in ("a", "link") and attrs.get("href"):
            self.links.append(attrs["href"])
        if tag == "link" and attrs.get("rel") == "alternate":
            self.hreflang.append(attrs.get("hreflang"))
        if "card" in (attrs.get("class") or "").split():
            self.cards += 1
        if tag == "pre":
            self.pres += 1


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = tmp_path_factory.mktemp("site") / "_site"
    values = build_site.build(out, RELEASE, built_at="2026-12-02")
    return out, values


def test_versions_come_from_the_dockerfile(built):
    _, values = built
    dockerfile = (ROOT / "Dockerfile.trixie").read_text()
    for name in build_site.ARGS:
        assert f"ARG {name}={values[name]}\n" in dockerfile


@pytest.mark.parametrize("page", build_site.PAGES)
def test_page_is_filled_with_the_release(built, page):
    out, values = built
    text = (out / page).read_text()
    assert "{{" not in text and "}}" not in text
    for expected in (RELEASE["tag_name"], RELEASE["html_url"], "2026-12-02", DIGEST, values["CHROME_VERSION"],
                     values["FIREFOX_VERSION"], values["SELENIUMBASE_VERSION"]):
        assert expected in text, expected
    assert (out / ".nojekyll").exists() and (out / "assets" / "style.css").exists()


def test_without_a_release_the_page_still_builds(tmp_path):
    values = build_site.build(tmp_path / "_site", None, built_at="2026-12-02")
    text = (tmp_path / "_site" / "index.html").read_text()
    assert values["RELEASE_URL"] == f"{REPO_URL}/releases" and "{{" not in text


def test_release_values_are_escaped_and_the_link_stays_on_the_repo(tmp_path):
    bad = {**RELEASE, "tag_name": "<script>x</script>", "html_url": "https://example.com/phish"}
    values = build_site.build(tmp_path / "_site", bad, built_at="2026-12-02")
    text = (tmp_path / "_site" / "index.html").read_text()
    assert "<script>x</script>" not in text and "&lt;script&gt;" in text
    assert values["RELEASE_URL"] == f"{REPO_URL}/releases" and "example.com/phish" not in text


def test_portuguese_and_english_have_the_same_structure():
    pt = Page((SITE / "index.html").read_text())
    en = Page((SITE / "en" / "index.html").read_text())
    assert pt.lang == "pt-BR" and en.lang == "en"
    assert pt.ids == en.ids and {"problem", "features", "govbr", "security", "start", "version", "docs"} <= set(pt.ids)
    assert pt.cards == en.cards and pt.pres == en.pres
    assert set(pt.hreflang) == set(en.hreflang) == {"pt-BR", "en"}
    assert "en/" in pt.links and "../" in en.links, "troca de idioma nas duas páginas"
    assert sorted(re.findall(r"\{\{[A-Z_]+\}\}", (SITE / "index.html").read_text())) == sorted(
        re.findall(r"\{\{[A-Z_]+\}\}", (SITE / "en" / "index.html").read_text()))


@pytest.mark.parametrize("page", build_site.PAGES)
def test_links_point_to_files_that_exist(page):
    parsed = Page((SITE / page).read_text())
    base = (SITE / page).parent
    for link in parsed.links:
        if link.startswith(f"{REPO_URL}/blob/main/") or link.startswith(f"{REPO_URL}/tree/main/"):
            path = re.sub(rf"^{re.escape(REPO_URL)}/(blob|tree)/main/", "", link).split("#")[0]
            assert (ROOT / path).exists(), f"{page}: {link}"
        elif link.startswith("http"):
            assert link.startswith(REPO_URL), f"{page}: link externo inesperado {link}"
        elif not link.startswith(("#", "{{")):  # {{RELEASE_URL}}: preenchido no build
            target = (base / link.split("#")[0]).resolve()
            # llms.txt é gerado no build (test_llms_txt_is_the_script_guide)
            assert target.exists() or target == SITE / "llms.txt", f"{page}: {link}"


@pytest.mark.parametrize("page", build_site.PAGES)
def test_page_is_self_contained_and_has_no_private_data(page):
    text = (SITE / page).read_text()
    assert "<script" not in text, "sem JavaScript"
    assert not re.search(r"""(?:src|href)=["']https?://(?!github\.com/nailtongomes/)""", text)
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text), "sem e-mails"
    for url in re.findall(r"https?://[^\s\"'<]+", text):
        assert url.startswith((REPO_URL, "https://example.com/")), url
    assert "127.0.0.1:6080" in text, "noVNC só no localhost no exemplo"


def test_css_has_dark_mode_and_no_external_resources():
    css = (SITE / "assets" / "style.css").read_text()
    assert "prefers-color-scheme: dark" in css and ':root[data-theme="dark"]' in css
    assert "url(" not in css and "@import" not in css


def test_pages_workflow():
    flow = yaml.safe_load(PAGES_WORKFLOW.read_text())
    on = flow.get("on", flow.get(True))
    assert on["push"]["branches"] == ["main"] and "site/**" in on["push"]["paths"]
    release_name = yaml.safe_load(RELEASE_WORKFLOW.read_text())["name"]
    assert on["workflow_run"]["workflows"] == [release_name], "atualiza a versão depois de cada release"
    assert flow["permissions"] == {"contents": "read", "pages": "write", "id-token": "write"}
    build = flow["jobs"]["build"]
    assert "conclusion == 'success'" in build["if"]
    run = next(s["run"] for s in build["steps"] if "run" in s)
    assert run.startswith("python3 scripts/build-site.py --out _site")
    assert flow["jobs"]["deploy"]["needs"] == "build"
    assert flow["jobs"]["deploy"]["environment"]["name"] == "github-pages"


def test_build_site_is_executable():
    assert (ROOT / "scripts" / "build-site.py").stat().st_mode & 0o111


def test_llms_txt_is_the_script_guide(built):
    out, _ = built
    guide = (ROOT / "image" / "app" / "GUIA_SCRIPTS.md").read_text(encoding="utf-8")
    assert (out / "llms.txt").read_text(encoding="utf-8") == guide
    assert "image/app/GUIA_SCRIPTS.md" in PAGES_WORKFLOW.read_text(encoding="utf-8")
