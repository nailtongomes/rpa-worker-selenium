# AGENTS.md — guia para agentes de IA

Este repositório produz **uma única imagem de produção**:
`ghcr.io/nailtongomes/rpa-worker-selenium:latest`, construída a partir de
[`Dockerfile.trixie`](Dockerfile.trixie). O mesmo Dockerfile gera também a variante ARM64
(`:latest-arm64`, mesmo contrato) para servidores Ampere/Graviton. Ela roda automações (Selenium/SeleniumBase,
Chrome e Firefox, PJeOffice, certificados A1) contra sistemas judiciais brasileiros
e **está em produção**. Toda mudança deve preservar o comportamento atual,
a menos que o objetivo da tarefa seja justamente mudá-lo.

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
  `/app/browser_stability.py` (+ `/app/image_info.json`, gravado no build), `/opt/icp-brasil/` (`raizes.pem`, `acs.pem`),
  `/etc/opt/chrome*/policies/managed/popups.json` e os drivers do SeleniumBase (`seleniumbase/drivers/chromedriver`,
  `uc_driver`, `cft_drivers/{chromedriver,uc_driver,chrome-linux64 -> /opt/chrome}`).
- Variáveis de ambiente e seus defaults (`USE_*`, `WORKER_*`, `SCRIPT_URL`, `HELPER_URLS`,
  `CHROME_PROFILE_URL`, `TASK_*`, `SCREEN_*`, `PJEOFFICE_*`, `A1_PFX_*`, `EGRESS_*`, `RESOURCE_*`, `PREFLIGHT_*`,
  `VNC_*`, `LOG_MAX_MB`, `SCRIPT_SHA256`, `LOG_POST_*`, `PING_URL*`, `SCREENSHOT_*`, `HANDOFF_*`,
  `XDG_SESSION_TYPE=x11`).
  Sem `EGRESS_PROXY_URL` o container sai direto, como sempre (recurso opcional, só alguns clientes). Os defaults do entrypoint
  estão travados em `tests/unit/test_entrypoint.py`.
- Build-args usados pelo release: `BUILD_PJEOFFICE=1`, `ENABLE_PDF_TOOLS=1`,
  `ENABLE_VNC=1`, `ENABLE_NOVNC=1`, `CHROME_PROFILE_URL`, `SELENIUMBASE_REFRESH`, `SECURITY_REFRESH` (valor fixo no
  Dockerfile, trocado pela rotina de vulnerabilidades),
  `IMAGE_REVISION`/`IMAGE_CREATED` (só a identificação, na última camada). `SELENIUMBASE_VERSION` (fixo no
  Dockerfile; `latest` só no canário do nightly).

Para conferir se uma mudança alterou o contrato, compare snapshots
(veja "Validação" abaixo).

