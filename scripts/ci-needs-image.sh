#!/bin/bash
# Este PR precisa construir e testar a imagem? Lê os arquivos mudados (um por linha) no stdin e
# responde "true" ou "false". Usado pelo ci.yml: o build com o portão leva ~20 min em cada arquitetura.
#
# Só responde "false" quando TODOS os arquivos estão na lista do que não entra na imagem nem no portão.
# Arquivo que não está na lista (ou lista vazia) = "true": na dúvida, testa.
#
# Uso: git diff --name-only origin/main...HEAD | scripts/ci-needs-image.sh
set -euo pipefail

seen=0
while IFS= read -r file; do
    [ -n "$file" ] || continue
    seen=1
    case "$file" in
        docs/DOWNLOADS.md) echo true; exit 0 ;;  # o portão executa o trecho de código deste guia
        docs/*|site/*|legacy/*|tests/unit/*|tests/load/*) ;;
        README.md|AGENTS.md|LICENSE|.gitignore|.editorconfig|.env.example|requirements-dev.txt) ;;
        scripts/build-site.py|scripts/load-test.py|scripts/sizing-cost.py|scripts/release-notes.sh) ;;
        scripts/update-icp-brasil.py|scripts/image-snapshot.sh|scripts/ci-needs-image.sh) ;;
        scripts/vuln-fix.py|scripts/nightly-plan.sh) ;;
        .github/dependabot.yml|.github/workflows/pages.yml|.github/workflows/load-test.yml) ;;
        .github/workflows/nightly.yml|.github/workflows/security.yml) ;;
        *) echo true; exit 0 ;;
    esac
done
if [ "$seen" = 1 ]; then echo false; else echo true; fi
