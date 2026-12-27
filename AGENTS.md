# AGENTS.md — guia para agentes de IA

Este repositório produz **uma única imagem de produção**:
`ghcr.io/nailtongomes/rpa-worker-selenium:latest`, construída a partir de
[`Dockerfile.trixie`](Dockerfile.trixie). O mesmo Dockerfile gera também a variante ARM64
(`:latest-arm64`, mesmo contrato) para servidores Ampere/Graviton. Ela roda automações (Selenium/SeleniumBase,
Chrome e Firefox, PJeOffice, certificados A1) contra sistemas judiciais brasileiros
e **está em produção**. Toda mudança deve preservar o comportamento atual,
a menos que o objetivo da tarefa seja justamente mudá-lo.

**Vai escrever ou consertar um script que roda na imagem, e não mexer nela?** Leia só o
[guia de scripts](image/app/GUIA_SCRIPTS.md) e teste com `scripts/try-script.py meu.py`.

## Regra de ouro: o contrato da imagem

Usuários da imagem dependem do que está abaixo. Não mude nada disso sem pedido explícito:

- `ENTRYPOINT ["/app/entrypoint.sh"]`, `WORKDIR /app`, execução como root.
- Caminhos: `/app/entrypoint.sh`, `/app/script_downloader.py`, `/app/smoke_test.py`,
  `/app/task_server.py`, `/app/test_browser_drivers.py`, `/app/src/`, `/opt/chrome`,
  `/opt/firefox`, `/opt/pjeoffice`, `/opt/venv`, `/opt/novnc`,
  `/root/.mozilla/firefox/selenium.default-release`, `/etc/opt/chrome*/policies/managed`,
  `/app/a1cert.py` (API usada pelos scripts), `/app/a1_check.py`, `/app/egress_proxy.py`, `/app/egress_check.py`,
  `/app/preflight.py`, `/app/pjeoffice_check.py`, `/app/resource_usage.py`, `/app/image_info.py`, `/app/worker_events.py`, `/app/handoff.py`,
  `/app/worker_time.py` (API usada pelos scripts), `/app/worker_env.py`,
  `/app/page_summary.py` (API usada pelos scripts), `/app/hooks/`, `/app/run_records.py`, `/app/GUIA_SCRIPTS.md`,
  `/app/browser_stability.py` (+ `/app/image_info.json`, gravado no build), `/opt/icp-brasil/` (`raizes.pem`, `acs.pem`),
  `/etc/opt/chrome*/policies/managed/popups.json` e os drivers do SeleniumBase (`seleniumbase/drivers/chromedriver`,
  `uc_driver`, `cft_drivers/{chromedriver,uc_driver,chrome-linux64 -> /opt/chrome}`).
- Variáveis de ambiente e seus defaults (`USE_*`, `WORKER_*`, `SCRIPT_URL`, `HELPER_URLS`,
  `CHROME_PROFILE_URL`, `TASK_*`, `SCREEN_*`, `PJEOFFICE_*`, `A1_PFX_*`, `EGRESS_*`, `RESOURCE_*`, `PREFLIGHT_*`,
  `VNC_*`, `LOG_MAX_MB`, `SCRIPT_SHA256`, `LOG_POST_*`, `PING_URL*`, `SCREENSHOT_*`, `PAGE_ON_FAIL`, `HANDOFF_*`,
  `XDG_SESSION_TYPE=x11`).
  Sem `EGRESS_PROXY_URL` o container sai direto, como sempre (recurso opcional, só alguns clientes). Os defaults do entrypoint
  estão travados em `tests/unit/test_entrypoint.py`.
- HTTP do standby: `POST /task` (202 com `run_id`), `GET /task/<run_id>`, `GET /tasks`, `GET /health`.
- Build-args usados pelo release: `BUILD_PJEOFFICE=1`, `ENABLE_PDF_TOOLS=1`,
  `ENABLE_VNC=1`, `ENABLE_NOVNC=1`, `CHROME_PROFILE_URL`, `SELENIUMBASE_REFRESH`, `SECURITY_REFRESH` (valor fixo no
  Dockerfile, trocado pela rotina de vulnerabilidades),
  `IMAGE_REVISION`/`IMAGE_CREATED` (só a identificação, na última camada). `SELENIUMBASE_VERSION` (fixo no
  Dockerfile; `latest` só no canário do nightly).

