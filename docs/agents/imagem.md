# Dockerfile, pacotes, browsers e tamanho da imagem

Regras para quem altera esta parte do repositório. O contrato da imagem e a validação obrigatória estão no
[AGENTS.md](../../AGENTS.md).

**Adicionar um arquivo ao `/app` da imagem:** coloque-o em `image/app/`. Nada fora de
`image/` chega à imagem. Se for executável, marque no git (`git update-index --chmod=+x`).

**Adicionar um pacote Python:** edite `requirements.txt`. O SeleniumBase é instalado logo depois, num segundo `pip install`
da mesma camada, na versão fixa de `ARG SELENIUMBASE_VERSION` (ele fixa o Selenium; num pip só daria conflito com
`psutil==6.1.0`). Ele pode passar por cima
de pins do `requirements.txt` (hoje: `psutil==6.1.0` → roda 7.2.2). Pacotes
instalados em camadas posteriores, como o `websockify` do noVNC, também podem fazer isso
(hoje: `cryptography<47` → roda 50.0.2).

**Atualizar o SeleniumBase:** só depois do canário do nightly (`seleniumbase-canary`, que constrói com
`SELENIUMBASE_VERSION=latest` e roda o `browser_stability.py`; só roda quando há versão nova) passar com a versão nova; então troque o ARG num PR.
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

**PJeOffice:** o launcher original (`/opt/pjeoffice/pjeoffice-pro.sh`) nunca é alterado. `PJEOFFICE_JAVA_XMX`
roda uma cópia ao lado dele (`.pjeoffice-xmx.sh`, que acha o jar pelo próprio diretório) com só o `-Xmx`
trocado. O `JAVA_TOOL_OPTIONS` não serve para isso: a opção da linha de comando vence.
