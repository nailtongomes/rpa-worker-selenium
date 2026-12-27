# O que já foi feito (e por quê)

Histórico das fases do projeto. Leia só quando precisar do contexto de uma decisão antiga.

- [x] **Fase 0:** baseline da imagem de produção (`docs/baseline/`) e `scripts/image-snapshot.sh`.
- [x] **Fase 1:** remoção das imagens legadas, nova estrutura (`image/`, `tests/`, `examples/`, `docs/`),
  `.dockerignore` em allowlist, `COPY` explícito, SeleniumBase sempre na versão mais recente (hoje fixo + canário, veja abaixo),
  compose de exemplo corrigidos, testes unitários consolidados e rodando no CI.
- [x] **Fase 2:** release só publica após `scripts/test-image.sh` na mesma imagem; gatilho inclui
  `image/**` e `requirements.txt`; um único build igual ao de produção no CI; sem `|| exit 0`;
  testes de browser offline (fixtures locais) + online (página do projeto); `smoke_test.py`
  falha se o browser falhar; build noturno sem cache com relatório de drift.
- [x] **Certificado A1:** `a1cert.py` (API), `a1_check.py` (verificador para o A1 real, no servidor),
  `a1_testkit.py` (ICP de teste + servidor mTLS) e cenário no portão; Actions em Node 24 + Dependabot.
- [x] **Relay de saída:** `EGRESS_PROXY_URL` (SOCKS5/HTTP com senha) para todo o tráfego, fail-closed,
  DNS no relay, WebRTC/QUIC bloqueados, `egress_check.py` e cenários no portão.
- [x] **Quick wins:** URLs com token mascaradas nos logs; relay conferido antes de cada iteração do
  loop; `/app/preflight.py`; ACs da ICP-Brasil em `/opt/icp-brasil` (`verify_chain`); GitHub Release
  com notas e rollback; loop do entrypoint sem duplicação (usa as mesmas funções via `export -f`).
- [x] **Receitas:** `recipes/` (shutup-and-run: teste do A1, rotina, tarefa por poll; Docker local com noVNC;
  worker na VPS saindo pela internet do cliente), `scripts/run-recipe.py` e cenário no portão; o preflight tenta
  de novo um browser lento (aviso, não falha).
- [x] **ARM64:** `:latest-arm64` (Chrome for Testing/Firefox ARM, PJeOffice com Zulu 8 FX aarch64), portão em
  runner ARM nativo no CI/release/nightly; teste de assinatura do PJeOffice pela página local
  (`pjeoffice_check.py`) no portão e no preflight; receita `recipes/servidor-arm/`.
- [x] **Ambiente e dimensionamento:** preflight confere `/dev/shm`, disco, memória, CPU e relógio (avisos);
  versão da imagem na primeira linha do log e no preflight (`image_info.py`); resumo de CPU/memória por
  execução com sugestão de reserva e relatório de várias execuções (`resource_usage.py`).
- [x] **Imagem enxuta:** de 3,8 GB para ~2,6 GB sem mudar o que a imagem faz: venv e ChromeDriver sem cópia
  duplicada entre camadas; sem Java 21 (o `java`/`keytool` do PATH é o Java 8 do PJeOffice), sem o ffmpeg do
  PJeOffice (stub), sem `pcsc-tools`/Perl, sem traduções fora pt/en, manuais e testes do pandas/numpy. Dockerfile
  anterior em `legacy/`.
- [x] **Operação do worker:** divisão do resumo de recursos por processo e momento dos picos; loop com SIGKILL
  para script travado (`WORKER_KILL_AFTER`) e limpeza de browsers/drivers esquecidos entre iterações
  (`WORKER_CLEANUP`); `PREFLIGHT_ON_START=1` para falhar na partida.
- [x] **Partida defensiva:** locks velhos do Xvfb/Chrome/Firefox removidos depois de restart; Xvfb falha
  rápido mostrando o erro; `PJEOFFICE_JAVA_XMX`; `SCRIPT_SHA256`; rotação opcional de `/app/logs` (`LOG_MAX_MB`, desligada por padrão); VNC com
  senha (`VNC_PASSWORD_FILE`) e só visualização (`VNC_VIEW_ONLY`).
- [x] **Estabilidade do ChromeDriver:** causa do `Connection refused` ~60 s depois de navegar (SeleniumBase 4.58 no UC
  sem `--disable-popup-blocking`) corrigida com policy de pop-ups; SeleniumBase fixo + canário no nightly; drivers do
  SeleniumBase (inclusive `cft=True`) = ChromeDriver/Chrome da imagem; `browser_stability.py` no portão (sozinho e 3
  containers com 2 GB/1 CPU, com e sem PJeOffice) com diagnóstico classificado.
- [x] **Observabilidade e eficiência:** POST do log no fim do container (`LOG_POST_URL`, últimas linhas +
  `worker.txt` opcional), telas do Xvfb na falha (`SCREENSHOT_ON_FAIL`), ping por execução (`PING_URL`), espera
  crescente no loop sem trabalho (`WORKER_IDLE_EXIT_CODE`) e `/app/logs/status.json` (`WORKER_STATUS`); tudo opt-in.
- [x] **Base slim:** runtime em `debian:trixie-slim` (~70 MB a menos) com os mesmos pacotes, traduções pt/pt_BR,
  fontes e fingerprint dos browsers (comparados antes/depois em 10 modos); fontes travadas no portão; NSS do Chrome
  (`/root/.pki/nssdb`, vazio) sempre presente; Dockerfile anterior em `legacy/`. SeleniumBase 4.59.2 (corrige o UC
  sem a policy; Client Hints coerentes com o user agent no CDP headless) num PR à parte, com o fingerprint medido.
