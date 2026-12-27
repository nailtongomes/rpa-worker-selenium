#!/usr/bin/env python3
"""
Script Downloader for RPA Worker Selenium
Downloads Python scripts from URLs specified via environment variables.

Environment Variables:
- SCRIPT_URL: URL of the main script to download and execute (required)
- HELPER_URLS: Comma-separated list of helper script URLs to download (optional)
- SCRIPTS_DIR: Directory to save helper scripts (default: /app/src)
- SCRIPT_SHA256: expected SHA-256 (hex) of the SCRIPT_URL file (optional). When set, a file
  with another hash is deleted and never runs (exit 3: the entrypoint does not retry).
"""

import os
import sys
import pathlib
import requests
import script_protection as protection
import hashlib
import re
from urllib.parse import urlparse, urlsplit, urlunsplit, parse_qs, unquote

MASK = "***"
EXIT_HASH_MISMATCH = 3  # SCRIPT_SHA256 não bate: baixar de novo não resolve
EXIT_PERMANENT = 5  # o endereço respondeu, mas sem o script: insistir por muito tempo não adianta
EXIT_EMPTY = 6  # baixado, mas vazio: o entrypoint avisa e roda o teste de fumaça
PERMANENT_STATUS = (401, 403, 404, 410)
_PERMANENT = set()  # URLs cuja última falha é dessas (só na memória)
_EMPTY = set()  # URLs que vieram vazias