Para conferir se uma mudança alterou o contrato, compare snapshots
(veja "Validação" abaixo).

## Antes de mexer, leia a parte certa

As regras por assunto ficam em arquivos separados. Leia só o que a tarefa toca, mas leia antes de editar.

| Vai mexer em | Leia |
|---|---|
| `Dockerfile.trixie`, `requirements.txt`, Chrome/Firefox, SeleniumBase, fontes, ARM64, PJeOffice, tamanho | [docs/agents/imagem.md](docs/agents/imagem.md) |
| `entrypoint.sh`, loop, prazo, standby, resultado das tarefas, página/tela da falha, log, ping, `WORKER_ENV_*`, noVNC | [docs/agents/execucao.md](docs/agents/execucao.md) |
| certificado A1, ACs da ICP-Brasil, relay de saída, proxy, URL em log | [docs/agents/certificado-e-rede.md](docs/agents/certificado-e-rede.md) |
| vulnerabilidades, receitas (`recipes/`), página do projeto (`site/`) | [docs/agents/manutencao.md](docs/agents/manutencao.md) |
| não sabe em qual arquivo está | [docs/agents/mapa.md](docs/agents/mapa.md) |
| por que algo é como é | [docs/agents/historico.md](docs/agents/historico.md) |

## Mapa curto

| Caminho | Papel |
|---|---|
| `Dockerfile.trixie`, `requirements.txt` | a imagem de produção |
| `image/app/` | **tudo** que vai para `/app`; nada fora de `image/` chega à imagem (`.dockerignore` em allowlist) |
| `tests/unit/` · `tests/image/` | rápidos, no host · dentro da imagem (portão) |
| `scripts/test-image.sh` | o portão: o mesmo no CI, no release e no nightly |
| `scripts/try-script.py` | roda um script na imagem local e devolve um JSON |
| `recipes/`, `examples/`, `docs/`, `site/` | receitas, exemplos, guias e a página do projeto |
| `.github/workflows/` | CI, release, nightly, vulnerabilidades, página e teste de carga |

## Regras que valem sempre

- Recurso novo não muda o que já roda: fica desligado por padrão, ou não altera saída nem exit code do script.
- Nada ali derruba o worker: ping, POST, telas, página da falha e resultado gravado falham com um aviso.
- Os pacotes Python com versão fixa (`pandas`, `PyPDF2`...) ficam onde estão: há scripts antigos que dependem deles.
- O exit code do container é o do script, e o comando direto (`docker run imagem <comando>`) continua com `exec`.

## Validação (faça antes de concluir qualquer tarefa)

1. **Testes unitários** (segundos):
   ```bash
   pip install -r requirements-dev.txt && pytest
   ```
2. **Build igual ao de produção** (quando tocar em `Dockerfile.trixie`, `requirements.txt` ou `image/`):
   ```bash
   docker build -f Dockerfile.trixie --build-arg BUILD_PJEOFFICE=1 --build-arg ENABLE_PDF_TOOLS=1 \
     --build-arg ENABLE_VNC=1 --build-arg ENABLE_NOVNC=1 -t rpa-worker:local .
   ```
3. **Portão de qualidade na imagem** (o mesmo do CI e do release):
   ```bash
   scripts/test-image.sh rpa-worker:local
   ```
   Para depurar um teste isolado, rode pytest dentro da imagem com `-p no:seleniumbase`
   (o plugin do SeleniumBase aborta com pytest-timeout) e diretório de trabalho gravável
   (`-w /tmp`). Veja `docs/TESTING.md`.
4. **Contrato preservado:**
   ```bash
   scripts/image-snapshot.sh ghcr.io/nailtongomes/rpa-worker-selenium:latest snapshots/latest
   scripts/image-snapshot.sh rpa-worker:local snapshots/local
   diff -ru snapshots/latest snapshots/local
   ```
   Diferenças esperadas devem ser explicadas. Atualizações do Debian ou do PyPI desde o
   último release são normais; mudanças de path, env ou entrypoint não são.

