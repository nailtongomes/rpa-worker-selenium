#!/usr/bin/env python3
"""Corrige a detecção da versão do OpenSSL no oscrypto 1.3.0 (o último release do PyPI).

O oscrypto lê a versão da libcrypto com a regex ``\\b(\\d\\.\\d\\.\\d[a-z]*)\\b``: um dígito por parte. Com o
OpenSSL 3.5.10 (correção de segurança do Debian trixie, dezembro de 2026) ela não casa e qualquer
``from oscrypto import asymmetric`` levanta ``LibraryNotFoundError: Error detecting the version of libcrypto``.
O repositório do oscrypto já corrigiu (``\\d+`` em cada parte, também na regex do LibreSSL), mas não publicou
release com isso.

Usado só no build (montado com ``--mount=type=bind`` na camada do ``pip install``; nunca entra na imagem).
Troca só essas duas regex, nos dois backends (ctypes e cffi), e recompila os ``.pyc``. Já corrigido (release
novo) ou oscrypto ausente: não faz nada. Arquivo com outra regex: falha o build, para alguém olhar.
"""

from __future__ import annotations

import glob
import py_compile
import sys

OLD_NEW = (
    (r"""re.search('\\b(\\d\\.\\d\\.\\d[a-z]*)\\b', version_string)""",
     r"""re.search('\\b(\\d+\\.\\d+\\.\\d+[a-z]*)\\b', version_string)"""),
    (r"""re.search('(?<=LibreSSL )(\\d\\.\\d(\\.\\d)?)\\b', version_string)""",
     r"""re.search('(?<=LibreSSL )(\\d+\\.\\d+(\\.\\d+)?)\\b', version_string)"""),
)
PATTERN = "/opt/venv/lib/python*/site-packages/oscrypto/_openssl/_libcrypto_c*.py"


def patch(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    if all(new in text for _, new in OLD_NEW):
        return "já corrigido"
    if not all(old in text for old, _ in OLD_NEW):
        raise SystemExit(f"❌ {path}: regex de versão diferente da esperada; confira o oscrypto instalado")
    for old, new in OLD_NEW:
        text = text.replace(old, new)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    py_compile.compile(path, doraise=True)
    return "corrigido"


def main(pattern: str = PATTERN) -> int:
    files = sorted(glob.glob(pattern))
    if not files:
        print("oscrypto não instalado: nada a corrigir")
        return 0
    for path in files:
        print(f"oscrypto {path.rsplit('/', 1)[-1]}: {patch(path)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