## Mapa do repositório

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
| `image/app/worker_time.py` | quanto tempo o script ainda tem: lê `WORKER_EXEC_DEADLINE` (gravado pelo entrypoint e pelo `task_server.py` a cada execução); `hora_de_parar(margem)`, `restante()` |
| `image/app/worker_env.py` | variáveis de ambiente vindas de um JSON (`WORKER_ENV_JSON`/`_FILE` antes dos padrões, `WORKER_ENV_URL` depois do relay): valida nomes, tipos e o formato das variáveis da imagem, modo `preencher`/`substituir`, entrega ao bash registros separados por NUL; inválido = exit 78 |
| `image/app/browser_stability.py` | o browser aguenta? sessão longa, sessões recriadas, falhas controladas (lenta, travada, cortada, 500/503), regressão do UC (`uc_especial`) e os modos Selenium/SeleniumBase/UC/UC+cft; classifica cada falha (`CHROMEDRIVER_EXITED`, `SESSION_LOST`...) e guarda o diagnóstico (log `--verbose` do ChromeDriver, PIDs, cgroup/OOM, shm, zombies); roda no portão e no servidor ([docs/CHROMEDRIVER_STABILITY.md](docs/CHROMEDRIVER_STABILITY.md)) |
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
| `docs/sizing/precos.json` | preços (VPS, Fargate) com data e fonte + capacidade medida; base do `sizing-cost.py` e do [docs/SIZING.md](docs/SIZING.md) |
| `scripts/` | `load-test.py` (quantos workers por máquina: N containers com o robô sintético, lentidão/falhas/CPU/RAM por nível), `sizing-cost.py` (custo VPS x Fargate com a capacidade medida), `test-image.sh` (portão), `run-recipe.py` (roda uma receita do shutup-and-run com o Docker local), `image-snapshot.sh`, `release-notes.sh` (notas do GitHub Release), `update-icp-brasil.py`, `build-site.py` (monta a página: versões do Dockerfile + último release) e `vuln-scan.py`/`vuln-fix.py` (vulnerabilidades pela base OSV e a correção no `requirements.txt`/`SECURITY_REFRESH`) |
| `.github/workflows/ci.yml` | CI de PR: unit tests + build igual ao release + `test-image.sh` |
| `.github/workflows/build-push-ghcr.yml` | release: build → `test-image.sh` → push para o GHCR |
| `.github/workflows/nightly.yml` | build diário sem cache + `test-image.sh` + relatório de drift |
| `.github/workflows/load-test.yml` | teste de carga manual (e numa branch que muda o teste), amd64 e arm64, com a imagem publicada; não publica nada |
| `.github/workflows/security.yml` | vulnerabilidades da `:latest`/`:latest-arm64` todo dia: PR `security/auto-fix` (CI disparado nele, merge humano), issue quando precisa de gente, vermelho com dependência comprometida |
| `.github/workflows/pages.yml` | publica `site/` no GitHub Pages (push em `site/**` na `main`, depois de cada release e manual) |
| `.github/dependabot.yml` | PR semanal agrupado atualizando as GitHub Actions |

## Como fazer mudanças comuns

**Adicionar um arquivo ao `/app` da imagem:** coloque-o em `image/app/`. Nada fora de
`image/` chega à imagem. Se for executável, marque no git (`git update-index --chmod=+x`).

**Adicionar um pacote Python:** edite `requirements.txt`. O SeleniumBase é instalado logo depois, num segundo `pip install`
da mesma camada, na versão fixa de `ARG SELENIUMBASE_VERSION` (ele fixa o Selenium; num pip só daria conflito com
`psutil==6.1.0`). Ele pode passar por cima
de pins do `requirements.txt` (hoje: `psutil==6.1.0` → roda 7.2.2). Pacotes
instalados em camadas posteriores, como o `websockify` do noVNC, também podem fazer isso
(hoje: `cryptography<47` → roda 50.0.2).

**Atualizar o SeleniumBase:** só depois do canário do nightly (`seleniumbase-canary`, que constrói com
`SELENIUMBASE_VERSION=latest` e roda o `browser_stability.py`) passar com a versão nova; então troque o ARG num PR.
A 4.58.0 quebrou o modo UC em produção quando a imagem seguia "sempre a mais recente". Os drivers do SeleniumBase
são hard links do ChromeDriver da imagem e `cft_drivers/chrome-linux64` aponta para `/opt/chrome`: o build confere
(`cmp`) e falha se o SeleniumBase baixar outro. A policy `popups.json` é necessária para o modo UC (abre páginas
4xx/5xx/reCAPTCHA com `window.open()`); não a remova sem rodar o cenário `uc_especial`.

**Atualizar Chrome/Firefox:** altere `ARG CHROME_VERSION`, `ARG FIREFOX_VERSION` e
`ARG GECKODRIVER_VERSION` no estágio builder. Chrome e ChromeDriver usam a mesma versão
(Chrome for Testing). A versão precisa existir para `linux64` **e** `linux-arm64` (Chrome for
Testing, desde a 153), e o Firefox/GeckoDriver para `linux-x86_64`/`linux64` **e** `linux-aarch64`.
Valide com os testes de imagem antes de mesclar (o CI roda o portão nas duas arquiteturas).

