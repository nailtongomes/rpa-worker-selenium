"""image/patch_oscrypto.py: regex de versão do OpenSSL do oscrypto 1.3.0 (openssl 3.5.10 do Debian)."""

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("patch_oscrypto", ROOT / "image" / "patch_oscrypto.py")
patch_oscrypto = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch_oscrypto)

# Trecho do oscrypto 1.3.0 (oscrypto/_openssl/_libcrypto_ctypes.py), como está no PyPI
ORIGINAL = r"""version_string = version_string_bytes.decode('utf-8')
version_match = re.search('\\b(\\d\\.\\d\\.\\d[a-z]*)\\b', version_string)
if not version_match:
    version_match = re.search('(?<=LibreSSL )(\\d\\.\\d(\\.\\d)?)\\b', version_string)
if not version_match:
    raise LibraryNotFoundError('Error detecting the version of libcrypto')
"""


def _regexes(text):
    namespace = {}
    for line in text.splitlines():
        if "re.search(" in line:
            pattern = eval(line.split("re.search(", 1)[1].rsplit(", version_string", 1)[0])  # noqa: S307
            namespace.setdefault("patterns", []).append(pattern)
    return namespace["patterns"]


def test_original_regex_rejects_openssl_3_5_10():
    openssl, _ = _regexes(ORIGINAL)
    assert re.search(openssl, "OpenSSL 3.5.9 30 Sep 2025").group(1) == "3.5.9"
    assert re.search(openssl, "OpenSSL 3.5.10 1 Dec 2026") is None


def test_patch_fixes_both_backends_and_is_idempotent(tmp_path, capsys):
    folder = tmp_path / "oscrypto" / "_openssl"
    folder.mkdir(parents=True)
    for name in ("_libcrypto_ctypes.py", "_libcrypto_cffi.py"):
        (folder / name).write_text("import re\n" + ORIGINAL)
    pattern = str(folder / "_libcrypto_c*.py")
    assert patch_oscrypto.main(pattern) == 0
    assert capsys.readouterr().out.count(": corrigido") == 2
    patched = (folder / "_libcrypto_ctypes.py").read_text()
    openssl, libressl = _regexes(patched)
    assert re.search(openssl, "OpenSSL 3.5.10 1 Dec 2026").group(1) == "3.5.10"
    assert re.search(openssl, "OpenSSL 3.0.2 15 Mar 2022").group(1) == "3.0.2"
    assert re.search(libressl, "LibreSSL 3.10.2").group(1) == "3.10.2"
    assert list((folder / "__pycache__").glob("_libcrypto_ctypes*.pyc")), "o .pyc acompanha o .py"
    assert patch_oscrypto.main(pattern) == 0
    assert capsys.readouterr().out.count("já corrigido") == 2


def test_patch_refuses_an_unknown_file_and_skips_a_missing_oscrypto(tmp_path):
    other = tmp_path / "_libcrypto_ctypes.py"
    other.write_text("version_match = re.search('outra', version_string)\n")
    with pytest.raises(SystemExit):
        patch_oscrypto.main(str(other))
    assert patch_oscrypto.main(str(tmp_path / "nada" / "*.py")) == 0