_CONTENT_DISP_RE = re.compile(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', re.IGNORECASE)

def _sanitize(name: str) -> str:
    # troca caracteres inválidos por "_"
    name = re.sub(r'[\\/*?:"<>|]', "_", name)
    # remove espaços nas pontas
    return name.strip()

def _ensure_py(name: str) -> str:
    p = pathlib.Path(name)
    return f"{p.stem}.py" if p.suffix.lower() != ".py" else p.name

def _from_content_disposition(headers: dict | None) -> str | None:
    if not headers:
        return None
    cd = None
    # normaliza chaves
    for k, v in headers.items():
        if k.lower() == "content-disposition":
            cd = v
            break
    if not cd:
        return None
    m = _CONTENT_DISP_RE.search(cd)
    if not m:
        return None
    return _sanitize(unquote(m.group(1)))

_FILE_NAME = re.compile(r"[^/]{1,120}\.[A-Za-z0-9]{1,8}")


def _visible_name(path: str) -> str:
    """Último segmento do caminho, se for um nome de arquivo (``job.py``, ``perfil.zip``).

    Segmentos sem extensão (``/webhook/<uuid>``, ``/raw``) costumam ser o próprio segredo: somem.
    """
    last = path.rstrip("/").rsplit("/", 1)[-1] if path.strip("/") else ""
    return last if _FILE_NAME.fullmatch(unquote(last)) else ""


def mask_url(url: str, keep_path: bool = False) -> str:
    """URL segura para log: esquema, host e o nome do arquivo baixado.

    ``https://user:tok@host/o/repo/main/job.py?token=abc`` → ``https://***@host/…/job.py?***``.
    O caminho costuma levar segredo (Gist secreto, repositório privado, webhook, link
    pré-assinado), então só o nome do arquivo fica visível; query e fragmento viram ``***``.

    ``keep_path=True`` (preflight, relay): mantém o caminho e mascara só usuário/senha e o
    valor de cada parâmetro da query, como antes.
    """
    if not url:
        return url
    try:
        parts = urlsplit(url)
    except ValueError:
        return MASK
    netloc = parts.netloc
    if "@" in netloc:
        netloc = f"{MASK}@{netloc.rsplit('@', 1)[1]}"
    fragment = MASK if parts.fragment else ""
    if keep_path:
        query = "&".join(
            f"{pair.split('=', 1)[0]}={MASK}" if "=" in pair else MASK
            for pair in parts.query.split("&") if pair
        )
        return urlunsplit((parts.scheme, netloc, parts.path, query, fragment))
    name = _visible_name(parts.path)
    segments = [s for s in parts.path.split("/") if s]
    if not segments:
        path = parts.path
    elif name and len(segments) == 1:
        path = f"/{name}"
    elif name:
        path = f"/…/{name}"
    else:
        path = "/…"
    query = MASK if parts.query else ""
    return urlunsplit((parts.scheme, netloc, path, query, fragment))


def mask_text(text: str, *urls: str, keep_path: bool = False) -> str:
    """Troca cada URL de ``urls`` (e qualquer outra http(s) no texto) pela versão mascarada.

    Mensagens de erro do ``requests`` repetem a URL inteira ("... for url: ..."), e o urllib3
    repete só o caminho + query ("Max retries exceeded with url: /x.py?k=...").
    """
    text = str(text)
    for url in urls:
        if not url:
            continue
        masked = mask_url(url, keep_path)
        text = text.replace(url, masked)
        try:
            parts = urlsplit(url)
            shown = urlsplit(masked)
        except ValueError:
            continue
        if not keep_path and parts.path not in ("", "/"):
            if parts.query:
                text = text.replace(f"{parts.path}?{parts.query}", f"{shown.path}?{shown.query}")
            text = text.replace(parts.path, shown.path)
        if parts.query:
            text = text.replace(parts.query, shown.query)
        if "@" in parts.netloc:
            text = text.replace(parts.netloc.rsplit("@", 1)[0], MASK)
    return re.sub(r"https?://[^\s'\"<>]+", lambda m: mask_url(m.group(0), keep_path), text)


def looks_like_web_page(content: bytes) -> bool:
    """Página HTML no lugar do script (tela de login, aviso do site): nunca é Python válido."""
    start = content[:512].removeprefix(b"\xef\xbb\xbf").lstrip().lower()
    return start.startswith((b"<!doctype", b"<html", b"<head", b"<?xml"))


def is_empty(url) -> bool:
    """O último download deste endereço veio vazio (só espaços ou nada)?"""
    return str(url) in _EMPTY


def is_permanent(url) -> bool:
    """A última falha deste endereço não melhora sozinha (recusado, inexistente ou uma página)?"""
    return str(url) in _PERMANENT


def download_file(url, destination_path):
    """
    Download a file from a URL to a destination path.
    
    Args:
        url: URL to download from
        destination_path: Path to save the file
        
    Returns:
        bool: True if successful, False otherwise
    """
    _PERMANENT.discard(str(url))
    _EMPTY.discard(str(url))
    try:
        print(f"[downloader] Downloading from: {mask_url(url)}")
        response = requests.get(url, timeout=30)
        if response.status_code in PERMANENT_STATUS:
            _PERMANENT.add(str(url))
        response.raise_for_status()
        if looks_like_web_page(response.content):
            _PERMANENT.add(str(url))
            print(f"[downloader] ERROR: {mask_url(url)} returned a web page (HTML), not a script: "
                  "the link may need a login or a token, or point to the page instead of the raw file")
            return False
        if not response.content.strip():
            _EMPTY.add(str(url))
        
        with open(destination_path, 'wb') as f:
            f.write(response.content)
        
        print(f"[downloader] Saved to: {destination_path}")
        return True
        
    except requests.RequestException as e:
        print(f"[downloader] ERROR downloading {mask_url(url)}: {mask_text(e, url)}")
        return False
    except IOError as e:
        print(f"[downloader] ERROR saving to {destination_path}: {e}")
        return False


def get_filename_from_url(url: str) -> str:
    """
    Retrocompatível:
    - se encontrar um segmento terminando em .py na URL, usa-o
    - senão, gera script_<md5prefix>.py (igual à ideia antiga)
    """
    parsed = urlparse(url)
    path = unquote(parsed.path or "")
    segments = [s for s in path.split("/") if s]

    # procura por .py em qualquer segmento (da direita p/ esquerda)
    for seg in reversed(segments):
        if seg.lower().endswith(".py"):
            return _sanitize(pathlib.Path(seg).name)

    # fallback estável
    url_hash = hashlib.md5(url.encode()).hexdigest()[:16]
    return f"script_{url_hash}.py"


def choose_download_name(url: str, is_primary: bool = False, headers: dict | None = None) -> str:
    """
    Determina o nome de arquivo para salvar em disco.
    - is_primary=True => força main.py
    - is_primary=False => tenta Content-Disposition; senão, usa nome vindo da URL; se não houver, fallback script_<hash>.py
    """
    if is_primary:
        # principal sempre vira main.py
        return "main.py"

    # para auxiliares, dá preferência ao Content-Disposition (se tiver)
    name = _from_content_disposition(headers)
    if not name:
        # usa a função retrocompatível (mantém comportamento antigo)
        name = get_filename_from_url(url)

    # garante extensão .py (caso o servidor retorne sem .py)
    name = _ensure_py(name)
    return _sanitize(name)

def sha256_file(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_sha256(path, expected: str) -> bool:
    """O arquivo baixado é o esperado? Se não for, apaga (nunca roda um script trocado)."""
    expected = expected.strip().lower().removeprefix("sha256:")
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        print("[downloader] ERROR: SCRIPT_SHA256 must be 64 hex characters (sha256sum output)")
        pathlib.Path(path).unlink(missing_ok=True)
        return False
    actual = sha256_file(path)
    if actual != expected:
        print(f"[downloader] ERROR: SHA-256 mismatch for the main script: expected {expected[:12]}…, "
              f"got {actual[:12]}… (file deleted; the script was changed or the download is wrong)")
        pathlib.Path(path).unlink(missing_ok=True)
        return False
    print(f"[downloader] SHA-256 OK ({actual[:12]}…)")
    return True


def download_main_script(script_url, temp_dir="/tmp"):
    """
    Download the main script to be executed.
    
    Args:
        script_url: URL of the main script
        temp_dir: Directory to save the main script (default: /tmp)
        
    Returns:
        str: Path to the downloaded script, or None if failed
    """
    if not script_url:
        print("[downloader] ERROR: SCRIPT_URL not provided")
        return None
    
    temp_path = pathlib.Path(temp_dir)
    temp_path.mkdir(parents=True, exist_ok=True)
    
    filename = get_filename_from_url(script_url)
    destination = temp_path / filename
    
    run_dir = None
    if os.getenv("SCRIPT_CLEANUP") == "1":
        run_dir = os.getenv("_WORKER_RUN_DIR")
        if not run_dir:
            raise protection.ProtectionError("Missing private run directory")
    if protection.mode() != "off" or run_dir:
        expected = os.getenv("SCRIPT_SHA256", "").strip()
        return protection.prepare(script_url, destination, download_file,
                                  lambda path: not expected or verify_sha256(path, expected), run_dir=run_dir)
    if download_file(script_url, destination):
        # Make the script executable
        os.chmod(destination, 0o755)
        return str(destination)
    
    return None


def download_helper_scripts(helper_urls, scripts_dir="/app/src"):
    """
    Download helper scripts to the scripts directory.
    
    Args:
        helper_urls: Comma-separated list of URLs or list of URLs
        scripts_dir: Directory to save helper scripts
        
    Returns:
        list: List of paths to successfully downloaded helper scripts
    """
    if not helper_urls:
        print("[downloader] No helper scripts to download")
        return []
    
    # Handle both string and list inputs
    if isinstance(helper_urls, str):
        urls = [url.strip() for url in helper_urls.split(',') if url.strip()]
    else:
        urls = helper_urls
    
    if not urls:
        print("[downloader] No helper scripts to download")
        return []
    
    scripts_path = pathlib.Path(scripts_dir)
    scripts_path.mkdir(parents=True, exist_ok=True)
    
    downloaded = []
    print(f"[downloader] Downloading {len(urls)} helper script(s)...")
    
    for url in urls:
        filename = get_filename_from_url(url)
        destination = scripts_path / filename
        
        if protection.mode() != "off":
            path = protection.prepare(url, destination, download_file, helper=True)
            if not path:
                raise protection.ProtectionError("Helper download failed")
            downloaded.append(path)
        elif download_file(url, destination):
            os.chmod(destination, 0o644)
            downloaded.append(str(destination))
        else:
            print(f"[downloader] WARNING: Failed to download helper: {mask_url(url)}")
    
    print(f"[downloader] Successfully downloaded {len(downloaded)}/{len(urls)} helper script(s)")
    return downloaded


def main(argv=None):
    """
    Main function to handle script downloading.
    Downloads main script and optional helper scripts based on environment variables.
    """
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--mask"]:
        # entrypoint.sh: URL lida do stdin (não aparece no argv/ps), sai mascarada
        print(mask_url(sys.stdin.read().strip()))
        return 0

    # Get environment variables
    script_url = os.getenv("SCRIPT_URL")
    helper_urls = os.getenv("HELPER_URLS")
    scripts_dir = os.getenv("SCRIPTS_DIR", "/app/src")
    
    print("[downloader] Script Downloader starting...")
    print(f"[downloader] SCRIPT_URL: {mask_url(script_url) if script_url else 'Not set'}")
    helpers = ", ".join(mask_url(u.strip()) for u in (helper_urls or "").split(",") if u.strip())
    print(f"[downloader] HELPER_URLS: {helpers or 'Not set'}")
    print(f"[downloader] SCRIPTS_DIR: {scripts_dir}")
    
    try:
        return _run(script_url, helper_urls, scripts_dir)
    except protection.HashMismatch:
        return EXIT_HASH_MISMATCH
    except protection.ProtectionError as exc:
        print(f"[downloader] ERROR: {exc}")
        return 4


def _run(script_url, helper_urls, scripts_dir):
    selected = protection.mode()
    # Download helper scripts first (if any)
    if helper_urls:
        download_helper_scripts(helper_urls, scripts_dir)
    
    # Download main script
    if script_url:
        main_script_path = download_main_script(script_url)
        
        expected = os.getenv("SCRIPT_SHA256", "").strip()
        if (selected == "off" and os.getenv("SCRIPT_CLEANUP") != "1" and main_script_path
                and expected and not verify_sha256(main_script_path, expected)):
            return EXIT_HASH_MISMATCH
        if main_script_path and is_empty(script_url):
            print("[downloader] WARNING: the main script is empty")
            return EXIT_EMPTY
        if main_script_path:
            print(f"[downloader] Main script ready: {main_script_path}")
            print(f"[downloader] To execute: python {main_script_path}")
            return 0
        else:
            print("[downloader] ERROR: Failed to download main script")
            return EXIT_PERMANENT if is_permanent(script_url) else 1
    else:
        print("[downloader] No SCRIPT_URL provided - nothing to download")
        return 0


if __name__ == "__main__":
    sys.exit(main())