**ARM64 (`:latest-arm64`):** o Dockerfile escolhe os downloads por `TARGETARCH` (amd64/arm64; outra
arquitetura falha no build). O PJeOffice só existe para x64: no arm64 o JRE embutido é trocado pelo Zulu 8
com JavaFX para aarch64 (`ARG PJEOFFICE_JRE_ARM64_URL`/`_SHA256`, conferir o SHA-256 na API da Azul ao
atualizar). Nada de QEMU: CI, release e nightly usam o runner `ubuntu-24.04-arm`. O arm64 nunca recebe a tag
`latest` (sufixo `-arm64`).

**Adicionar um pacote do sistema:** use `apt-get install -y --no-install-recommends`
e termine o mesmo `RUN` com `rm -rf /var/lib/apt/lists/*`. Coloque-o perto de pacotes
do mesmo tipo e lembre que camadas mais acima invalidam o cache de tudo que vem depois.
Manuais, documentação e traduções que não são pt/en já ficam de fora (`/etc/dpkg/dpkg.cfg.d/90-rpa-worker-slim`).

**Tamanho da imagem:** `chown`/`chmod`/patch/`pip install` numa camada posterior gravam uma **segunda cópia**
de cada arquivo tocado (um `chown -R /opt/venv` separado custava ~670 MB). Mexa nos arquivos na mesma camada
que os cria; `tests/unit/test_dockerfile.py` trava isso para a venv e o ChromeDriver. Para ver o peso de cada
camada: `docker history --format '{{.Size}}\t{{.CreatedBy}}' <imagem>`.

**Fingerprint (fontes, locale, browser):** sites de tribunal comparam o que o browser mostra (fontes por canvas e
largura de texto, user agent, idioma, fuso). As fontes da imagem publicada estão travadas no portão
(`tests/image/fixtures/fontes.txt` + `FONT_MATCH` em `tests/image/test_contract.py`): adicionar ou remover pacote de
fonte, ou um pacote que puxe fonte (ex.: Ghostscript traz a Nimbus Sans, que responde por Helvetica), reprova o CI
até a fixture ser atualizada de propósito. A base do runtime é `debian:trixie-slim` (mesmos pacotes da
`debian:trixie`, sem docs/man): o primeiro `RUN` apaga a regra `dpkg.cfg.d/docker` da slim (ela descartaria as
traduções pt/pt_BR dos pacotes instalados depois) e as mensagens pt/pt_BR da própria base vêm da `debian:trixie`
por `COPY --from`. Não troque a base (Ubuntu, Alpine...) sem comparar o fingerprint antes e depois.

**Mexer no certificado A1:** a API pública é `image/app/a1cert.py` (scripts de produção importam).
Mantenha as assinaturas das funções e a regra de nunca expor a senha (log, argv, repr). Qualquer
mudança precisa passar em `tests/image/test_a1_certificate.py` (Chrome, UC e Firefox com mTLS).
O teste do PJeOffice (`pjeoffice_check.py`) digita a senha só pela entrada padrão do xdotool e devolve a
configuração do PJeOffice como estava.

**Mexer no relay de saída:** com `EGRESS_PROXY_URL` definido, **nada** pode sair direto: não
adicione downloads antes de `setup_egress_proxy` no `main()` do entrypoint, nem fallback direto no
repassador. A senha do relay nunca vai para log, variáveis exportadas ou `repr`. Valide com
`tests/image/test_egress.py` e os cenários de relay do `test-image.sh`. `HTTP(S)_PROXY`/`ALL_PROXY` definidos à
mão (`guard_manual_proxy`, no topo de `setup_egress_proxy`) sempre ganham o loopback no `NO_PROXY`/`no_proxy`: o
Selenium fala com o ChromeDriver em `http://localhost:<porta>` e, sem isso, manda a conexão ao proxy (o relay
recusa e o webdriver nem abre). Sem `EGRESS_PROXY_URL`, o proxy à mão é conferido na partida (`check_manual_proxy`,
`egress_fail`: para com `EGRESS_REQUIRED=1`); com ele, é trocado pelo repassador. Valores nunca vão para o log.