- [x] **Displays e ajuda humana:** telas da falha também do Xvfb que o `SB(uc=True)` headful abre por conta própria;
  `pyautogui.screenshot()`/`locateOnScreen()` funcionando (`scrot` + `XDG_SESSION_TYPE=x11`, fontes e fingerprint
  iguais); ajuda humana pelo noVNC (`handoff.py`, `HANDOFF_URL`).
- [x] **Downloads no modo anônimo:** problema do `uc` + `incognito` (Chrome 158/159) e contorno dos scripts
  vigiados no portão (`tests/image/test_downloads.py`, `docs/DOWNLOADS.md`); a imagem não muda.
- [x] **Prazo e parada graciosa:** prazo de cada execução para o script (`WORKER_EXEC_DEADLINE`,
  `WORKER_DEADLINE_SECS`, `/app/worker_time.py`), id e iteração (`WORKER_RUN_ID`, `WORKER_ITERATION`, também no
  status, no POST e no ping), aviso ao script no `docker stop` antes de derrubar os serviços (`WORKER_STOP_GRACE`),
  exit code do `docker stop` (`WORKER_STOP_EXIT_CODE`) e reciclagem do loop (`WORKER_MAX_ITERATIONS`/`_UPTIME`).
- [x] **Configuração e resultado:** variáveis por JSON (`WORKER_ENV_JSON`/`_FILE`/`_URL`, `preencher` por padrão,
  inválido = exit 78), segredos mascarados no POST e no `status.json` (`WORKER_MASK_VARS`), `causa` do exit code
  (status, ping `{causa}`, POST), retorno do script (`WORKER_RESULT_FILE`) e prazo aplicado na execução única
  (`WORKER_DEADLINE_ENFORCE`).
- [x] **Página, gov.br e configuração por iteração:** página do projeto no GitHub Pages em PT/EN (`site/`,
  `pages.yml`, versão atual preenchida no build), guia gov.br (`docs/GOVBR.md`, `a1cert.GOVBR_URL_PATTERNS`, script
  modelo), sistemas no preflight (`PREFLIGHT_URLS`), `WORKER_ENV_URL` a cada iteração (`WORKER_ENV_REFRESH`) e
  `"env"` por tarefa no standby.
- [x] **Vulnerabilidades:** rotina diária na base OSV (`security.yml`, `scripts/vuln-scan.py`), correção automática
  em PR (`scripts/vuln-fix.py`: versões corrigidas no `requirements.txt`, `ARG SECURITY_REFRESH` + `apt-get upgrade`),
  issue para o que precisa de gente e dependência comprometida bloqueando CI e release.
- [x] **URLs e proxy à mão:** `SCRIPT_URL`/`HELPER_URLS`/`CHROME_PROFILE_URL` no log só com host e nome do arquivo
  (caminho, query e senha fora; também nas exceções do standby), URL do perfil fora do argv do `curl`;
  `HTTP(S)_PROXY` à mão com o loopback no `NO_PROXY` e conferido na partida (`tests/image/test_manual_proxy.py`).
- [x] **Dimensionamento:** teste de carga (`scripts/load-test.py`, `load-test.yml`, robô sintético no perfil dos
  `RESOURCE_SUMMARY` de produção), ~2,25 workers por vCPU e ~1,3 GB cada, custo VPS x Fargate com preços datados
  (`scripts/sizing-cost.py`, `docs/sizing/precos.json`) em [docs/SIZING.md](../SIZING.md). Ao refazer, atualize
  a medição e os preços juntos (`cotacao`/`medicao.data`).
- [x] **Para agentes de IA:** resultado de cada tarefa do standby (`run_id`, `GET /task/<run_id>`, `/app/logs/runs`),
  página da falha em texto ligada por padrão (`PAGE_ON_FAIL`), `scripts/try-script.py`, guia curto de scripts
  (`GUIA_SCRIPTS.md`, `llms.txt`) e este AGENTS dividido por assunto; ACs da ICP-Brasil atualizadas e download do ITI
  com novas tentativas (o nightly ficou vermelho por isso em dezembro de 2026).
- [x] **Prevenção de falhas e autorrecuperação:** limpeza dos perfis do Chrome atual e do UC, serviço de apoio que falha
  não derruba o container, durações inválidas voltam ao padrão, tela refeita no meio do loop, `WORKER_MAX_FAILURES`,
  desistência rápida em 404/403/página de login, aviso de script vazio (teste de fumaça), standby com novas tentativas
  e saída fora do UTF-8, partida ~4 s mais rápida e espera pelo PJeOffice (`PJEOFFICE_WAIT`). SeleniumBase 4.60.5,
  Chrome 159.0.8154.112, Firefox 153.9.0esr. Testes de PDF assinado e `.p7s` com carimbo do tempo.
- [x] **Menos minutos no GitHub Actions:** o merge não repete no CI o que o release já faz, PR sem efeito na imagem não a
  constrói (`scripts/ci-needs-image.sh`), nightly completo só segunda e quinta e canário só para versão nova
  (`scripts/nightly-plan.sh`), teste de carga só manual.
- [ ] **Fase 3:** alinhar `requirements.txt` com o que de fato roda (`cryptography`, `psutil`,
  `oscrypto`); revisar `set -e` x falha no download do profile.
