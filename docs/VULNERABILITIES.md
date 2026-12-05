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

## O que conta: a política (`scripts/vuln-policy.json`)

A imagem tem centenas de avisos sem importância prática. A rotina só age no que é sério e respeita as versões que
os scripts antigos precisam:

| Campo | Hoje | Efeito |
|---|---|---|
| `min_severity` | `HIGH` | só avisos HIGH/CRITICAL (classificação do GitHub; senão a nota CVSS 3; senão a urgência do Debian) mudam algo ou abrem issue. No Debian, um DSA (aviso de segurança do Debian) também conta. O resto só aparece no resumo do run |
| `hold` | `pandas`, `PyPDF2` | a rotina nunca muda o pacote: aviso sério nele vai para a issue, com o motivo |
| `raise_ceiling` | `cryptography` | o teto (`<47`) pode subir para a próxima major da versão corrigida (`>=50.0.0,<51`); o CI do PR diz se isso gera conflito |
| `accept` | vazio | `{"id": "GHSA-...", "until": "AAAA-MM-DD", "reason": "..."}`: aviso aceito até a data (vale o id ou um alias, como o CVE); vencido, volta a cobrar na issue |

Dependência comprometida ignora `min_severity` e `accept`: sempre reprova o CI e o release.

Um aviso sem versão corrigida, mas com "última versão afetada" (ex.: o `PYSEC-2025-183` do PyJWT, contestado pelo
mantenedor, afetado até a 2.10.1), é resolvido por qualquer versão acima dela.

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

- pacote congelado (`hold`) com aviso sério;
- versão corrigida acima de um teto do `requirements.txt` que não está em `raise_ceiling`;
- pin que não é a versão que roda (outro pacote instala por cima, como o `psutil==6.1.0`);
- SeleniumBase: o pin só sobe depois do canário do nightly;
- aviso sério sem versão corrigida;
- aceite (`accept`) vencido;
- pacote malicioso em todas as versões (typosquat): remover da imagem;
- OSV fora do ar, ou PR que o `GITHUB_TOKEN` não conseguiu abrir.

A issue é atualizada a cada run e fechada quando não houver mais nada a fazer.

## Quando a versão segura quebra os scripts

O PR da rotina só deve ser mesclado com o CI verde. O CI roda o portão inteiro, inclusive o cenário
**compatibilidade dos scripts** (`tests/image/test_python_compat.py` e o que você puser em
`tests/image/compat/`), que repete as chamadas dos scripts de produção nas bibliotecas da imagem. Quanto mais
fiel ao que os scripts fazem, mais cedo uma quebra aparece no PR em vez de em produção.

Se o PR ficar vermelho, ou se você souber que a versão nova quebra um script:

1. **Não faça o merge.** A `:latest` continua como está.
2. **Corrija na imagem sem mudar a API**, quando a quebra for um bug da biblioteca e não da versão nova em si
   (exemplo real: o openssl 3.5.10 do Debian, que corrige avisos HIGH, quebra a detecção de versão do `oscrypto`
   1.3.0, o último do PyPI; o portão pegou no PR e no nightly antes de publicar, e a regex de versão do oscrypto é
   corrigida no build por `image/patch_oscrypto.py`, a mesma correção que o repositório do oscrypto já tem).
3. **Congele o pacote** (`hold`) e **aceite o aviso com prazo** (`accept`), com o motivo: a issue para de cobrar e
   volta quando o prazo vencer. Use o prazo para adaptar os scripts.
4. **Reduza a exposição** enquanto o aviso estiver aceito: muitos avisos só valem para entrada não confiável
   (PDF, planilha ou token vindo de fora) ou para uma função específica; confira no aviso se os scripts usam
   esse caminho.
5. **Imagem congelada para scripts legados:** se só alguns scripts precisam da versão antiga, eles podem rodar
   numa tag fixa enquanto os demais seguem a `:latest`. O cleanup do GHCR não apaga tags `deploy-*`:
   ```bash
   docker buildx imagetools create -t ghcr.io/nailtongomes/rpa-worker-selenium:deploy-legado \
     ghcr.io/nailtongomes/rpa-worker-selenium:sha-<versão-que-funciona>
   ```
   Essa tag não recebe mais correção nenhuma: use pelo menor tempo possível.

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