**Atualizar as ACs da ICP-Brasil:** `scripts/update-icp-brasil.py` (baixa do ITI, confere o SHA-512
publicado, o fingerprint das raízes e a cadeia de cada AC). O nightly avisa quando o ITI muda. Raiz nova
exige conferir o fingerprint e fixá-lo no script **e** em `tests/unit/test_a1cert.py`.

**Logs com URL:** nunca registre `SCRIPT_URL`/`HELPER_URLS`/`CHROME_PROFILE_URL`/URLs de usuário cruas: use
`mask_url` (bash, entrypoint) ou `script_downloader.mask_url`/`mask_text` (Python). O formato é esquema, host e o
nome do arquivo baixado (`https://***@host/…/job.py?***`): o caminho costuma ser o segredo (Gist secreto,
repositório privado, webhook) e some, assim como usuário/senha, query e um último segmento sem extensão. Preflight e
`egress_check` usam `keep_path=True` (sistemas do tribunal: caminho visível, só senha e valores da query
mascarados). URL para o `curl` vai pelo stdin (`curl_config_url ... | curl --config -`), nunca no argv.

**Mexer nas receitas (`recipes/`):** elas são copiadas e rodadas como estão. As do shutup-and-run seguem o
contrato dele (campos aceitos, `cpu` ≤ 1 e `memory` ≤ 2g do perfil `shared-pc`, certificado nos caminhos fixos
`/run/shutup-and-run/...`); `tests/unit/test_recipes.py` trava isso e o portão roda `teste-a1.json`. Segredos só
como `secret_env: null` ou arquivo; URLs de exemplo em `example.com`; portas só em `127.0.0.1`.

**Medidor de recursos (`resource_usage.py`):** fica entre o entrypoint/standby e o script. Ele nunca pode
mudar o exit code (sinal vira 128+N, como no shell) nem segurar a saída do script (stdout/stderr herdados).
O comando direto (`docker run imagem <comando>`) continua com `exec`, sem o medidor no meio.
O preflight só avisa sobre o ambiente (shm, disco, memória, CPU, relógio); nada ali reprova o worker,
e a conferência do relógio nunca sai direto quando há relay. A divisão por processo lê a PSS
(`smaps_rollup`, cara) só a cada `PSS_REFRESH_SECS`: o medidor não pode pesar na CPU que ele mede.

**Loop (`WORKER_LOOP=1`):** a iteração roda em `timeout --kill-after` num `bash -c 'trap : TERM; ...'`.
O `trap` faz o bash esperar o script depois do SIGTERM; sem ele o `timeout` voltaria na hora e um script
que ignora o SIGTERM continuaria rodando. Depois de cada iteração, `cleanup_iteration` fecha só browsers e
drivers, reconhecidos pelo executável (`/opt/chrome`, `/opt/firefox`, chromedriver, uc_driver,
geckodriver). Serviços (Xvfb, OpenBox, PJeOffice, VNC, relay) nunca entram nessa lista.
`PREFLIGHT_ON_START=1` roda depois dos serviços e antes do primeiro script (e do standby).

**Partida depois de um restart:** `clear_stale_locks` roda antes de qualquer serviço. O `/tmp` sobrevive ao
`docker restart`, e o PID gravado num lock velho costuma ser de outro processo vivo na nova partida (PIDs se
repetem em containers). Por isso a decisão nunca é só "o PID está vivo?": o lock do Xvfb só fica se o dono for
um `Xvfb`, e as travas de perfil só saem se nenhum browser estiver rodando.

**Observabilidade (`worker_events.py`):** tudo desligado sem as variáveis, e nada ali muda o exit code
(falha vira aviso). Com `LOG_POST_URL`, e só nesse caso:
- a saída também vai para `/app/logs/worker.log` (`tee`);
- o script, o `sleep` do loop e o standby rodam em segundo plano com `wait` (`run_child`), para o trap do
  SIGTERM rodar na hora no `docker stop` (em primeiro plano o bash só roda o trap quando o comando termina, e o
  Docker mata tudo 10 s depois);
