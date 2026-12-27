# Mapa detalhado do repositório

O resumo está no [AGENTS.md](../../AGENTS.md); aqui, o papel de cada arquivo.

| Caminho | Papel |
|---|---|
| `Dockerfile.trixie` | imagem de produção (multi-stage: downloads → runtime) |
| `requirements.txt` | pacotes Python da imagem |
| `image/app/` | **tudo** que vai para `/app` na imagem (`COPY image/app/ /app/`) |
| `image/app/a1cert.py` | certificado A1: abrir `.pfx`, NSS do Chrome/Firefox, policy, `.p7s`, PAdES, limpeza |
| `image/app/a1_check.py`, `a1_testkit.py` | verificador do A1 e ferramentas de teste (ICP de teste, servidor mTLS local) |
| `image/app/egress_proxy.py`, `egress_check.py`, `egress_testkit.py` | relay de saída: repassador local + config de browsers/Python/Java, verificador e relay de referência/teste |
| `image/app/preflight.py` | "o worker está pronto?": browsers + `a1_check` + `egress_check` num JSON; `PREFLIGHT_URLS` confere sistemas sem browser (DNS, TLS/ICP-Brasil, HTTP; só avisos) |
| `image/app/resource_usage.py` | CPU/memória de cada execução pelo cgroup (média, p95, pico, sugestão de reserva) e por grupo de processos pelo `/proc` (Chrome, PJeOffice, Xvfb, script...); o entrypoint e o standby rodam o script através dele (`RESOURCE_SUMMARY=1`); `report` junta `/app/logs/resources.jsonl` |
| `image/app/worker_events.py` | o que aconteceu, para quem acompanha de fora (tudo opcional): `status.json` (`WORKER_STATUS=1`), ping por execução (`PING_URL`), telas da falha (`SCREENSHOT_ON_FAIL=1`) e POST do log no fim do container (`LOG_POST_URL`) |
| `image/app/handoff.py` | ajuda humana pelo noVNC (desligada sem `HANDOFF_URL`): `pedir_ajuda()`/`exigir_ajuda()` avisam por POST, mostram "Concluí"/"Não consigo" (xmessage) no display do VNC e esperam o script, o botão, o arquivo `/app/tmp/ajuda-concluida` ou o prazo |
| `image/app/page_summary.py`, `image/app/hooks/` | a página da falha em texto (seletores, mensagens, console), lida antes do `quit()`; `resumo(driver)`/`salvar(driver)` para os scripts |
| `image/app/run_records.py` | resultado de cada tarefa do standby (`/app/logs/runs/<run_id>.json`), lido pelo `GET /task/<run_id>` |
| `image/app/GUIA_SCRIPTS.md` | guia curto para quem escreve scripts (gente ou agente): vai em `/app` e vira o `llms.txt` do site |
| `scripts/try-script.py` | roda um script na imagem local como em produção e devolve um JSON (erro, página, retorno, log) |
| `image/app/worker_time.py` | quanto tempo o script ainda tem: lê `WORKER_EXEC_DEADLINE` (gravado pelo entrypoint e pelo `task_server.py` a cada execução); `hora_de_parar(margem)`, `restante()` |
| `image/app/worker_env.py` | variáveis de ambiente vindas de um JSON (`WORKER_ENV_JSON`/`_FILE` antes dos padrões, `WORKER_ENV_URL` depois do relay): valida nomes, tipos e o formato das variáveis da imagem, modo `preencher`/`substituir`, entrega ao bash registros separados por NUL; inválido = exit 78 |
| `image/app/browser_stability.py` | o browser aguenta? sessão longa, sessões recriadas, falhas controladas (lenta, travada, cortada, 500/503), regressão do UC (`uc_especial`) e os modos Selenium/SeleniumBase/UC/UC+cft; classifica cada falha (`CHROMEDRIVER_EXITED`, `SESSION_LOST`...) e guarda o diagnóstico (log `--verbose` do ChromeDriver, PIDs, cgroup/OOM, shm, zombies); roda no portão e no servidor ([docs/CHROMEDRIVER_STABILITY.md](../CHROMEDRIVER_STABILITY.md)) |
| `image/app/image_info.py` | qual imagem é esta: grava `/app/image_info.json` no build (`IMAGE_REVISION`), primeira linha do log e `"imagem"` no preflight |
| `image/app/pjeoffice_check.py` | o PJeOffice assina? Chrome clica em "Testar" na página local dele (127.0.0.1:8800), xdotool responde a senha; usado pelo `a1_check` com `USE_PJEOFFICE=1` |
| `image/icp-brasil/` | raízes (fingerprint fixado) + ACs oficiais da ICP-Brasil (ITI) → `/opt/icp-brasil`; só para validar cadeia do A1, fora do trust store |
| `image/patch_chromedriver.py` | usado só no build (montado com `--mount=type=bind` na camada que copia o ChromeDriver; nunca entra na imagem) |
| `image/patch_oscrypto.py` | usado só no build (montado na camada do `pip install`): corrige a regex de versão do OpenSSL do oscrypto 1.3.0, que recusa o openssl 3.5.10 do Debian (corrigido no repositório do oscrypto, sem release); sai quando houver release novo no PyPI |
| `legacy/` | Dockerfiles anteriores, só referência (nenhum workflow os usa): `Dockerfile.trixie` (antes da imagem enxuta, 3,8 GB) e `Dockerfile.trixie-base-completa` (runtime em `debian:trixie` em vez da slim) |
| `.dockerignore` | **allowlist**: só `requirements.txt` e `image/` entram no contexto |
| `tests/unit/` | testes rápidos no host (sem Docker) — rodam com `pytest` |
| `tests/image/` | testes que rodam dentro da imagem (contrato, serviços, browsers, integração) + `fixtures/` |
| `recipes/` | receitas plug and play (JSON do shutup-and-run, compose, scripts modelo); validadas por `tests/unit/test_recipes.py`, e a de teste do A1 roda no portão |
| `examples/server/` | N workers num servidor: compose com 4 workers + `workers.sh` (docker run) |
| `examples/compose/` | compose de worker, standby, debug (VNC) e Caddy |
| `examples/scripts/` | scripts de exemplo (não vão para a imagem) |
| `docs/` | guias de uso (inclusive `GOVBR.md`, login gov.br); `docs/baseline/` tem a foto da imagem de produção |
| `site/` | página do projeto no GitHub Pages (PT em `index.html`, EN em `en/`), HTML/CSS sem JavaScript nem recursos externos; o bloco "versão atual" é preenchido no build |
| `tests/load/` | robô sintético (`job_rpa.py` + `page.html`) do teste de carga |
| `docs/sizing/precos.json` | preços (VPS, Fargate) com data e fonte + capacidade medida; base do `sizing-cost.py` e do [docs/SIZING.md](../SIZING.md) |
| `scripts/` | `load-test.py` (quantos workers por máquina: N containers com o robô sintético, lentidão/falhas/CPU/RAM por nível), `sizing-cost.py` (custo VPS x Fargate com a capacidade medida), `test-image.sh` (portão), `ci-needs-image.sh` (este PR precisa da imagem?), `nightly-plan.sh` (o que o nightly faz hoje), `run-recipe.py` (roda uma receita do shutup-and-run com o Docker local), `image-snapshot.sh`, `release-notes.sh` (notas do GitHub Release), `update-icp-brasil.py`, `build-site.py` (monta a página: versões do Dockerfile + último release) e `vuln-scan.py`/`vuln-fix.py` (vulnerabilidades pela base OSV e a correção no `requirements.txt`/`SECURITY_REFRESH`) |
| `.github/workflows/ci.yml` | CI de PR: unit tests + (se `scripts/ci-needs-image.sh` pedir) build igual ao release + `test-image.sh`; push na `main`: só unit tests |
| `.github/workflows/build-push-ghcr.yml` | release: build → `test-image.sh` → push para o GHCR |
| `.github/workflows/nightly.yml` | todo dia: ICP-Brasil e, se houver versão nova, canário do SeleniumBase; segunda e quinta: build sem cache + `test-image.sh` + relatório de drift + variante FFmpeg (`scripts/nightly-plan.sh`) |
| `.github/workflows/load-test.yml` | teste de carga manual, amd64 e arm64, com a imagem publicada; não publica nada |
| `.github/workflows/security.yml` | vulnerabilidades da `:latest`/`:latest-arm64` todo dia: PR `security/auto-fix` (CI disparado nele, merge humano), issue quando precisa de gente, vermelho com dependência comprometida |
| `.github/workflows/pages.yml` | publica `site/` no GitHub Pages (push em `site/**` na `main`, depois de cada release e manual) |
| `.github/dependabot.yml` | PR semanal agrupado atualizando as GitHub Actions |
