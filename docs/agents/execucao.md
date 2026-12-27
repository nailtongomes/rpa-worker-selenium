# Entrypoint, loop, standby e observabilidade

Regras para quem altera esta parte do repositório. O contrato da imagem e a validação obrigatória estão no
[AGENTS.md](../../AGENTS.md).

**Mexer no entrypoint:** mantenha `set -e`, funções pequenas e o padrão de log
`$(log_timestamp) <emoji> mensagem`. Serviços que dependem de outro (OpenBox → Xvfb,
noVNC → VNC) devem checar a dependência e pular com aviso, não falhar. Só o Xvfb é obrigatório: serviço de apoio novo
entra por `optional_service`. Espera é por prontidão (`openbox_ready`, `port_open`, `wait_pjeoffice`), nunca `sleep` fixo.

**Valores inválidos (`check_env_values`):** duração inválida volta ao padrão com aviso (`sleep 2min` falhava na hora e o
loop rodava sem pausa). Flag diferente de 0/1 continua desligada e só ganha aviso: não passe a aceitar `true`, porque
quem usa assim hoje roda com o recurso desligado. `WORKER_MAX_FAILURES` conta só falhas seguidas ("sem trabalho" não é
falha) e sai com 1.

**Tela que morre no loop (`ensure_display`):** antes de cada iteração; só age se foi este entrypoint que abriu o Xvfb
(`XVFB_OURS`) e refaz tudo o que depende dele. A senha do VNC fica em `VNC_PASSWORD_KEPT`, nunca exportada: o VNC não
pode voltar sem senha.

**Download do script:** `script_downloader.py` sai com 5 quando o endereço responde sem o script (401/403/404/410 ou uma
página HTML; o entrypoint desiste na 3ª vez) e com 6 quando o arquivo vem vazio. Script vazio **não é erro** (decisão
do mantenedor): avisa e roda o teste de fumaça. No standby, vazio só gera aviso e o download tem 3 tentativas curtas.

**Loop (`WORKER_LOOP=1`):** a iteração roda em `timeout --kill-after` num `bash -c 'trap : TERM; ...'`.
O `trap` faz o bash esperar o script depois do SIGTERM; sem ele o `timeout` voltaria na hora e um script
que ignora o SIGTERM continuaria rodando. Depois de cada iteração, `cleanup_iteration` fecha só browsers e
drivers, reconhecidos pelo executável (`/opt/chrome`, `/opt/firefox`, chromedriver, uc_driver,
geckodriver). Serviços (Xvfb, OpenBox, PJeOffice, VNC, relay) nunca entram nessa lista. Os perfis temporários mudam de
nome com a versão do Chrome (já foram `.org.chromium...`, hoje sem o ponto): ao subir o Chrome, o cenário `loop_cleanup`
do portão confere com browsers de verdade.
`PREFLIGHT_ON_START=1` roda depois dos serviços e antes do primeiro script (e do standby).

**Partida depois de um restart:** `clear_stale_locks` roda antes de qualquer serviço. O `/tmp` sobrevive ao
`docker restart`, e o PID gravado num lock velho costuma ser de outro processo vivo na nova partida (PIDs se
repetem em containers). Por isso a decisão nunca é só "o PID está vivo?": o lock do Xvfb só fica se o dono for
um `Xvfb`, e as travas de perfil só saem se nenhum browser estiver rodando.

**Prazo e parada (`WORKER_EXEC_*`, `WORKER_STOP_*`, `WORKER_MAX_*`):** toda execução exporta
`WORKER_EXEC_STARTED_AT`, `WORKER_EXEC_DEADLINE` (quando vem o SIGTERM), `WORKER_ITERATION` e `WORKER_RUN_ID`
(`export_run_info`; no standby, `task_server.run_info`). Se mudar quando o timeout começa a contar, mude o prazo junto.
`WORKER_STOP_GRACE` (0 = como sempre) faz o `run_child` rodar em segundo plano e o `handle_sigterm` mandar SIGTERM
ao script antes de derrubar qualquer serviço (`script_pids` pula shells, `timeout` e o `resource_usage.py`, que sob o
entrypoint não repassa sinais; browsers ficam para o script fechar). `WORKER_STOP_EXIT_CODE` vazio mantém o exit 0
do `docker stop`. `WORKER_MAX_ITERATIONS`/`WORKER_MAX_UPTIME` só encerram entre iterações, com exit 0.

