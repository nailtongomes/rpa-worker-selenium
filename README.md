# rpa-worker-selenium

Imagem Docker de produção para automação web (RPA) em sistemas judiciais brasileiros:
**Chrome + Firefox + Selenium/SeleniumBase**, execução *headful* com Xvfb + OpenBox,
**PJeOffice Pro** e suporte a certificados digitais (A1/NSS).

```bash
docker pull ghcr.io/nailtongomes/rpa-worker-selenium:latest
```

A imagem é construída a partir de [`Dockerfile.trixie`](Dockerfile.trixie) (Debian 13 "Trixie")
e publicada no GHCR pelo GitHub Actions a cada mudança na `main`. Para servidores **ARM64**
(Oracle Ampere, Hetzner CAX, AWS Graviton), use `:latest-arm64`: mesma imagem e mesmo contrato,
testada no mesmo portão num runner ARM ([receita do servidor ARM](recipes/servidor-arm/README.md)).

> **Página do projeto (PT/EN):** <https://nailtongomes.github.io/rpa-worker-selenium/>: o que a imagem
> resolve, funcionalidades, segurança e a versão publicada.

> **Começando?** As [receitas plug and play](recipes/README.md) têm arquivos prontos para copiar:
> testar o seu certificado A1 no PC com o [shutup-and-run](https://github.com/nailtongomes/shutup-and-run),
> rotinas no PC sem orquestrador, tarefas cadastradas na nuvem (ou por uma IA) e executadas no PC,
> desenvolvimento vendo o browser, worker na VPS saindo pela internet do cliente e servidor ARM barato.

---

## O que vem na imagem

| Componente | Versão / origem | Observação |
|---|---|---|
| Debian | 13 (Trixie), base `debian:trixie-slim` | locale `pt_BR.UTF-8`, `TZ=America/Sao_Paulo`; fontes travadas no portão (fingerprint) |
| Python | 3.13 (venv em `/opt/venv`) | pacotes em [`requirements.txt`](requirements.txt) |
| Google Chrome for Testing + ChromeDriver | `ARG CHROME_VERSION` | mesma versão, baixados juntos |
| Firefox ESR (pt-BR) + GeckoDriver | `ARG FIREFOX_VERSION` / `ARG GECKODRIVER_VERSION` | profile `selenium.default-release` com NSS pronto |
| SeleniumBase (+ Selenium, fixado por ele) | `ARG SELENIUMBASE_VERSION` (fixo; hoje 4.60.5) | versões novas passam antes pelo canário do nightly; `Driver()`, `Driver(uc=True)` e `Driver(uc=True, cft=True)` prontos com o ChromeDriver e o Chrome da imagem, sem download na hora |
| PJeOffice Pro (com o Java 8 dele, que também é o `java`/`keytool` do PATH) | 2.5.16 | `BUILD_PJEOFFICE=1` no release |
| ImageMagick + Ghostscript | Debian | `ENABLE_PDF_TOOLS=1` no release |
| x11vnc + noVNC | Debian / GitHub | `ENABLE_VNC=1`, `ENABLE_NOVNC=1` no release |
| FFmpeg (gravação de tela) | — | **não incluso** na imagem publicada (`ENABLE_FFMPEG=0`) |
| xdotool, wmctrl, xclip, scrot, xmessage | Debian | automação de janelas no Xvfb; `pyautogui.screenshot()`/`locateOnScreen()` (clique por imagem) funcionam (`scrot` + `XDG_SESSION_TYPE=x11`) |

As versões exatas da imagem atual estão registradas em
[`docs/baseline/`](docs/baseline/) (gerado por `scripts/image-snapshot.sh`).

**Imagem enxuta.** A imagem tinha 3,8 GB, e cerca de 700 MB disso eram cópias repetidas de arquivos
entre camadas. Ficaram de fora também: o Java 21 do sistema (o PJeOffice usa o Java 8 que vem com ele),
o ffmpeg do PJeOffice (só para cortar vídeo; no lugar há um stub que sai com erro), o `pcsc-tools`
(diagnóstico de token A3), as traduções do Chrome e do sistema que não são pt/en, manuais/documentação
dos pacotes e as suítes de teste do pandas/numpy. Desde 30/11/2026 o runtime parte da `debian:trixie-slim`
(os mesmos 78 pacotes e arquivos da `debian:trixie`, sem manuais/documentação; ~70 MB a menos), mantendo as
mensagens pt/pt_BR da base, as fontes e o fingerprint dos browsers iguais. Os Dockerfiles anteriores ficam em
[`legacy/`](legacy/), só como referência: [`Dockerfile.trixie`](legacy/Dockerfile.trixie) (antes da imagem
enxuta) e [`Dockerfile.trixie-base-completa`](legacy/Dockerfile.trixie-base-completa) (base `debian:trixie`).
O release não os usa; para voltar à imagem antiga basta o rollback por tag, veja abaixo.

---

## Uso rápido

### Executar um script uma vez

```bash
docker run --rm --shm-size=2g \
  -e SCRIPT_URL="https://exemplo.com/meu-script.py" \
  -e USE_XVFB=1 -e USE_OPENBOX=1 \
  ghcr.io/nailtongomes/rpa-worker-selenium:latest
```

### Testar um script e receber um JSON (`scripts/try-script.py`)

```bash
scripts/try-script.py meu.py --env CLIENTE=12 --timeout 300
```

Roda o script na imagem local pelo mesmo caminho da produção e imprime **um JSON** no stdout (o log vai para o stderr):
`ok`, `exit_code`, `causa`, `erro` (com a linha do script), `paginas` (a [página da falha](#página-da-falha-em-texto-page_on_fail)),
`retorno`, `log`, `recursos` e `telas`. Só precisa do Docker, e o exit code é o do script. Serve para você e para um agente
de IA corrigir um script sozinho: o que ele precisa saber cabe no [guia de scripts](image/app/GUIA_SCRIPTS.md).

- `--helper util.py`, `--pfx a1.pfx --password-file senha.txt`, `--image rpa-worker:local`, `--out pasta`.
- `--env NOME` (sem valor) usa o valor do seu ambiente: melhor para segredos. Os valores não vão para a linha de
  comando do Docker.

### Worker em loop (produção)

```bash
docker run -d --name rpa-worker-01 --shm-size=2g --restart=always \
  -e SCRIPT_URL="https://exemplo.com/meu-script.py" \
  -e WORKER_LOOP=1 -e WORKER_TIMEOUT=3600 -e WORKER_RESTART_DELAY=120 \
  -e USE_XVFB=1 -e USE_OPENBOX=1 -e USE_PJEOFFICE=1 \
  ghcr.io/nailtongomes/rpa-worker-selenium:latest
```

Versão com Docker Compose: [`examples/compose/docker-compose.worker.yml`](examples/compose/docker-compose.worker.yml)
(detalhes em [`docs/WORKER.md`](docs/WORKER.md)).

### Vários workers no mesmo servidor (ex.: 4)

```bash
cd examples/server
cp ../../.env.example .env && nano .env   # SCRIPT_URL e segredos
docker compose up -d                      # 4 workers: rpa-worker-01..04
# ou, só com Docker:
./workers.sh start 4
```

Guia completo (atualização, rollback, override por worker):
[`examples/server/README.md`](examples/server/README.md). Quantos workers por máquina e quanto custa
(teste de carga, VPS x Fargate): [`docs/SIZING.md`](docs/SIZING.md) — ~2,25 workers por vCPU, ~1,3 GB cada.

### Ver o navegador ao vivo (noVNC)

```bash
docker run --rm --shm-size=2g -p 6080:6080 \
  -e SCRIPT_URL="https://exemplo.com/meu-script.py" \
  -e USE_XVFB=1 -e USE_OPENBOX=1 -e USE_VNC=1 -e USE_NOVNC=1 \
  ghcr.io/nailtongomes/rpa-worker-selenium:latest
# abrir http://localhost:6080/vnc.html
```

Sem senha, o VNC fica aberto para quem alcançar a porta: use só em rede confiável. Para pedir
senha, monte um arquivo e aponte `VNC_PASSWORD_FILE` para ele (ou use `VNC_PASSWORD`, que fica
visível no `docker inspect`). O noVNC pede a mesma senha na tela. Só os 8 primeiros caracteres
contam, por limitação do protocolo VNC. `VNC_VIEW_ONLY=1` deixa só assistir, sem clicar nem digitar,
para acompanhar uma execução sem atrapalhar.

O VNC mostra o display do worker (`:99`). `SB(uc=True)` headful sem `headed=True` abre um Xvfb próprio e o
browser não aparece no VNC: use `SB(uc=True, headed=True)` ou `Driver(uc=True)` quando quiser acompanhar ou
[pedir ajuda humana](#ajuda-humana-pelo-novnc-handoff_url).

```bash
  -e USE_VNC=1 -e USE_NOVNC=1 -e VNC_VIEW_ONLY=1 \
  -e VNC_PASSWORD_FILE=/run/secrets/vnc -v "$PWD/vnc-senha.txt:/run/secrets/vnc:ro" \
```

### Modo standby (recebe tarefas por HTTP)

Veja [`examples/compose/docker-compose.standby.yml`](examples/compose/docker-compose.standby.yml)
e a seção "Standby" de [`docs/WORKER.md`](docs/WORKER.md).

Uma tarefa por container: depois de rodar o script (com sucesso, falha ou timeout), o servidor sai com exit `0`
(`1` se o próprio worker falhar no meio da tarefa) e a política de restart (`restart: always`, como no compose de
exemplo) sobe um container limpo para a próxima. Se o download do script falhar, o script não roda e o servidor
continua esperando outra tarefa.

O `202` traz um `run_id`, e o resultado fica disponível depois que o container reinicia (`/app/logs/runs`, as últimas 50):

```bash
curl -H "Authorization: Bearer $TOKEN" http://localhost:8080/task/<run_id>   # GET /tasks lista as últimas
```

- `estado`: `executando`, `concluido` ou `interrompido` (o container caiu no meio).
- No fim: `exit_code`, `causa`, `duracao_s`, `retorno`, as últimas linhas (`log`, `stderr`), `recursos` e, na falha,
  `erro` e `paginas` ([página da falha](#página-da-falha-em-texto-page_on_fail)).
- O servidor sai depois de cada tarefa: durante o restart a conexão é recusada por alguns segundos. Se o container é
  **recriado** (não só reiniciado), monte um volume em `/app/logs` para não perder os resultados.

A tarefa pode trazer variáveis só para aquele script, com as mesmas regras do [JSON de variáveis](#variáveis-por-json-worker_env_json-worker_env_file-worker_env_url):

```json
{"script_url": "https://.../job.py", "script_name": "job.py",
 "env": {"LOTE": 7, "CLIENTE_SENHA": "..."}, "env_mode": "preencher"}
```

- `env_mode`: `preencher` (padrão, só o que o container ainda não tem) ou `substituir` (`null` apaga).
- O que só vale na partida ou no loop (`USE_*`, `SCREEN_*`, `VNC_*`, `PJEOFFICE_*`, `WORKER_TIMEOUT`, `SCRIPT_URL`,
  `HELPER_URLS`...) e as variáveis do sistema são recusados com **400**, sem rodar nada. A resposta e o log
  mostram só os nomes.
- Os segredos do `env` (nomes com `SENHA`, `TOKEN`... e `WORKER_MASK_VARS`) saem como `***` na saída do script.

### Certificado digital A1

A imagem traz `/app/a1cert.py` para os scripts configurarem o A1 em Python:

```python
import a1cert

cert = a1cert.load_from_env()                       # A1_PFX_URL + A1_PFX_PASSWORD(_FILE)
a1cert.install_chrome(cert, ["https://pje.tjrn.jus.br"])  # NSS + AutoSelectCertificateForUrls
a1cert.install_firefox(cert)                        # NSS do profile + seleção automática
a1cert.sign_p7s(cert, "peticao.pdf")                # -> peticao.pdf.p7s (attached, CAdES-BES)
a1cert.uninstall(cert)                              # limpeza ao final
```

Para conferir um certificado no servidor antes de usar em produção:

```bash
docker run --rm --shm-size=2g -e USE_XVFB=1 -e USE_OPENBOX=1 \
  -e A1_PFX_URL="https://exemplo.com/certificado.pfx" \
  -e A1_PFX_PASSWORD_FILE=/run/secrets/a1 -v "$PWD/a1-senha.txt:/run/secrets/a1:ro" \
  ghcr.io/nailtongomes/rpa-worker-selenium:latest python /app/a1_check.py
```

Ele abre o `.pfx`, mostra titular/CPF/validade, assina um PDF (`.p7s` e PAdES), confere se o
Java/PJeOffice abre o arquivo e se Chrome, SeleniumBase UC e Firefox apresentam o certificado
a um servidor HTTPS local. Senha com acento ou "ç" é recusada pelo Java/PJeOffice; o
verificador avisa, e `a1cert.export_pfx()` regrava o arquivo com outra senha.
A cadeia de um A1 ICP-Brasil é validada até as raízes oficiais do ITI, que vêm na imagem em
`/opt/icp-brasil` (`a1cert.verify_chain(cert)`). Isso não muda a confiança TLS dos browsers.
Guia completo: [`docs/A1_CERTIFICATE_GUIDE.md`](docs/A1_CERTIFICATE_GUIDE.md); exemplo:
[`examples/scripts/example_a1_certificate.py`](examples/scripts/example_a1_certificate.py).

**Login gov.br:** por certificado A1 (`a1cert.install_chrome(cert, a1cert.GOVBR_URL_PATTERNS)`, sem senha nem
código) ou por CPF + senha, com o código da verificação em duas etapas digitado por uma pessoa pelo noVNC
([ajuda humana](#ajuda-humana-pelo-novnc-handoff_url)). Guia: [`docs/GOVBR.md`](docs/GOVBR.md); script modelo:
[`examples/scripts/example_govbr_login.py`](examples/scripts/example_govbr_login.py).

### Saída pela internet do cliente (relay, opcional)

Para clientes cujos sistemas só aceitam o IP do cliente (whitelist), todo o tráfego do
container (Chrome, SeleniumBase, Firefox, Python, PJeOffice) pode sair por um relay:

```bash
docker run -d --shm-size=2g \
  -e EGRESS_PROXY_URL='socks5://usuario:senha@relay.exemplo.com.br:1080' \
  -e EGRESS_EXPECTED_IP=200.200.200.200 \
  -e SCRIPT_URL=... -e USE_XVFB=1 -e USE_OPENBOX=1 \
  ghcr.io/nailtongomes/rpa-worker-selenium:latest
```

Fica desligado por padrão. Com o relay configurado e fora do ar, o container para em vez
de sair pelo IP do servidor. Com `WORKER_LOOP=1`, o relay é conferido antes de cada
iteração: se ele cair, a iteração é pulada e o worker volta sozinho quando o relay voltar. Requisitos do relay e a rotina de teste
(`python /app/egress_check.py`) estão em [`docs/EGRESS_RELAY.md`](docs/EGRESS_RELAY.md).

### Preflight: o worker está pronto?

```bash
docker exec worker-01 python /app/preflight.py --json /data/preflight.json
```

Um comando, um JSON. Confere se Chrome, SeleniumBase UC e Firefox abrem. Se houver
`A1_PFX_URL`, roda o `a1_check.py`; se houver `EGRESS_PROXY_URL`, roda o
`egress_check.py`. `--url https://sistema...` confere se o worker alcança os sistemas.
Termina com exit 0 se nada falhou. Um browser que só abre na segunda tentativa (máquina com
pouca CPU) vira aviso, não falha.

Antes dos browsers, o preflight confere o ambiente do container e só avisa, sem reprovar:
`/dev/shm` abaixo de 1 GB (o Chrome trava com "page crash"; use `--shm-size=1g`), disco livre
abaixo de 2 GB, limite de memória abaixo do recomendado (2 GB com `USE_PJEOFFICE=1`, 1 GB sem),
menos de 1 CPU e relógio com mais de 30 s de diferença. O relógio é comparado com o horário de um
servidor HTTPS (`--clock-url`, `PREFLIGHT_CLOCK_URL`, `off` desliga), pela saída configurada:
com relay, passa pelo relay. O JSON traz também a imagem (`"imagem"`: revisão, tag, arquitetura,
browsers).

Para o worker conferir isso sozinho ao subir, use `PREFLIGHT_ON_START=1` (desligado por padrão). O
preflight roda depois dos serviços (Xvfb, PJeOffice...) e antes da primeira tarefa. Se falhar, o
container para com exit 1 e a mensagem diz o que falhou, em vez de quebrar no meio do primeiro
processo. O relatório fica em `/app/logs/preflight.json`. `PREFLIGHT_ARGS` passa opções, por exemplo
`PREFLIGHT_ARGS="--browsers chrome --url https://pje.tjxx.jus.br"` para conferir só o Chrome e o
sistema que o worker usa.

**Os sistemas respondem daqui? (`PREFLIGHT_URLS`)** Sem abrir browser, para cada URL (separadas por vírgula ou
espaço; ou `--target URL`): DNS, conexão, TLS e a resposta HTTP.

```bash
docker run --rm -e PREFLIGHT_URLS="https://pje.tjxx.jus.br https://sso.acesso.gov.br" \
  ghcr.io/nailtongomes/rpa-worker-selenium:latest python /app/preflight.py --browsers none
```

```text
✅ sistema https://sso.acesso.gov.br: DNS 4 ms; conexão 12 ms; TLS TLSv1.3, emitido por ...; HTTP 302; 0.4s
⚠️  sistema https://pje.tjxx.jus.br: certificado não confiável para o sistema (...); é da ICP-Brasil, que os
    browsers não trazem: o Chrome pode recusar [...]
```

- Mostra quem emitiu o certificado do site, se o sistema confia nele, se é de uma AC da ICP-Brasil
  (`/opt/icp-brasil`) e avisa quando ele vence em até 15 dias.
- **Só avisa** (sistema fora do ar, HTTP 5xx, certificado): o exit code não muda, porque o problema pode ser do
  sistema e não do worker. Com `PREFLIGHT_ON_START=1`, roda na partida também.
- Com relay de saída, tudo passa por ele (o DNS também) e, com o relay desligado, nada sai direto.
- A URL vai para o relatório mascarada (`?token=***`).

### Qual imagem está rodando?

A primeira linha do log diz a tag, a arquitetura, a data do build e os browsers:

```text
🏷️  Imagem sha-4eda8ad (arm64) · build 20261124-153000 · Chrome 158.0.8127.36 · Firefox 153.7.0esr · SeleniumBase 4.59.0
```

`python /app/image_info.py --json` mostra o mesmo em JSON (gravado no build em `/app/image_info.json`).
Um build local, sem `IMAGE_REVISION`, aparece como `dev`.

### O browser aguenta? (`browser_stability.py`)

Muitas navegações numa sessão, sessões recriadas, uma sessão longa, página lenta/travada/cortada/500/503 e os
modos Selenium, SeleniumBase, UC e UC + `cft=True` (headless e headful), com os mesmos limites do worker:

```bash
docker run --rm --memory=2g --cpus=1 --shm-size=2g --init -e USE_XVFB=1 -e USE_OPENBOX=1 \
  -v "$PWD/estabilidade:/app/logs/stability" ghcr.io/nailtongomes/rpa-worker-selenium:latest \
  python /app/browser_stability.py --mode uc-headful --external
```

Cada falha sai classificada (`CHROMEDRIVER_EXITED`, `SESSION_LOST`, `CHROME_CRASH`, `RESOURCE_EXHAUSTED`,
`NAVIGATION_TIMEOUT`, `DNS_ERROR`...). O diagnóstico vai junto: log detalhado do ChromeDriver, PIDs e exit code,
memória e OOM do cgroup, `/dev/shm`, zombies, Xvfb, PJeOffice e screenshot. Site externo fora do ar é só aviso.

O mesmo teste roda no portão do CI e do release. Foi ele que mostrou a causa do `Connection refused` na porta
do ChromeDriver uns 60 s depois de uma navegação: regressão do SeleniumBase 4.58 no modo UC, corrigida na
imagem. Veja [docs/CHROMEDRIVER_STABILITY.md](docs/CHROMEDRIVER_STABILITY.md).

### Downloads no modo anônimo (`uc=True` + `incognito=True`)

Problema conhecido do Chrome: no modo anônimo, `Browser.setDownloadBehavior` não vale. Com tela aparece a janela
"Salvar arquivo"; no `headless2` o download some. O contorno é `Page.setDownloadBehavior`, chamado de novo depois
que o UC reconecta (`uc_open_with_reconnect`, `uc_click`, `uc_gui_*`) ou depois de fechar a aba em que foi
chamado. O snippet `liberar_downloads()` está em [docs/DOWNLOADS.md](docs/DOWNLOADS.md).

O portão roda esse snippet e confere que o problema continua e que o contorno funciona. Se um Chrome ou
SeleniumBase novo mudar qualquer um dos dois, o CI fica vermelho.

### Quanto o script consumiu (para dimensionar)

Ao fim de cada execução (`SCRIPT_URL`, cada iteração do loop e cada tarefa do standby), o log mostra
a média, o p95 e o pico de CPU e de memória do container, e sugere quanto reservar:

```text
📊 Recursos de tarefa.py (exit 0, 2m31s; cgroup v2 (container inteiro), 151 amostras)
   CPU: média 0,62 núcleo · p95 0,90 núcleo · pico 1,00 núcleo (limite 1,00 núcleo)
   memória: início 410 MB · média 812 MB · pico 1,13 GB (limite 2,00 GB, 56%)
   picos: memória aos 1m48s · CPU aos 12s
   por processo (CPU média · memória média / pico; memória PSS, aproximada):
     Chrome                   0,41 núcleo (66%) · 520 MB / 780 MB
     PJeOffice (Java)         0,12 núcleo (20%) · 190 MB / 210 MB
     script (Python)          0,04 núcleo (6%) · 60 MB / 75 MB
     Xvfb/OpenBox/VNC         0,02 núcleo (3%) · 32 MB / 32 MB
     chromedriver/geckodriver 0,01 núcleo (1%) · 14 MB / 15 MB
     outros                   0,01 núcleo (2%) · 25 MB / 29 MB
   💡 reserva sugerida: memória 1,41 GB (pico + 25%) · CPU 1,00 núcleo (p95)
RESOURCE_SUMMARY {"rotulo": "tarefa.py", "cpu": {...}, "memoria": {...}, "processos": {...}, "sugestao": {...}}
```

- É o container inteiro (script, browsers, Xvfb, PJeOffice), medido pelo cgroup como no `docker stats`.
  É isso que conta para a reserva. O "início" mostra quanto já estava em uso antes do script.
- "Por processo" diz quem consumiu, lido do `/proc` do container: CPU média de cada grupo (e a fatia
  dela na CPU do container) e memória média/pico. A memória por processo é a PSS (páginas
  compartilhadas divididas entre os processos), uma aproximação: a soma não bate exatamente com o total.
  "Picos" diz em que momento da execução foram os picos do container. `RESOURCE_PROCESSES=0` desliga a divisão.
- Avisa quando a CPU bateu no limite (`--cpus`) por 10% do tempo ou mais, porque aí a necessidade real
  é maior que a medida, e quando o kernel matou processos por falta de memória (OOM).
- A linha `RESOURCE_SUMMARY` é JSON para o orquestrador. A mesma linha vai para `/app/logs/resources.jsonl`.
  Para juntar várias execuções (média, pico médio e pico máximo por script, com a reserva sugerida
  para o pior caso):

```bash
docker exec worker-01 python /app/resource_usage.py report
```

Para medir um comando avulso: `python /app/resource_usage.py run -- python meu_script.py`.
`RESOURCE_SUMMARY=0` desliga. O exit code do script não muda.

### Tokens nas URLs

`SCRIPT_URL`/`HELPER_URLS` podem levar token (GitHub raw, S3/GCS pré-assinada, SAS do Azure,
`https://usuario:token@...`). O log mostra só o esquema, o host e o nome do arquivo
(`https://***@host/…/job.py?***`): caminho, usuário/senha e query ficam de fora.

### Variáveis por JSON (`WORKER_ENV_JSON`, `WORKER_ENV_FILE`, `WORKER_ENV_URL`)

Quando o orquestrador gera as variáveis de cada execução, em vez de dezenas de `-e` vai um JSON só:

```bash
docker run --rm -e WORKER_ENV_JSON='{"SCRIPT_URL": "https://.../job.py", "USE_XVFB": true, "LOTE": 7}' \
  ghcr.io/nailtongomes/rpa-worker-selenium:latest
```

| Fonte | Quando é lida | Pode trazer |
|---|---|---|
| `WORKER_ENV_FILE` (arquivo montado) | antes de tudo | qualquer variável permitida, inclusive `EGRESS_*` |
| `WORKER_ENV_JSON` (o JSON, ou o JSON em base64) | antes de tudo; vence o arquivo | idem |
| `WORKER_ENV_URL` (ou `WORKER_ENV_URL_FILE`) | na partida, depois do relay de saída | tudo menos `EGRESS_*`, `DISPLAY` e `FIREFOX_PROFILE_DIR` (já usadas) |

- **Modo (`WORKER_ENV_MODE`):** `preencher` (padrão) só define o que ainda não existe; a prioridade é
  `docker run -e` > JSON/arquivo > URL > padrões da imagem. `substituir` faz o JSON vencer, e `null` apaga a variável.
- **Formato:** um objeto `{"NOME": valor}`. Texto e número viram texto; `true`/`false` viram `1`/`0` (como os
  `USE_*`). Objeto, lista, nome fora de `MAIUSCULAS_COM_UNDERLINE` e variáveis do sistema (`PATH`, `LD_*`,
  `PYTHON*`, `HOME`, proxies) reprovam o JSON.
- **Validação:** as variáveis da imagem são conferidas pelo formato (`USE_*` só 0/1, `WORKER_TIMEOUT` duração,
  portas, URLs `http(s)://`, `SCRIPT_SHA256`...). As do seu script passam como vierem.
- **Falhou, para:** JSON inválido, variável incompatível ou URL que não responde (3 tentativas,
  `WORKER_ENV_TIMEOUT`=20 s cada) encerram o container com **exit 78**, sem rodar nada com metade da configuração.
- **Sigilo:** o log mostra só os nomes, nunca os valores; a URL aparece só como esquema e host;
  `WORKER_ENV_JSON` sai do ambiente do script (ele recebe as variáveis, não o JSON).
  `/app/tmp/worker-env.json` diz de onde veio cada variável, sem os valores.
- **Conferir antes:** `docker run --rm -v $PWD/vars.json:/vars.json <imagem> python /app/worker_env.py check /vars.json --url`.

Uma variável da URL que a partida já usou é aplicada onde dá: `LOG_POST_URL` liga a captura do log a partir dali
e `WORKER_STATUS=1` cria o `status.json`. Vale para todos os modos (execução única, loop, standby e comando
direto), uma vez por container.

**A cada iteração do loop (`WORKER_ENV_REFRESH=1`):** a URL é baixada de novo antes de cada iteração, a partir da
segunda, para o lote mudar sem reiniciar o container.

- Cada iteração recebe as variáveis de antes da URL mais as do JSON atual: o que sumiu do JSON volta ao valor de
  antes (ou ao padrão da imagem) e o que o `docker run` definiu continua vencendo no modo `preencher`.
- Variáveis que só valem na partida (`USE_*`, `SCREEN_*`, `VNC_*`, `NOVNC_*`, `PJEOFFICE_*`, `TASK_*`,
  `PREFLIGHT_*`, `LOG_POST_*`, `WORKER_MODE`, `WORKER_LOOP`, `WORKER_STATUS`, `CHROME_PROFILE_URL`, `LOG_MAX_MB`)
  ficam como estavam, com aviso no log se mudaram no JSON. `WORKER_TIMEOUT`, `SCRIPT_URL`, `HELPER_URLS`,
  `PING_URL`, `A1_*` e as do seu script mudam na hora.
- JSON inválido ou URL fora do ar: a iteração **não roda** (exit 78, causa `config_invalida` no status e no ping),
  as variáveis ficam como no último JSON bom e o loop tenta de novo depois de `WORKER_RESTART_DELAY`.
- Os valores anteriores ficam só na memória do entrypoint, nunca em disco.

### Segredos fora do que sai do container

O POST do fim (`LOG_POST_URL`) e o `status.json` passam por uma máscara: o valor de toda variável com nome de
segredo (`*PASSWORD*`, `*SENHA*`, `*TOKEN*`, `*SECRET*`, `*APIKEY*`, `*_KEY`, `*CREDENTIAL*`...) vira `***`,
inclusive quando vem de um `<NOME>_FILE`; as URLs com token (`SCRIPT_URL`, `HELPER_URLS`, `PING_URL`,
`LOG_POST_URL`, `HANDOFF_URL`, `EGRESS_PROXY_URL`, `WORKER_ENV_URL`) viram esquema e host. Para outras
variáveis, liste os nomes em `WORKER_MASK_VARS` (ex.: `WORKER_MASK_VARS=CLIENTE_CPF,CONTA`; pode vir no
próprio JSON das variáveis). Valores com menos
de 4 caracteres não são mascarados. O `docker logs` mostra a saída do script como ela é.

### Proteção contra leitura casual (`SCRIPT_PROTECTION`)

No monitor web do shutup-and-run (perfil server), inclua `"SCRIPT_PROTECTION": "compiled"`
no objeto `env` da tarefa que inicia o container Linux. Escolha o modo na criação do container.

| Modo | Arquivo usado pelo Python |
|---|---|
| `off` (padrão) | Fonte original, como nas versões anteriores |
| `minify` | Python reescrito por `ast.unparse`, sem comentários comuns, com formatação normalizada. Mantém nomes e docstrings. As linhas de erro podem mudar. |
| `compiled` | Bytecode CPython `.pyc` local. Helpers continuam importáveis pelo nome do módulo. Código que lê o próprio fonte ou depende de `__file__` terminar em `.py` pode exigir adaptação. |

Vale para `SCRIPT_URL` e `HELPER_URLS` em execução única e loop e para o script do POST
`/task` no standby. O POST não pode trocar o modo. Arquivos montados, repositórios clonados
e downloads feitos pelo próprio script ficam fora. Use um diretório de helpers exclusivo e limpo.
Em `compiled`, um helper `.py` preexistente impediria a importação do `.pyc` e causa erro.

Nos modos protegidos, o worker prepara o arquivo em diretório temporário privado e publica o
resultado por substituição atômica. O `SCRIPT_SHA256` da execução única e do loop confere o
original antes da transformação. Falha de transformação ou de download de helper interrompe
a execução. A limpeza do temporário ocorre na saída normal e nas exceções tratadas.

**Limite de proteção** — o original chega ao host. Administradores podem recuperá-lo ou
alterar a configuração. Bytecode é reversível e mantém constantes. Não inclua segredos no código.

### URLs e limpeza do script principal (opcionais)

Para ativar no perfil server do shutup-and-run, configure o `env` do container no monitor web.
As duas opções são independentes e vêm desligadas. Exemplo com bytecode:

```json
{"SCRIPT_PROTECTION": "compiled", "SCRIPT_HIDE_URLS": "1", "SCRIPT_CLEANUP": "1"}
```

- `SCRIPT_HIDE_URLS=1` retira `SCRIPT_URL`, `HELPER_URLS`, `CHROME_PROFILE_URL` e os respectivos
  nomes com sufixo `_FILE` do ambiente entregue à automação e herdado pelos processos filhos.
  O supervisor mantém a configuração para repetir downloads e registrar eventos. No standby,
  o servidor também deixa de colocar a URL da tarefa no ambiente global.
- `SCRIPT_CLEANUP=1` publica o principal com permissão `0700` no mesmo caminho em `/tmp`.
  Se o destino já existir ou o sistema de arquivos recusar hard links, a execução falha
  sem sobrescrever o destino. Ao fim de cada execução, inclusive em erro ou timeout, o worker
  tenta remover o arquivo se ele ainda for o original. Os helpers permanecem disponíveis.
  Em parada abrupta podem sobrar arquivos. Verifique o destino antes de reiniciar.
- Valem para execução única, loop e standby. Defina as opções na criação do container.
  Uma tarefa enviada via `POST /task` não pode alterá-las.

Essas opções reduzem a exposição acidental. Quem controla o host ainda pode acessar arquivos
e a configuração original via Docker, inclusive com `docker inspect` ou `docker exec env`.
Cópias em outros campos, arquivos ou payloads continuam acessíveis. Use URLs de curta duração.

### Conferir o script baixado (`SCRIPT_SHA256`)

Com `SCRIPT_SHA256=<saída do sha256sum>`, o worker só executa o `SCRIPT_URL` se o arquivo baixado
tiver exatamente esse hash. Se não tiver, o arquivo é apagado, o download não é repetido e o container
sai com erro. Protege contra um script trocado no caminho ou na origem, já que o worker roda com o A1
carregado. Gere o hash com `sha256sum meu-script.py`. Os `HELPER_URLS` não são conferidos.

### Container reiniciado (`docker restart`, política de restart)

O `/tmp` do container sobrevive ao restart, e com ele as travas da execução anterior. Antes de subir
qualquer serviço, o entrypoint remove o que ficou para trás:

- o lock do Xvfb (`/tmp/.X99-lock`), que impedia o Xvfb de subir com "Server is already active for display 99";
- as travas de perfil do Chrome (`SingletonLock`/`Socket`/`Cookie` em `/tmp`, `/app` e `/root`) e do Firefox
  (`lock`);
- os perfis temporários dos browsers.

Uma trava só é removida se o processo dono não estiver rodando: um Xvfb vivo no display é reaproveitado.
Se o Xvfb não subir, o log mostra o erro dele na hora, sem esperar 10 s.

Para workers que ficam no ar por muito tempo, `LOG_MAX_MB=50` (desligado por padrão) roda os arquivos de
`/app/logs` acima desse tamanho, na partida e entre as iterações do loop: o conteúdo vai para `<arquivo>.1` e o
arquivo recomeça vazio.

### Log no fim do container (`LOG_POST_URL`)

Para containers efêmeros (uma execução e descarta tudo): com `LOG_POST_URL` (ou `LOG_POST_URL_FILE`, que não
aparece no `docker inspect`), o worker faz um POST nessa URL quando o container termina, seja por fim normal,
erro, falha na partida ou `docker stop`. No loop, o POST também só acontece no fim do container.

- Sem anexos, o corpo é JSON:
  - `container`, `worker_id`, `imagem`, `modo` (`script`/`loop`/`standby`) e `script`;
  - `exit_code` e `motivo` (`concluido`, `falha` ou `parado`, no `docker stop`);
  - `causa`, o exit code em palavras (veja [Causa do fim](#causa-do-fim-e-retorno-do-script));
  - `retorno`, o JSON que o script gravou em `WORKER_RESULT_FILE` (se gravou);
  - `execucao_id` e `iteracao` da última execução (`WORKER_RUN_ID`, `WORKER_ITERATION`; vazios no standby);
  - `inicio`, `fim` e `duracao_s`;
  - `recursos`, o último resumo de CPU/memória;
  - `log`, as últimas `LOG_POST_LINES` (100) linhas, e `linhas`, quantas vieram;
  - `status`, com `WORKER_STATUS=1`.
- Com `LOG_POST_FULL=1`, ou quando há telas da falha, o POST vira `multipart/form-data`:
  - o mesmo JSON vai no campo `dados`;
  - o log inteiro vai no arquivo `log` (`worker.txt`, até os últimos 20 MB);
  - as telas vão como `tela_1`, `tela_2`...

Exemplo, com um webhook do n8n:

```bash
docker run --rm -e SCRIPT_URL=https://.../job.py \
  -e LOG_POST_URL=https://n8n.exemplo.com/webhook/<id> -e LOG_POST_FULL=1 \
  ghcr.io/nailtongomes/rpa-worker-selenium:latest
```

- **Captura:** só com `LOG_POST_URL` definida, a saída do entrypoint e do script também vai para
  `/app/logs/worker.log`. O `docker logs` continua igual.
- **Tempo:** o envio tem até `LOG_POST_TIMEOUT` (8) segundos e até 3 tentativas; o `docker stop` espera 10 s.
- **Exit code:** nunca muda. Se o envio falhar, só aparece um aviso no log.
- **Autenticação:** pode ir na própria URL (`https://usuario:senha@...`, ou token no caminho ou na query).
- **O que aparece no log:** só esquema e host da URL.
- **Relay:** com relay de saída configurado, o POST sai pelo relay. Se o container parar antes de o relay
  subir, nada é enviado direto.
- **Comando direto:** não se aplica (`docker run imagem <comando>`, que substitui o entrypoint).
- **Segredos no log:** os valores de variáveis com nome de segredo e das URLs com token viram `***` no POST
  ([veja](#segredos-fora-do-que-sai-do-container)); outro dado sensível que o script imprima vai como está.

### Tela da falha (`SCREENSHOT_ON_FAIL=1`)

Durante a execução do script, o worker guarda uma tela do Xvfb a cada `SCREENSHOT_INTERVAL` (10) segundos, e
mantém só as 3 mais recentes. Se o script falhar ou estourar o tempo, tira mais uma na hora e salva todas em
`/app/logs/falhas/<data>/`. Esse diretório fica com as últimas `SCREENSHOT_KEEP` (20) falhas. Se a execução dá
certo, as telas são apagadas.

- **Por que durante a execução:** um script que fecha o browser ao falhar (`with SB()`) deixaria só a área de
  trabalho vazia para um print tirado no fim.
- **Requisitos:** `USE_XVFB=1`.
- **Custo:** cerca de 0,1 s de CPU por tela.
- **Com `LOG_POST_URL`:** as telas vão anexadas.
- **Outros displays:** `SB(uc=True)` headful sem `headed=True` não usa o Xvfb do worker: o SeleniumBase abre um
  próprio (ex.: `:1003`, 1440x1056) e o browser fica lá. As telas pegam também esses displays
  (`tela-<data>-d1003.jpg`). O VNC/noVNC continua mostrando só o display do worker: para ver o browser por lá,
  use `SB(uc=True, headed=True)` ou `Driver(uc=True)` (tela de `SCREEN_WIDTH`x`SCREEN_HEIGHT`; o tamanho da tela
  muda o fingerprint).

### Página da falha em texto (`PAGE_ON_FAIL`)

**Ligado por padrão** (`PAGE_ON_FAIL=0` desliga). Uma tela mostra o que houve, mas não diz qual seletor usar. Quando o
script falha, a página em que ele estava vira um JSON em `/app/logs/falhas/<data>/pagina.json`:

```json
{"erro": {"tipo": "NoSuchElementException", "mensagem": "...", "arquivo": "/tmp/job.py", "linha": 22},
 "paginas": [{"url": "https://sistema.exemplo.br/consulta", "titulo": "Consulta", "texto": "...",
   "mensagens": ["Sessão expirada"], "erros_do_console": ["..."],
   "elementos": [{"seletor": "#pesquisar", "tag": "button", "texto": "Pesquisar", "coberto_por": "#cookies"}]}]}
```

- **Nada muda no script:** a página é lida pouco antes do `driver.quit()` dele (Chrome, UC e SeleniumBase; no Firefox, só
  com uma exceção em andamento), ou no fim, se o browser ficou aberto. Exit code, saída e tempo do script são os mesmos;
  a leitura leva uma fração de segundo e desiste em 4 s. Se a execução dá certo, é apagada.
- **Prazo:** quando a imagem para o script no prazo (loop, `WORKER_DEADLINE_ENFORCE=1`), a página é lida segundos antes.
- **Elementos:** até 100, com um seletor que acha só aquele elemento, inclusive em iframe e shadow DOM; avisa se está
  oculto, desabilitado, fora da tela ou coberto por outro.
- **Privacidade:** o valor digitado nos campos nunca entra, a query das URLs vira `***` e os segredos do ambiente são
  mascarados. O texto da página pode ter dados pessoais: o arquivo fica só em `/app/logs` (não vai no `LOG_POST_URL`).
  Ficam as últimas `SCREENSHOT_KEEP` (20) falhas, junto das telas.
- **Limites:** com um alerta aberto ou a página travada, só endereço e título. O comando direto
  (`docker run imagem <comando>`) não tem a captura.

No script, quando quiser: `from page_summary import resumo, salvar`. Com o container rodando:
`docker exec <container> python /app/page_summary.py ver`.

### Sinal de vida (`PING_URL`)

Ping antes e depois de cada execução (uma só na execução única; cada iteração no loop), no formato do
[healthchecks.io](https://healthchecks.io):

- `GET <url>/start` antes;
- `GET <url>/<exit code>` depois (`0` = ok);
- se o script avisou que não havia trabalho, o ping é `0`.

O serviço de monitoramento avisa quando um worker morre, trava ou para de rodar sem ninguém olhar o log.

Para outros serviços, a URL vira um modelo quando contém `{evento}` (`start`/`ok`/`fail`), `{status}`
(`up`/`down`) ou `{exit_code}`. Por exemplo, no Uptime Kuma:
`PING_URL=https://kuma.exemplo.com/api/push/<token>?status={status}&msg={evento}`.

`{causa}` vira a [causa do fim](#causa-do-fim-e-retorno-do-script) (vazia no `/start`), ex.:
`...?status={status}&msg={causa}`. `{run_id}` vira o `WORKER_RUN_ID` da execução. No healthchecks.io,
`PING_URL=https://hc-ping.com/<uuid>?rid={run_id}` junta o início e o fim de cada execução e mostra a duração
(a query fica no fim: `.../start?rid=...`).

Também aceita `PING_URL_FILE`. Falha no ping só gera aviso, e a URL não aparece no log.

### Ajuda humana pelo noVNC (`HANDOFF_URL`)

Para o que a automação não resolve sozinha (2FA, captcha difícil): o script pede ajuda, alguém resolve pelo
noVNC e o script continua.

```python
from handoff import pedir_ajuda, exigir_ajuda   # /app/handoff.py

ok = pedir_ajuda("2FA do gov.br", concluido=lambda: "painel" in driver.current_url)
exigir_ajuda("captcha do e-SAJ")   # sem ajuda no prazo: sys.exit(HANDOFF_EXIT_CODE)
```

1. POST JSON em `HANDOFF_URL` (evento `ajuda_pedida`) com motivo, container, `WORKER_ID`, prazo e o link do
   noVNC (`HANDOFF_VNC_URL`). O campo `text` já serve para Slack, Google Chat, Mattermost e Rocket.Chat; n8n e
   Make recebem o JSON inteiro.
2. Uma janela com "Concluí" e "Não consigo" aparece no display do VNC.
3. O script espera até: `concluido()` dar verdadeiro, alguém clicar em "Concluí", alguém criar o arquivo
   (`docker exec <worker> touch /app/tmp/ajuda-concluida`), "Não consigo" ou o prazo (`HANDOFF_TIMEOUT`, 600 s).
4. Outro POST com o desfecho: `ajuda_concluida`, `ajuda_recusada` ou `ajuda_expirada`.

`pedir_ajuda` devolve `True`/`False`; `exigir_ajuda` sai com `HANDOFF_EXIT_CODE` (69) sem ajuda. Pela linha de
comando: `python /app/handoff.py "2FA do gov.br" --prazo 600` (exit 0 ou o código).

- **Desligado** sem `HANDOFF_URL`/`HANDOFF_URL_FILE`: `pedir_ajuda` devolve `False` na hora.
- **Requisitos:** `USE_XVFB=1` + `USE_NOVNC=1` (ou `USE_VNC=1`), e o browser no display do VNC:
  `Driver(uc=True)` ou `SB(uc=True, headed=True)`. Se o browser estiver em outro display, fica um aviso no log.
- **Acesso ao noVNC:** com senha ou atrás de proxy com autenticação ([VNC_CADDY_PROXY](docs/VNC_CADDY_PROXY.md));
  sem `VNC_VIEW_ONLY=1`, senão ninguém consegue digitar.
- **Com `WORKER_STATUS=1`:** fase `aguardando_ajuda` durante a espera.
- **URL e relay:** como no ping (só esquema e host no log; com relay, nada sai direto). O motivo vai no aviso e
  no log: não coloque senha nem dados do processo nele.
- **Loop:** o `WORKER_TIMEOUT` continua valendo; deixe folga para o prazo da ajuda.

### Loop sem trabalho (`WORKER_IDLE_EXIT_CODE`)

Para scripts que buscam tarefas: combine um exit code para "não havia nada a fazer", por exemplo
`sys.exit(75)` com `WORKER_IDLE_EXIT_CODE=75`. Quando o script sai com esse código:

- a iteração não conta como falha;
- a espera até a próxima dobra a cada rodada vazia seguida (`WORKER_RESTART_DELAY` × 2, × 4...), até
  `WORKER_IDLE_MAX_DELAY` (1800 s);
- a primeira rodada com trabalho volta ao intervalo normal.

Com N workers parados, isso economiza CPU (Python e Chrome subindo à toa), tráfego pelo relay e requisições ao
seu servidor de tarefas. Use um código de 1 a 255 que não seja 124 nem 137, que são do timeout. Na execução
única, o exit code chega ao container como está.

### Prazo da execução e parada graciosa

A cada execução o script recebe estas variáveis:

| Variável | O que é |
|---|---|
| `WORKER_EXEC_STARTED_AT` | início desta execução (epoch, segundos) |
| `WORKER_EXEC_DEADLINE` | quando o script recebe o SIGTERM (epoch); vazio = sem prazo conhecido |
| `WORKER_ITERATION` | número da iteração do loop (1 fora dele) |
| `WORKER_RUN_ID` | id único da execução (UUID): vai no `status.json`, no POST do fim e no ping (`{run_id}`) |

De onde vem o prazo:

- **Loop:** `WORKER_TIMEOUT` depois do início da iteração (contado antes do download do script). No prazo vem o
  SIGTERM; `WORKER_KILL_AFTER` segundos depois, o SIGKILL.
- **Standby:** `WORKER_TIMEOUT` depois de a tarefa começar; no prazo o script é morto.
- **Execução única e comando direto:** a imagem não tem limite. Defina `WORKER_DEADLINE_SECS` com o limite do
  orquestrador (ex.: o `timeout_secs` do shutup-and-run), contado da partida do container. Sem ele, fica vazio.
  Com `WORKER_DEADLINE_ENFORCE=1` (só na execução única com `SCRIPT_URL`), a própria imagem aplica o prazo como
  no loop: SIGTERM no `WORKER_EXEC_DEADLINE`, SIGKILL `WORKER_KILL_AFTER` segundos depois, exit `124`/`137`. Se o
  prazo já passou quando o script ia começar, ele não roda (exit `124`). Sem a variável, o prazo só informa.

Para sair antes do corte, use `/app/worker_time.py`:

```python
from worker_time import hora_de_parar, restante

for processo in fila:
    if hora_de_parar(margem=120):   # faltam 2 min ou menos; sem prazo, nunca
        salvar_progresso()
        sys.exit(75)                # com WORKER_IDLE_EXIT_CODE=75, não conta como falha
    tratar(processo)
```

Em bash: `python /app/worker_time.py --margem 120 || exit 75` (imprime os segundos que faltam; sai com 1 quando é
hora de parar).

**`docker stop` com aviso ao script (`WORKER_STOP_GRACE`).** Por padrão (`0`), no `docker stop` o worker derruba
Xvfb, PJeOffice, VNC e relay na hora, e o script não é avisado: perde a tela no meio de um clique e morre 10 s
depois. Com `WORKER_STOP_GRACE=20`:

1. o script recebe o SIGTERM primeiro, com tudo ainda de pé;
2. o worker espera até 20 s o script terminar;
3. só então derruba os serviços.

O script trata o sinal como quiser (`signal.signal(signal.SIGTERM, ...)`: salvar, fechar o browser, sair). O
Docker espera 10 s por padrão antes do SIGKILL: use `docker stop -t` ou `stop_grace_period` no compose maior que
`WORKER_STOP_GRACE` (some `LOG_POST_TIMEOUT` se usar `LOG_POST_URL`). Vale para execução única, loop e standby.

**Exit code do `docker stop` (`WORKER_STOP_EXIT_CODE`).** Por padrão um container parado sai com `0`, como se
tivesse dado certo. Com `WORKER_STOP_EXIT_CODE=143` (o 128 + 15 do SIGTERM), o orquestrador vê que foi
interrompido.

### O que o worker resolve sozinho

| Problema | O que acontece |
|---|---|
| Xvfb morre no meio do loop | antes da próxima iteração a tela volta, com OpenBox, PJeOffice, VNC e noVNC |
| VNC, noVNC ou gravação não sobem (porta ocupada, sem FFmpeg) | aviso no log; o script roda sem eles |
| Script travado, browser esquecido aberto | SIGTERM, SIGKILL, browsers fechados e perfis temporários do Chrome, do UC e do Firefox apagados |
| Download do script falha por rede | novas tentativas por até 90 s (no standby, 3 tentativas) |
| Endereço do script responde 401, 403, 404, 410 ou uma página HTML (ex.: tela de login) | desiste na 3ª tentativa (~15 s), com o motivo no log |
| Script vazio, ou `SCRIPT_URL` vazio | aviso no log e o teste de fumaça roda no lugar |
| `WORKER_RESTART_DELAY=2min` e outras durações inválidas | vale o padrão, com aviso |
| `WORKER_LOOP=true`, `USE_XVFB=sim`... | continua desligado, como sempre foi, mas o log avisa: use `1` |
| Loop que só falha | com `WORKER_MAX_FAILURES=5`, sai com exit 1 depois de 5 falhas seguidas e o restart sobe um container limpo |

Se o próprio Xvfb não subir na partida, o container continua parando com erro: sem tela, nada funcionaria.

### Reciclar o container do loop (`WORKER_MAX_ITERATIONS`, `WORKER_MAX_UPTIME`)

Worker em loop por dias acumula memória (Chrome, Java) e arquivos. Com `WORKER_MAX_ITERATIONS=50` ou
`WORKER_MAX_UPTIME=12h` (segundos, ou `30m`, `12h`, `2d`), o loop termina com exit `0` entre duas iterações,
nunca no meio de uma, e a política de restart (`--restart=always` ou `unless-stopped`; `on-failure` não serve,
porque o exit é 0) sobe um container novo. Com `WORKER_STATUS=1`, a fase fica `reciclando`. Desligado por padrão.

### Causa do fim e retorno do script

`causa` diz o exit code em palavras, para o painel não precisar conhecer os códigos da imagem. Vai no
`status.json` (`ultima.causa`), no POST do fim e no ping (`{causa}`):

| `causa` | Quando |
|---|---|
| `ok` | exit 0 |
| `sem_trabalho` | loop: exit `WORKER_IDLE_EXIT_CODE` |
| `tempo_esgotado` | 124: SIGTERM no prazo (`WORKER_TIMEOUT`, `WORKER_DEADLINE_ENFORCE`) |
| `morto` | 137: SIGKILL (memória, ou não saiu depois do SIGTERM do prazo) |
| `config_invalida` | 78: `WORKER_ENV_*` inválido (ou o script usou o EX_CONFIG) |
| `ajuda_humana` | `HANDOFF_EXIT_CODE` (69): `exigir_ajuda()` sem ajuda |
| `sinal_N` | 128+N: morto pelo sinal N (ex.: `sinal_11`, falha de segmentação) |
| `parado` | POST do `docker stop` |
| `falha` | qualquer outro |

O `motivo` do POST (`concluido`/`falha`/`parado`) e o `resultado` do status continuam como eram.

**Retorno do script (`WORKER_RESULT_FILE`).** A cada execução o script recebe em `WORKER_RESULT_FILE`
(`/app/tmp/retorno.json`) um caminho onde pode gravar um JSON pequeno (até 64 KB) com o que fez; o arquivo da
execução anterior é apagado antes. Ele vai para o `status.json` (`ultima.retorno`) e para o POST do fim
(`retorno`), com os segredos mascarados:

```python
import json, os
with open(os.environ["WORKER_RESULT_FILE"], "w") as fh:
    json.dump({"processos": 42, "erros": 1}, fh)
```

### Estado do worker (`WORKER_STATUS=1`)

O worker grava `/app/logs/status.json` a cada mudança de fase, com:

- `fase`: `iniciando`, `pronto`, `executando`, `esperando`, `standby`, `reciclando` ou `encerrado`;
- `desde`, a iteração e a execução atual (início, `id` e `prazo`);
- `ultima`: exit code, resultado, `causa`, duração, `id`, `retorno` (o JSON do script, se houver) e `pagina` (o
  `pagina.json` da falha, se houver);
- `contadores`: `ok`, `falha`, `tempo_esgotado` e `sem_trabalho`;
- `proxima_em`;
- `partida`: o tempo de partida de cada serviço ligado (Xvfb, OpenBox, PJeOffice, VNC, preflight).

Para consultar: `docker exec <worker> cat /app/logs/status.json`. O `examples/server/workers.sh status` mostra
uma linha por worker.

### Sem `SCRIPT_URL`

O container executa o comando passado (padrão: `python --version`). Com `WORKER_LOOP=1`
e sem `SCRIPT_URL`, roda o smoke test embutido (`/app/smoke_test.py`) em loop.
O smoke test abre `TARGET_URL` (padrão: página deste projeto no GitHub) com SeleniumBase UC
e **falha** se o browser falhar; `SMOKE_ALLOW_REQUESTS_FALLBACK=1` restaura o comportamento
antigo (aceitar o fallback via `requests`).

---

## Variáveis de ambiente

### Execução

| Variável | Padrão | Descrição |
|---|---|---|
| `SCRIPT_URL` | — | Script Python baixado para `/tmp/` e executado; vazio, ou se o arquivo vier vazio, o log avisa e roda o teste de fumaça |
| `SCRIPT_HIDE_URLS` | `0` | Filtra as URLs de download no ambiente da automação |
| `SCRIPT_CLEANUP` | `0` | Tenta remover o script principal ao fim da execução |
| `SCRIPT_PROTECTION` | `off` | Formato dos scripts baixados (`off`, `minify` ou `compiled`) |
| `SCRIPT_SHA256` | — | Hash esperado do `SCRIPT_URL`; diferente, o script não roda (exit 1, sem nova tentativa) |
| `HELPER_URLS` | — | Scripts auxiliares (separados por vírgula), salvos em `/app/src` |
| `WORKER_MODE` | `pull` | `pull` (baixa e executa) ou `standby` (servidor HTTP em `/app/task_server.py`) |
| `WORKER_LOOP` | `0` | `1` = executa em loop infinito |
| `WORKER_TIMEOUT` | `3600` | Timeout por iteração/tarefa (segundos, ou `90s`, `30m`, `2h`); valor inválido volta ao padrão, com aviso |
| `WORKER_KILL_AFTER` | `30` | Loop: segundos entre o SIGTERM do timeout e o SIGKILL, para o script que não para sozinho |
| `WORKER_DEADLINE_SECS` | — | Execução única/comando direto: prazo do script, contado da partida do container (ex.: o timeout do orquestrador). Vira `WORKER_EXEC_DEADLINE` |
| `WORKER_DEADLINE_ENFORCE` | `0` | Execução única: `1` = a imagem manda o SIGTERM no prazo (`WORKER_DEADLINE_SECS`) e o SIGKILL `WORKER_KILL_AFTER` s depois (exit 124/137) |
| `WORKER_RESULT_FILE` | `/app/tmp/retorno.json` | Onde o script grava o JSON de retorno (vai no `status.json` e no POST) |
| `WORKER_ENV_JSON` / `WORKER_ENV_FILE` | — (desligado) | Variáveis por JSON (ou base64), lidas antes de tudo; inválido = exit 78 |
| `WORKER_ENV_URL` / `WORKER_ENV_URL_FILE` / `WORKER_ENV_TIMEOUT` | — / — / `20` | JSON de variáveis baixado na partida (depois do relay); falha = exit 78 |
| `WORKER_ENV_REFRESH` | `0` | Loop: `1` baixa a `WORKER_ENV_URL` de novo antes de cada iteração (falha = iteração pulada com 78) |
| `WORKER_ENV_MODE` | `preencher` | `preencher`: só o que não veio no `docker run`; `substituir`: o JSON vence (`null` apaga) |
| `WORKER_MASK_VARS` | — | Nomes de variáveis (vírgula) cujos valores viram `***` no POST e no `status.json`, além das com nome de segredo |
| `WORKER_STOP_GRACE` | `0` | `docker stop`: segundos que o script tem para terminar (recebe SIGTERM) antes de os serviços caírem; `0` = como sempre |
| `WORKER_STOP_EXIT_CODE` | — (`0`) | Exit code do container parado por sinal (`docker stop`), ex.: `143` |
| `WORKER_MAX_ITERATIONS` / `WORKER_MAX_UPTIME` | `0` / `0` | Loop: sai com exit 0 depois de N iterações / desse tempo (s, `12h`, `2d`), para o restart subir um container novo; `0` = nunca |
| `WORKER_MAX_FAILURES` | `0` | Loop: depois de N falhas **seguidas** sai com exit 1, para o restart subir um container limpo; `0` = nunca |
| `WORKER_RESTART_DELAY` | `120` | Pausa entre iterações (segundos, ou `90s`, `5m`); valor inválido volta ao padrão, com aviso |
| `WORKER_IDLE_EXIT_CODE` / `WORKER_IDLE_MAX_DELAY` | — / `1800` | Loop: exit code que o script usa para "nada a fazer"; a espera dobra a cada rodada vazia até o máximo (s) |
| `WORKER_STATUS` | `0` | `1` grava `/app/logs/status.json` (fase, contadores, última execução, partida dos serviços) |
| `LOG_POST_URL` / `LOG_POST_URL_FILE` | — (desligado) | POST com o fim do log, exit code e duração quando o container termina |
| `LOG_POST_LINES` / `LOG_POST_FULL` / `LOG_POST_TIMEOUT` | `100` / `0` / `8` | Linhas no corpo / `1` anexa o log inteiro (`worker.txt`) / tempo máximo do envio (s) |
| `PING_URL` / `PING_URL_FILE` | — (desligado) | Ping antes (`/start`) e depois (`/<exit code>`) de cada execução (healthchecks.io, Uptime Kuma...) |
| `SCREENSHOT_ON_FAIL` / `SCREENSHOT_INTERVAL` / `SCREENSHOT_KEEP` | `0` / `10` / `20` | `1` guarda telas do Xvfb quando o script falha em `/app/logs/falhas/` / intervalo (s) / falhas mantidas |
| `PAGE_ON_FAIL` | `1` | Página da falha em texto (seletores, mensagens, erro) em `/app/logs/falhas/<data>/pagina.json` e no resultado do standby; `0` desliga |
| `HANDOFF_URL` / `HANDOFF_URL_FILE` | — (desligado) | Ajuda humana pelo noVNC: aviso (POST JSON) quando o script chama `pedir_ajuda()` e com o desfecho |
| `HANDOFF_VNC_URL` / `HANDOFF_TIMEOUT` / `HANDOFF_EXIT_CODE` | — / `600` / `69` | Link do noVNC no aviso / prazo (s) / exit code do `exigir_ajuda()` sem ajuda |
| `HANDOFF_DISPLAY` / `HANDOFF_DONE_FILE` | display da partida / `/app/tmp/ajuda-concluida` | Onde aparece a janela "Concluí" / arquivo que conclui o pedido (`docker exec ... touch`) |
| `WORKER_CLEANUP` | `1` | Loop: depois de cada iteração fecha Chrome/Firefox/drivers que o script deixou abertos e apaga os perfis temporários deles; `0` mantém |
| `PREFLIGHT_ON_START` / `PREFLIGHT_ARGS` | `0` / — | `1` roda o `preflight.py` ao subir e para o container (exit 1) se falhar; `PREFLIGHT_ARGS` passa opções a ele |
| `PREFLIGHT_URLS` | — | Sistemas que o preflight confere sem browser (DNS, TLS, HTTP), separados por vírgula ou espaço; só avisos |
| `RESOURCE_SUMMARY` | `1` | Resumo de CPU/memória (média, p95, pico) ao fim de cada execução; `0` desliga |
| `RESOURCE_SAMPLE_SECS` / `RESOURCE_LOG` | `1` / `/app/logs/resources.jsonl` | Intervalo das amostras (s) / onde gravar os resumos (`""` não grava) |
| `RESOURCE_PROCESSES` | `1` | Divisão do resumo por processo (Chrome, PJeOffice, Xvfb, script...); `0` desliga |
| `TASK_SERVER_PORT` | `8080` | Porta do modo standby |
| `TASK_AUTH_TOKEN` | — | Token Bearer do modo standby |
| `A1_PFX_URL` / `A1_PFX_PATH` | — | Certificado A1 (`.pfx`) por URL ou arquivo montado; usado por `a1cert.load_from_env()` |
| `A1_PFX_PASSWORD` / `A1_PFX_PASSWORD_FILE` | — | Senha do A1 (o arquivo, via Docker secret, tem prioridade e não aparece no `docker inspect`) |
| `EGRESS_PROXY_URL` / `EGRESS_PROXY_URL_FILE` | — (desligado) | Relay de saída: todo o tráfego sai pela internet do cliente ([guia](docs/EGRESS_RELAY.md)) |
| `EGRESS_REQUIRED` / `EGRESS_EXPECTED_IP` / `EGRESS_BYPASS` | `1` / — / — | Parar se o relay falhar / IP esperado na saída / destinos que saem direto |
| `CHROME_PROFILE_URL` | — | `.zip` de profile do Chrome; baixado no boot para `/usr/local/share/<nome>.zip`, caminho exportado em `CHROME_PROFILE_ZIP_PATH` |

### Display e serviços

| Variável | Padrão | Descrição |
|---|---|---|
| `USE_XVFB` | `0` | Display virtual (`DISPLAY=:99`) |
| `USE_OPENBOX` | `0` | Window manager (requer Xvfb) — necessário para diálogos de certificado |
| `USE_PJEOFFICE` | `0` | Inicia o PJeOffice Pro no boot |
| `USE_VNC` / `VNC_PORT` | `0` / `5900` | Servidor VNC (requer Xvfb); sem senha, a menos que `VNC_PASSWORD_FILE`/`VNC_PASSWORD` esteja definido |
| `VNC_PASSWORD_FILE` / `VNC_PASSWORD` | — | Senha do VNC/noVNC (o arquivo é preferível; só os 8 primeiros caracteres contam) |
| `VNC_VIEW_ONLY` | `0` | `1` = VNC/noVNC só para assistir (sem mouse/teclado) |
| `USE_NOVNC` / `NOVNC_PORT` | `0` / `6080` | VNC pelo navegador (requer VNC) |
| `SCREEN_WIDTH` × `SCREEN_HEIGHT` | `1600` × `900` | Resolução do Xvfb |
| `USE_SCREEN_RECORDING` | `0` | Grava a tela com FFmpeg (exige imagem com `ENABLE_FFMPEG=1`) |
| `RECORDING_DIR` / `RECORDING_FILENAME` | `/app/recordings` / `recording_<data>.mp4` | Pasta e nome da gravação |
| `PJEOFFICE_WAIT` | `20` | Segundos, no máximo, que o worker espera o PJeOffice responder em `127.0.0.1:8800` antes do primeiro script (depois só avisa); `0` não espera |
| `PJEOFFICE_EXECUTABLE` | `/opt/pjeoffice/pjeoffice-pro.sh` | Executável do PJeOffice |
| `PJEOFFICE_JAVA_XMX` | — (o launcher usa `2048m`) | Teto de memória (heap) do Java do PJeOffice, ex.: `512m`; o preflight avisa quando o teto deixa menos de 1 GB para o Chrome |
| `LOG_MAX_MB` | `0` (desligado) | Arquivos de `/app/logs` maiores que isso (MB) são rodados (`.1`) |
| `PJEOFFICE_CONFIG_DIR` / `PJEOFFICE_CONFIG_FILE` | `/app/.pjeoffice-pro` / `<pasta>/pjeoffice-pro.config` | Configuração do PJeOffice |
| `FIREFOX_PROFILE_DIR` | `/root/.mozilla/firefox/selenium.default-release` | Profile do Firefox com NSS |

---

## Release, tags e rollback

Um push na `main` que muda `Dockerfile.trixie`, `requirements.txt` ou `image/` dispara o
release: **build → `scripts/test-image.sh` na mesma imagem → push**. Se algum teste falhar,
nada é publicado e a `:latest` atual continua valendo. Um build noturno sem cache avisa
antes quando Debian/PyPI quebrarem algo.

Cada release publica três tags por arquitetura (amd64 e arm64, cada uma testada no seu runner nativo;
uma falha no arm64 não segura o amd64):

| Tag (amd64) | Tag (arm64) | Uso |
|---|---|---|
| `latest` | `latest-arm64` | produção |
| `sha-<7 chars>` | `sha-<7 chars>-arm64` | imagem de um commit específico |
| `YYYYMMDD-HHMMSS` | `YYYYMMDD-HHMMSS-arm64` | imagem de um momento específico (rollback) |

Cada release também cria um [GitHub Release](https://github.com/nailtongomes/rpa-worker-selenium/releases)
com o digest publicado, os PRs incluídos, o que mudou dentro da imagem (versões de
browsers/drivers/pip) e os **comandos de rollback** para a versão anterior.

Vulnerabilidades: uma rotina diária ([`security.yml`](.github/workflows/security.yml)) confere a `:latest` e a
`:latest-arm64` na base [OSV](https://osv.dev) (pacotes Debian e Python), abre um PR com as versões corrigidas
(`requirements.txt` e `ARG SECURITY_REFRESH`, que reconstrói com `apt-get upgrade`) e uma issue quando precisa de
uma pessoa. Só avisos HIGH/CRITICAL contam, e pacotes que os scripts antigos precisam ficam congelados
([`scripts/vuln-policy.json`](scripts/vuln-policy.json)); o PR só deve ser mesclado com o CI verde, que inclui o
cenário de compatibilidade dos scripts. Dependência comprometida (pacote malicioso) reprova o CI e o release. Detalhes em
[docs/VULNERABILITIES.md](docs/VULNERABILITIES.md).

Rollback: troque `:latest` pela tag anterior no seu compose/Kestra
(`docker pull ghcr.io/nailtongomes/rpa-worker-selenium:<tag>`), ou aponte a `:latest` de volta
para todos com `docker buildx imagetools create -t ...:latest ...:sha-<anterior>`. O GHCR guarda
só as 5 versões mais recentes de cada arquitetura.

---

## Estrutura do repositório

```
Dockerfile.trixie        # a imagem de produção
requirements.txt         # pacotes Python da imagem
image/
  app/                   # tudo que vai para /app dentro da imagem
    entrypoint.sh        #   orquestra Xvfb/OpenBox/PJeOffice/VNC e executa SCRIPT_URL
    preflight.py         #   "o worker está pronto?" (browsers + A1 + relay num JSON)
    pjeoffice_check.py   #   o PJeOffice assina? (botão "Testar" da página local dele)
    resource_usage.py    #   CPU/memória de cada execução (média, p95, pico) e relatório
    image_info.py        #   qual imagem é esta (revisão, arquitetura, browsers)
    worker_events.py     #   status.json, ping, telas da falha e log no fim do container
    page_summary.py ...  #   página da falha em texto (hooks/) e resultado das tarefas do standby (run_records.py)
    GUIA_SCRIPTS.md      #   guia curto para quem escreve scripts (vira o llms.txt do site)
    handoff.py           #   ajuda humana pelo noVNC (2FA, captcha): aviso, botão "Concluí", prazo
    a1cert.py ...        #   certificado A1 (a1_check.py) e relay de saída (egress_*.py)
    script_downloader.py #   download de SCRIPT_URL e HELPER_URLS
    task_server.py       #   modo standby (HTTP)
    smoke_test.py ...    #   smoke tests usados no CI e como fallback
    src/                 #   helpers de exemplo (/app/src)
  icp-brasil/            # raízes + ACs oficiais da ICP-Brasil (ITI) -> /opt/icp-brasil
  patch_chromedriver.py  # usado só durante o build (montado, não entra na imagem)
legacy/                 # Dockerfiles anteriores (antes da imagem enxuta; base debian:trixie completa), fora do release
recipes/                 # receitas plug and play (shutup-and-run, Docker local, internet do cliente, servidor ARM)
tests/
  unit/                  # testes rápidos no host (sem Docker)
  image/                 # testes que rodam DENTRO da imagem
examples/
  server/                # N workers em um servidor: docker-compose (4 workers) e workers.sh
  compose/               # docker-compose de worker, standby, debug e Caddy
  scripts/               # scripts Python de exemplo
docs/                    # guias (worker, certificados A1/CA, VNC, testes) e baseline da imagem
scripts/                 # test-image.sh (portão), try-script.py (roda um script e devolve um JSON), run-recipe.py, image-snapshot.sh, release-notes.sh, update-icp-brasil.py, build-site.py, vuln-scan.py/vuln-fix.py
.github/workflows/       # ci.yml (PR), build-push-ghcr.yml (release com testes), nightly.yml, security.yml (vulnerabilidades), pages.yml
```

Só o que está em `image/` e o `requirements.txt` entram no contexto de build
(o [`.dockerignore`](.dockerignore) é uma allowlist).

---

## Desenvolvimento

### Testes unitários (segundos, sem Docker)

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest
```

### Build local igual ao de produção

```bash
docker build -f Dockerfile.trixie \
  --build-arg BUILD_PJEOFFICE=1 --build-arg ENABLE_PDF_TOOLS=1 \
  --build-arg ENABLE_VNC=1 --build-arg ENABLE_NOVNC=1 \
  -t rpa-worker:local .
```

### Portão de qualidade da imagem

O mesmo script roda no CI de todo PR, antes de todo release e toda noite:

```bash
scripts/test-image.sh rpa-worker:local                     # completo
RUN_ONLINE_TESTS=0 scripts/test-image.sh rpa-worker:local  # sem internet
```

Ele valida o contrato da imagem, todos os browsers (local e na página do projeto no
GitHub), certificado A1 (ICP de teste), relay de saída, Xvfb/OpenBox/PJeOffice/VNC/noVNC, worker em loop, execução única, propagação de
erro e modo standby. Veja [`docs/TESTING.md`](docs/TESTING.md).

### Comparar a imagem antes/depois de uma mudança

```bash
scripts/image-snapshot.sh ghcr.io/nailtongomes/rpa-worker-selenium:latest snapshots/latest
scripts/image-snapshot.sh rpa-worker:local snapshots/local
diff -ru snapshots/latest snapshots/local
```

Mais detalhes em [`docs/TESTING.md`](docs/TESTING.md).

---

## Documentação

- [Guia rápido de scripts](image/app/GUIA_SCRIPTS.md) — uma página para quem escreve scripts (gente ou agente de IA): contrato, esqueleto, armadilhas; também em [llms.txt](https://nailtongomes.github.io/rpa-worker-selenium/llms.txt)
- [recipes/](recipes/README.md) — receitas plug and play (PC com shutup-and-run, Docker local, internet do cliente, servidor ARM)
- [docs/WORKER.md](docs/WORKER.md) — worker em loop e modo standby
- [docs/EGRESS_RELAY.md](docs/EGRESS_RELAY.md) — relay de saída (internet do cliente): variáveis, requisitos do relay e rotina de teste
- [docs/A1_CERTIFICATE_GUIDE.md](docs/A1_CERTIFICATE_GUIDE.md) — certificado A1: `a1cert`, `.p7s`, PAdES, `a1_check.py` e problemas conhecidos
- [docs/GOVBR.md](docs/GOVBR.md) — login gov.br por certificado A1 ou por CPF + senha (código pelo noVNC), com script modelo
- [docs/CA_RUNTIME_MANAGEMENT.md](docs/CA_RUNTIME_MANAGEMENT.md) — CAs em tempo de execução
- [docs/VNC_QUICKSTART.md](docs/VNC_QUICKSTART.md) — debug visual com VNC/noVNC
- [docs/VNC_CADDY_PROXY.md](docs/VNC_CADDY_PROXY.md) — VNC atrás de proxy reverso
- [docs/FULL_SMOKE_TEST.md](docs/FULL_SMOKE_TEST.md) — smoke test completo
- [docs/TESTING.md](docs/TESTING.md) — estratégia de testes
- [docs/DOWNLOADS.md](docs/DOWNLOADS.md) — downloads no modo anônimo (`uc` + `incognito`): o problema, o contorno e quando reaplicar
- [docs/VULNERABILITIES.md](docs/VULNERABILITIES.md) — rotina de vulnerabilidades: scan diário (OSV), PR de correção, dependência comprometida bloqueia o release
- [docs/CHROMEDRIVER_STABILITY.md](docs/CHROMEDRIVER_STABILITY.md) — `Connection refused` no ChromeDriver: investigação, causa (SeleniumBase 4.58 no UC), testes de estabilidade e versões fixas
- [AGENTS.md](AGENTS.md) — guia para agentes de IA trabalhando neste repositório

## Licença

[MIT](LICENSE)
