#!/bin/bash
# O que o nightly faz hoje. Escreve no formato do $GITHUB_OUTPUT:
#   full=true|false    imagem do zero nas duas arquiteturas + variante com FFmpeg (~45 min de runner).
#                      Segunda e quinta, ou execução manual: Debian e PyPI mudam devagar, a rotina de
#                      vulnerabilidades olha a imagem publicada todo dia e o release repete o portão.
#   newest=X.Y.Z       SeleniumBase mais novo do PyPI (vazio se o PyPI não respondeu)
#   canary=true|false  testar a versão nova: só quando ela não é a que a imagem já usa.
#                      PyPI fora do ar = true (o build decide).
#
# Variáveis: EVENT (github.event_name), WEEKDAY (1-7, padrão hoje), PYPI_JSON (arquivo, para os testes)
set -euo pipefail

cd "$(dirname "$0")/.."
weekday="${WEEKDAY:-$(date -u +%u)}"
full=false
case "${EVENT:-schedule}:${weekday}" in
    schedule:1|schedule:4) full=true ;;
    schedule:*) ;;
    *) full=true ;;
esac

pinned="$(sed -n 's/^ARG SELENIUMBASE_VERSION=//p' Dockerfile.trixie)"
newest="$( { if [ -n "${PYPI_JSON:-}" ]; then cat "$PYPI_JSON"; else
    curl -fsS --retry 3 --max-time 30 https://pypi.org/pypi/seleniumbase/json; fi; } \
    | python3 -c 'import json, sys; print(json.load(sys.stdin)["info"]["version"])' 2>/dev/null)" || newest=""
canary=true
[ "$newest" != "$pinned" ] || canary=false

echo "full=${full}"
echo "newest=${newest}"
echo "canary=${canary}"