**Medidor de recursos (`resource_usage.py`):** fica entre o entrypoint/standby e o script. Ele nunca pode
mudar o exit code (sinal vira 128+N, como no shell) nem segurar a saída do script (stdout/stderr herdados).
O comando direto (`docker run imagem <comando>`) continua com `exec`, sem o medidor no meio.
O preflight só avisa sobre o ambiente (shm, disco, memória, CPU, relógio); nada ali reprova o worker,
e a conferência do relógio nunca sai direto quando há relay. A divisão por processo lê a PSS
(`smaps_rollup`, cara) só a cada `PSS_REFRESH_SECS`: o medidor não pode pesar na CPU que ele mede.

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

**Segredos, causa e retorno (`worker_events.py`):** tudo o que sai (POST, `status.json`) passa por `mask` (nomes de
segredo, URLs com token, `<NOME>_FILE`, `WORKER_MASK_VARS`). `causa` é a tradução do exit code; o `motivo` do POST e
o `resultado` do status ficam como eram (painéis dependem deles). `WORKER_RESULT_FILE` é apagado a cada execução
(`export_run_info`, `task_server.clear_result`). `WORKER_DEADLINE_ENFORCE=1` só vale na execução única com
`SCRIPT_URL` e reusa o `timeout --kill-after` + `bash -c 'trap : TERM; ...'` do loop.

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

**Displays:** o worker usa o `:99` (`DISPLAY`), que o VNC mostra. `SB(uc=True)` headful sem `headed=True` abre um
Xvfb próprio (`:1003`, 1440x1056) e põe o browser lá; `Driver(uc=True)` e `SB(..., headed=True)` usam o `:99`. Não
"conserte" isso na imagem sem medir o fingerprint (o tamanho da tela muda). As telas da falha pegam todos os Xvfb
vivos (`worker_events.extra_displays`, pelos sockets em `/tmp/.X11-unix`); o `handoff.py` mostra a janela no display
com que o container começou (`/proc/1/environ`) e avisa se o browser do script está em outro. `pyautogui.screenshot()`
depende do `scrot` e de `XDG_SESSION_TYPE=x11` (o pyscreeze só usa o scrot quando vê X11).

**Ajuda humana (`handoff.py`):** desligada sem `HANDOFF_URL`; nunca levanta exceção por falha de aviso ou de janela e
só sai do script em `exigir_ajuda()`. Mesmas regras do ping: URL fora do log, nada direto com relay configurado e
ainda não ligado. Exit code padrão 69 (não 75, que é o "sem trabalho" usual, nem 124/137 do timeout).

**Downloads no modo anônimo:** com `uc=True` + `incognito=True` o Chrome ignora `Browser.setDownloadBehavior`
(janela "Salvar arquivo" ou download perdido). O contorno fica nos scripts (`Page.setDownloadBehavior`, reaplicado
depois de reconectar e de fechar a aba), não na imagem: decisão do mantenedor. `tests/image/test_downloads.py` confere
o problema e o contorno, lendo o snippet de `docs/DOWNLOADS.md`. Se ficar vermelho, a mensagem diz se o problema
sumiu (atualize o guia e o teste) ou se o contorno quebrou (não publique).

**Resultado da tarefa no standby (`run_records.py`):** um JSON por execução em `/app/logs/runs/`, porque o servidor
sai depois de cada tarefa e o `GET /task/<run_id>` precisa responder depois do restart. `record_end()` roda antes de
qualquer `end_server`; gravar nunca derruba a tarefa, e tudo passa por `worker_events.mask`. O exit code do servidor
continua 0 mesmo quando o script falha (a política de restart depende disso): quem quer saber lê o resultado.

**Página da falha (`page_summary.py`, `hooks/sitecustomize.py`):** ligada por padrão (`PAGE_ON_FAIL=1`).
- O hook só entra no processo do script: `/app/hooks` vai no `PYTHONPATH` em `run_measured` (entrypoint) e
  `page_env` (standby), nunca no ambiente do container. O comando direto não tem hook.
- Ele envolve `WebDriver.quit` (e o `quit` do UC, que não chama o do Selenium) por um finder de import; não importa
  o Selenium sozinho. Tudo ali engole exceção e respeita `BUDGET`: o script nunca espera nem quebra por causa disso.
- No Chrome a leitura vai direto na porta de depuração, só na hora do `quit()`: passar pelo chromedriver esperaria a
  página carregar e fecharia alertas. Nada é ligado durante a execução (o UC não pode deixar rastro).
- Quando há prazo, `page_watch_start` lê a página segundos antes: o SIGTERM do `timeout` derruba o browser junto.
- Valor digitado em campo nunca entra; a página pode ter dado pessoal, então fica em `/app/logs` e fora do POST.