- o POST sai no trap `EXIT`.

Sem `LOG_POST_URL`, o caminho é o de sempre (primeiro plano). O comando direto continua com `exec` e não envia
nada. Ping e POST nunca saem direto quando há relay configurado e ainda não ligado, e as URLs deles aparecem
no log só como esquema e host (o segredo costuma estar no caminho).

**Displays:** o worker usa o `:99` (`DISPLAY`), que o VNC mostra. `SB(uc=True)` headful sem `headed=True` abre um
Xvfb próprio (`:1003`, 1440x1056) e põe o browser lá; `Driver(uc=True)` e `SB(..., headed=True)` usam o `:99`. Não
"conserte" isso na imagem sem medir o fingerprint (o tamanho da tela muda). As telas da falha pegam todos os Xvfb
vivos (`worker_events.extra_displays`, pelos sockets em `/tmp/.X11-unix`); o `handoff.py` mostra a janela no display
com que o container começou (`/proc/1/environ`) e avisa se o browser do script está em outro. `pyautogui.screenshot()`
depende do `scrot` e de `XDG_SESSION_TYPE=x11` (o pyscreeze só usa o scrot quando vê X11).

**Ajuda humana (`handoff.py`):** desligada sem `HANDOFF_URL`; nunca levanta exceção por falha de aviso ou de janela e
só sai do script em `exigir_ajuda()`. Mesmas regras do ping: URL fora do log, nada direto com relay configurado e
ainda não ligado. Exit code padrão 69 (não 75, que é o "sem trabalho" usual, nem 124/137 do timeout).

**Prazo e parada (`WORKER_EXEC_*`, `WORKER_STOP_*`, `WORKER_MAX_*`):** toda execução exporta
`WORKER_EXEC_STARTED_AT`, `WORKER_EXEC_DEADLINE` (quando vem o SIGTERM), `WORKER_ITERATION` e `WORKER_RUN_ID`
(`export_run_info`; no standby, `task_server.run_info`). Se mudar quando o timeout começa a contar, mude o prazo junto.
`WORKER_STOP_GRACE` (0 = como sempre) faz o `run_child` rodar em segundo plano e o `handle_sigterm` mandar SIGTERM
ao script antes de derrubar qualquer serviço (`script_pids` pula shells, `timeout` e o `resource_usage.py`, que sob o
entrypoint não repassa sinais; browsers ficam para o script fechar). `WORKER_STOP_EXIT_CODE` vazio mantém o exit 0
do `docker stop`. `WORKER_MAX_ITERATIONS`/`WORKER_MAX_UPTIME` só encerram entre iterações, com exit 0.

**Variáveis por JSON (`worker_env.py`):** desligado sem `WORKER_ENV_*`. A carga local roda no topo do entrypoint,
antes dos padrões (um padrão derivado segue o JSON); a URL só depois de `setup_egress_proxy` (nada sai direto) e
antes de qualquer download e serviço. O bash só faz `export`/`unset` dos registros NUL que o Python valida: nunca
`source`/`eval` do conteúdo. Valores nunca vão para o log nem para disco. JSON inválido ou URL fora do ar param o
container com 78: nunca rode com parte da configuração. Variável nova da imagem com formato fixo: acrescente em
`FORMATS`; variável que a partida usa antes da URL: em `LOCAL_ONLY_*` (ou trate em `load_env_url`); variável que
só vale na partida: em `STARTUP_*` (a atualização por iteração não a muda e a tarefa do standby a recusa).
`WORKER_ENV_REFRESH=1` baixa a URL antes de cada iteração do loop (a partir da segunda): volta ao ambiente de antes
da URL (`WORKER_ENV_BASE`, só na memória do bash, registros `?NOME`) e aplica o JSON novo; falha pula a iteração
(78), nunca derruba o loop. O `"env"` do `POST /task` usa `worker_env.task_environment` e vai só para o
`Popen` do script (o servidor não muda), com a saída do script mascarada pelos segredos dele.

