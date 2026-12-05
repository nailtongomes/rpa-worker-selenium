# Vulnerabilidades e dependências comprometidas

A imagem leva ~270 pacotes fonte do Debian e ~150 pacotes Python. Eles recebem avisos de segurança o tempo
todo, e de vez em quando um pacote é **comprometido** (uma versão publicada com malware, como aconteceu com o
`num2words` no PyPI em 2025). Esta rotina confere a imagem publicada todo dia, tenta corrigir sozinha num PR e
impede que uma imagem com dependência comprometida seja publicada.

## O que roda e quando

| Onde | Quando | O que faz |
|---|---|---|
| [`security.yml`](../.github/workflows/security.yml) | todo dia 06:43 (Brasília) e manual | confere `:latest` e `:latest-arm64`; abre/atualiza o PR de correção; issue quando precisa de uma pessoa; vermelho se houver dependência comprometida |
| `ci.yml` (todo PR) | depois do portão | **reprova** o PR se a imagem tiver dependência comprometida; o resto vai para o resumo |
| `build-push-ghcr.yml` (release) | depois do portão, antes do push | **não publica** imagem com dependência comprometida |

## Como a imagem é conferida (`scripts/vuln-scan.py`)

Sem scanner de terceiros: o inventário sai da própria imagem e a consulta vai direto à base pública
[OSV](https://osv.dev) (avisos do Debian, do GitHub, da PyPA e a lista de pacotes maliciosos da OpenSSF).

1. **Inventário** (`docker run --entrypoint /bin/bash`; nada do entrypoint roda, nada é instalado):
   pacotes Debian pelo pacote fonte (`dpkg-query`), pacotes Python da venv (`pip list`) e o que o apt já tem
   mais novo em `trixie`/`trixie-security` (`apt list --upgradable`).
2. **Consulta** (`/v1/querybatch` + detalhes de cada aviso). No Debian, os detalhes só são buscados para os
   pacotes com versão nova no apt: a maioria dos avisos do Debian não tem correção ("unimportant", "no-dsa").
3. **Classificação:**
   - ⛔ **comprometido:** aviso de pacote malicioso (`MAL-...`, também quando ele aparece só como alias de um
     `GHSA-...`) na versão instalada;
   - **corrigível:** Python com versão corrigida publicada; Debian com a versão corrigida já disponível no apt;
   - **sem correção:** o resto (no Debian, só a contagem).

Fora da cobertura: Chrome, Firefox, drivers e o JRE do PJeOffice. São binários com versão fixa no
`Dockerfile.trixie`, atualizados à mão.

Exit code: 0 nada a reprovar, 1 condição de `--fail-on` encontrada, 2 erro de uso ou inventário, 3 OSV fora
do ar. No CI e no release, `--allow-unavailable` transforma o 3 em aviso: uma queda do OSV não segura um
release, e a rotina diária confere de novo.

## Como a correção é tentada (`scripts/vuln-fix.py`)

O bot só edita dois arquivos e nunca publica nem faz merge:

| Achado | Correção |
|---|---|
| Python com pin `==velha` | `==corrigida` |
| Python com piso ou sem versão (`>=`, nada) | piso `>=corrigida` (os outros limites ficam) |
| Python indireto (não está no `requirements.txt`) | piso na seção `# Security floors` no fim do arquivo |
| Python comprometido em versões específicas | `!=versão` para cada versão afetada |
| Debian com correção no apt | novo valor em `ARG SECURITY_REFRESH` |

Qualquer correção troca o valor de `ARG SECURITY_REFRESH` no `Dockerfile.trixie` (um resumo do conjunto de
correções). O valor novo invalida o cache do runtime a partir do primeiro `apt-get` (que faz `apt-get upgrade`)
e o `pip install` roda de novo: o build do CI e do release pega as versões corrigidas. O mesmo conjunto de
correções gera o mesmo valor, então o PR não é recriado todo dia à toa.

O PR sai da branch `security/auto-fix`. Como PRs abertos pelo `GITHUB_TOKEN` não disparam workflows, a rotina
dispara o `ci.yml` nessa branch: o build e o portão nas duas arquiteturas aparecem no PR. **O merge é humano**;
depois dele, o release de sempre publica. Quando a imagem publicada não tem mais o que o PR corrigia, a rotina
fecha o PR.

### O que fica para uma pessoa (issue "🛡️ Vulnerabilidades na imagem: ação necessária")

- versão corrigida acima de um teto do `requirements.txt` (ex.: `cryptography>=44,<47` e correção na 50);
- pin que não é a versão que roda (outro pacote instala por cima, como o `psutil==6.1.0`);
- SeleniumBase: o pin só sobe depois do canário do nightly;
- aviso sem versão corrigida (ex.: `PyPDF2`, descontinuado: o caminho é migrar para o `pypdf`);
- pacote malicioso em todas as versões (typosquat): remover da imagem;
- OSV fora do ar, ou PR que o `GITHUB_TOKEN` não conseguiu abrir.

A issue é atualizada a cada run e fechada quando não houver mais nada a fazer.

## Dependência comprometida: o que fazer

1. O workflow fica vermelho (o GitHub manda e-mail) e a issue lista o pacote, a versão e os avisos.
2. Imagens novas já não saem: CI e release reprovam.
3. Se a correção automática (`!=versão`) couber, o PR já está aberto: confira o CI e faça o merge.
4. Para a imagem em produção, volte para um release anterior que não tenha a versão afetada (comandos de
   rollback nas notas de cada [GitHub Release](https://github.com/nailtongomes/rpa-worker-selenium/releases)).
   Trate como incidente: o código malicioso pode ter rodado nos workers.

## Configuração do repositório

Para a rotina abrir o PR, o repositório precisa permitir:
**Settings → Actions → General → Workflow permissions → "Allow GitHub Actions to create and approve pull
requests"**. Sem isso, a correção fica na branch `security/auto-fix` e a issue traz o link para abrir o PR à mão.

## Rodar localmente

```bash
# imagem local ou publicada (precisa de Docker e acesso a api.osv.dev)
scripts/vuln-scan.py --image ghcr.io/nailtongomes/rpa-worker-selenium:latest --fail-on none \
  --json /tmp/vuln.json --markdown -

# o que a correção mudaria (edita requirements.txt e Dockerfile.trixie na sua cópia)
scripts/vuln-fix.py --scan /tmp/vuln.json --pr-body /tmp/pr.md --issue-body /tmp/issue.md
git diff
```
