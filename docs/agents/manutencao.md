# Vulnerabilidades, receitas e página do projeto

Regras para quem altera esta parte do repositório. O contrato da imagem e a validação obrigatória estão no
[AGENTS.md](../../AGENTS.md).

**Vulnerabilidades (`scripts/vuln-scan.py`, `scripts/vuln-fix.py`, `security.yml`):** sem scanner de terceiros (o
inventário sai da imagem por `docker run --entrypoint /bin/bash`, a consulta vai à API do OSV). Dependência
comprometida (aviso `MAL-`, também como alias) reprova o CI e o release, depois do portão e antes do push; OSV fora do
ar nunca reprova ali (`--allow-unavailable`). O bot só edita `requirements.txt` e o `ARG SECURITY_REFRESH` do
`Dockerfile.trixie` (fica antes do primeiro `apt-get` do runtime, que faz `apt-get upgrade`), abre PR na branch
`security/auto-fix` e dispara o `ci.yml` nela: nunca faz merge, push na `main` nem publica imagem. Versão vinda do OSV
só entra no `requirements.txt` se casar com `SAFE_VERSION`. Pacote instalado fora do `requirements.txt` com versão
própria: `REBUILD_ONLY`/`MANUAL` no `vuln-fix.py`. O que conta é decisão do mantenedor, em `scripts/vuln-policy.json`:
`min_severity` (HIGH), `hold` (pandas e PyPDF2 ficam nas versões antigas por causa de scripts antigos: nunca suba
sem pedido), `raise_ceiling` (cryptography) e `accept` com prazo. Versão segura que quebra script não entra: o cenário
"compatibilidade dos scripts" do portão (`tests/image/test_python_compat.py`, `tests/image/compat/`) existe para isso.

**Mexer nas receitas (`recipes/`):** elas são copiadas e rodadas como estão. As do shutup-and-run seguem o
contrato dele (campos aceitos, `cpu` ≤ 1 e `memory` ≤ 2g do perfil `shared-pc`, certificado nos caminhos fixos
`/run/shutup-and-run/...`); `tests/unit/test_recipes.py` trava isso e o portão roda `teste-a1.json`. Segredos só
como `secret_env: null` ou arquivo; URLs de exemplo em `example.com`; portas só em `127.0.0.1`.

**Página do projeto (`site/`):** PT e EN com a mesma estrutura (mesmos `id`, cartões e blocos de código), travada
em `tests/unit/test_site.py`, assim como os links (arquivos que existem no repositório) e a ausência de JavaScript,
recursos externos e dados pessoais. Funcionalidade nova que mereça destaque entra nas duas línguas. Nada de
afirmar o que a imagem não faz: a página descreve o que o portão testa.