## CI e release

- `ci.yml` (todo PR; na `main`, só `unit-tests`; PR que não toca na imagem nem no portão não a constrói:
  `scripts/ci-needs-image.sh`): `unit-tests` → build com as mesmas flags do release →
  `scripts/test-image.sh` (bloqueante) → ClearCote (informativo, `continue-on-error`). O job `image`
  roda em matriz: amd64 (`ubuntu-latest`) e arm64 (`ubuntu-24.04-arm`), os dois bloqueantes.
- `build-push-ghcr.yml` (push na `main` que muda `Dockerfile.trixie`, `requirements.txt`,
  `image/**` ou o próprio workflow; ou manual): build com `load` e **sem push** →
  `scripts/test-image.sh` na mesma imagem → diff com a `:latest` atual → `docker push` das
  tags `latest`, `sha-<7>`, `YYYYMMDD-HHMMSS` → GitHub Release com digest, PRs, diff da imagem e
  comandos de rollback (`scripts/release-notes.sh`, informativo). Em matriz: o arm64 publica as mesmas
  tags com sufixo `-arm64` (sem GitHub Release próprio). Mantém 10 versões no GHCR (5 por arquitetura).
- `nightly.yml`: segunda e quinta, build sem cache + portão + relatório do que mudaria + variante FFmpeg; todo dia,
  ICP-Brasil e canário do SeleniumBase (só versão nova).
- `security.yml`: vulnerabilidades da imagem publicada todo dia, PR de correção (merge humano) e issue
  ([docs/VULNERABILITIES.md](docs/VULNERABILITIES.md)). CI e release reprovam dependência comprometida.
- Regras travadas em `tests/unit/test_workflows.py`: push só depois do portão, mesmas flags
  em CI/nightly/release, nenhum `|| exit 0`. Passos informativos usam `continue-on-error`.

## Convenções

- **Bash:** `#!/bin/bash` + `set -e`; variáveis `local`; aspas em toda expansão; `shellcheck`
  sem erros (o CI verifica `--severity=error`).
- **Python:** 3.13, docstrings, type hints quando ajudarem, `logging` em código novo.
  Testes com `pytest`, usando `assert` (nunca `return True/False`).
- **YAML:** 2 espaços; compose sem o campo `version` (obsoleto).
- **Dockerfile:** comentários em inglês no estilo já existente; blocos opcionais
  controlados por `ARG ENABLE_*`/`BUILD_*`; nunca `COPY . .`.
- **Docs:** README e AGENTS em português; links relativos.
- **Este arquivo é carregado em toda sessão:** regra de um assunto só vai para `docs/agents/`; aqui, no máximo
  uma linha apontando para ela (`tests/unit/test_agent_docs.py` trava o tamanho).

## Segurança

- Nunca commitar segredos (`.env`, `.pfx`, `.p12`, `.pem`, `.key`). Use `.env.example`.
- Certificado A1 real **nunca** vai para o GitHub (nem em secrets): os testes usam a ICP de teste de
  `a1_testkit.py`; o A1 real é validado no servidor com `python /app/a1_check.py`. A senha
  nunca é registrada em log nem passada em linha de comando (`pk12util -w`, `keytool -storepass:file`).
- `EGRESS_PROXY_URL` contém a senha do relay: prefira `EGRESS_PROXY_URL_FILE`; o repassador nunca
  a registra (`Upstream.masked`).
- `LOG_POST_URL`/`PING_URL` costumam levar token no caminho: prefira os `_FILE`; no log só esquema e host.
  O POST leva a saída do script como ela é: o script não deve imprimir segredos.
- VNC/noVNC não têm senha por padrão: só para debug em rede confiável, com `VNC_PASSWORD_FILE` ou atrás de
  proxy com auth (`docs/VNC_CADDY_PROXY.md`). A senha vai para o x11vnc por arquivo `0600` que ele apaga ao
  ler (`-passwdfile rm:`), nunca no argv, e `VNC_PASSWORD` é removida do ambiente dos scripts.
- `CHROME_PROFILE_URL` vira `ENV` na imagem publicada. É uma decisão consciente do mantenedor.
