#!/usr/bin/env python3
"""Monta a página do projeto (GitHub Pages) a partir de ``site/``.

Copia ``site/`` para ``--out`` e preenche o bloco "versão atual" das páginas:

- versões do Chrome, Firefox, GeckoDriver e SeleniumBase: os ``ARG`` do ``Dockerfile.trixie`` (o que a
  ``:latest`` publicada a partir da ``main`` usa);
- ``llms.txt``: cópia de ``image/app/GUIA_SCRIPTS.md`` (guia curto para quem escreve scripts);
- release, data e digest da ``:latest``: o último GitHub Release (API do GitHub; ``GITHUB_TOKEN`` opcional)
  ou ``--release-json`` (arquivo com a resposta da API, para testes e uso offline).

Sem release (API fora do ar, repositório sem release), a página sai com um link para a lista de
releases em vez de falhar: a página nunca deixa de ser publicada por causa do bloco de versão.

    python scripts/build-site.py --out _site
    python scripts/build-site.py --out /tmp/site --release-json release.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import shutil
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "nailtongomes/rpa-worker-selenium"
RELEASES = f"https://github.com/{REPO}/releases"
PAGES = ("index.html", "en/index.html")
ARGS = ("CHROME_VERSION", "FIREFOX_VERSION", "GECKODRIVER_VERSION", "SELENIUMBASE_VERSION")
PLACEHOLDER = re.compile(r"\{\{([A-Z_]+)\}\}")


def dockerfile_versions(dockerfile: Path) -> dict:
    text = dockerfile.read_text(encoding="utf-8")
    found = {}
    for name in ARGS:
        match = re.search(rf"^ARG {name}=(\S+)", text, re.MULTILINE)
        if not match:
            raise SystemExit(f"{dockerfile}: ARG {name} não encontrado")
        found[name] = match.group(1)
    return found


def fetch_release() -> dict | None:
    request = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest",
                                     headers={"Accept": "application/vnd.github+json",
                                              "User-Agent": "rpa-worker-selenium-site"})
    token = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.load(response)
    except Exception as exc:  # noqa: BLE001 - a página sai mesmo sem o release
        print(f"⚠️  último release indisponível ({type(exc).__name__}): a página aponta para {RELEASES}")
        return None


def release_values(release: dict | None) -> dict:
    if not release or not release.get("tag_name"):
        return {"RELEASE_URL": RELEASES, "RELEASE_TAG": "releases", "RELEASE_DATE": "—", "LATEST_DIGEST": "—"}
    digest = re.search(r":latest` → `(sha256:[0-9a-f]{64})`", release.get("body") or "")
    published = (release.get("published_at") or "")[:10] or "—"
    url = release.get("html_url") or RELEASES
    if not url.startswith(f"https://github.com/{REPO}/"):
        url = RELEASES
    return {"RELEASE_URL": url, "RELEASE_TAG": release["tag_name"], "RELEASE_DATE": published,
            "LATEST_DIGEST": digest.group(1) if digest else "—"}


def render(text: str, values: dict) -> str:
    def replace(match: re.Match) -> str:
        name = match.group(1)
        if name not in values:
            raise SystemExit(f"marcador sem valor: {{{{{name}}}}}")
        return html.escape(values[name], quote=True)

    return PLACEHOLDER.sub(replace, text)


def build(out: Path, release: dict | None, site: Path = ROOT / "site", dockerfile: Path = ROOT / "Dockerfile.trixie",
          built_at: str | None = None) -> dict:
    values = {**dockerfile_versions(dockerfile), **release_values(release),
              "BUILT_AT": built_at or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")}
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(site, out)
    for page in PAGES:
        target = out / page
        target.write_text(render(target.read_text(encoding="utf-8"), values), encoding="utf-8")
    # O guia curto de scripts, para agentes de IA (https://llmstxt.org)
    shutil.copyfile(ROOT / "image" / "app" / "GUIA_SCRIPTS.md", out / "llms.txt")
    (out / ".nojekyll").write_text("", encoding="utf-8")  # publica como está, sem Jekyll
    return values


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--release-json", type=Path, help="resposta da API do último release (sem rede)")
    args = parser.parse_args(argv)
    release = json.loads(args.release_json.read_text(encoding="utf-8")) if args.release_json else fetch_release()
    values = build(args.out, release)
    print(f"✅ página em {args.out}: release {values['RELEASE_TAG']}, Chrome {values['CHROME_VERSION']}, "
          f"Firefox {values['FIREFOX_VERSION']}, SeleniumBase {values['SELENIUMBASE_VERSION']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