**Segredos, causa e retorno (`worker_events.py`):** tudo o que sai (POST, `status.json`) passa por `mask` (nomes de
segredo, URLs com token, `<NOME>_FILE`, `WORKER_MASK_VARS`). `causa` é a tradução do exit code; o `motivo` do POST e
o `resultado` do status ficam como eram (painéis dependem deles). `WORKER_RESULT_FILE` é apagado a cada execução
(`export_run_info`, `task_server.clear_result`). `WORKER_DEADLINE_ENFORCE=1` só vale na execução única com
`SCRIPT_URL` e reusa o `timeout --kill-after` + `bash -c 'trap : TERM; ...'` do loop.

**Downloads no modo anônimo:** com `uc=True` + `incognito=True` o Chrome ignora `Browser.setDownloadBehavior`
(janela "Salvar arquivo" ou download perdido). O contorno fica nos scripts (`Page.setDownloadBehavior`, reaplicado
depois de reconectar e de fechar a aba), não na imagem: decisão do mantenedor. `tests/image/test_downloads.py` confere
o problema e o contorno, lendo o snippet de `docs/DOWNLOADS.md`. Se ficar vermelho, a mensagem diz se o problema
sumiu (atualize o guia e o teste) ou se o contorno quebrou (não publique).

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

**Página do projeto (`site/`):** PT e EN com a mesma estrutura (mesmos `id`, cartões e blocos de código), travada
em `tests/unit/test_site.py`, assim como os links (arquivos que existem no repositório) e a ausência de JavaScript,
recursos externos e dados pessoais. Funcionalidade nova que mereça destaque entra nas duas línguas. Nada de
afirmar o que a imagem não faz: a página descreve o que o portão testa.

**PJeOffice:** o launcher original (`/opt/pjeoffice/pjeoffice-pro.sh`) nunca é alterado. `PJEOFFICE_JAVA_XMX`
roda uma cópia ao lado dele (`.pjeoffice-xmx.sh`, que acha o jar pelo próprio diretório) com só o `-Xmx`
trocado. O `JAVA_TOOL_OPTIONS` não serve para isso: a opção da linha de comando vence.

**Mexer no entrypoint:** mantenha `set -e`, funções pequenas e o padrão de log
`$(log_timestamp) <emoji> mensagem`. Serviços que dependem de outro (OpenBox → Xvfb,
noVNC → VNC) devem checar a dependência e pular com aviso, não falhar.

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

- `ci.yml` (todo PR): `unit-tests` → build com as mesmas flags do release →
  `scripts/test-image.sh` (bloqueante) → ClearCote (informativo, `continue-on-error`). O job `image`
  roda em matriz: amd64 (`ubuntu-latest`) e arm64 (`ubuntu-24.04-arm`), os dois bloqueantes.
- `build-push-ghcr.yml` (push na `main` que muda `Dockerfile.trixie`, `requirements.txt`,
  `image/**` ou o próprio workflow; ou manual): build com `load` e **sem push** →
  `scripts/test-image.sh` na mesma imagem → diff com a `:latest` atual → `docker push` das
  tags `latest`, `sha-<7>`, `YYYYMMDD-HHMMSS` → GitHub Release com digest, PRs, diff da imagem e
  comandos de rollback (`scripts/release-notes.sh`, informativo). Em matriz: o arm64 publica as mesmas
  tags com sufixo `-arm64` (sem GitHub Release próprio). Mantém 10 versões no GHCR (5 por arquitetura).
- `nightly.yml`: build diário sem cache + portão + relatório do que mudaria + variante FFmpeg.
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

## Backlog da reforma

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
  (`scripts/sizing-cost.py`, `docs/sizing/precos.json`) em [docs/SIZING.md](docs/SIZING.md). Ao refazer, atualize
  a medição e os preços juntos (`cotacao`/`medicao.data`).
- [ ] **Fase 3:** alinhar `requirements.txt` com o que de fato roda (`cryptography`, `psutil`,
  `oscrypto`); revisar `set -e` x falha no download do profile.
