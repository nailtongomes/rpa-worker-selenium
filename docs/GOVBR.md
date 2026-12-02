# Login gov.br na imagem

Muitos sistemas administrativos (e alguns judiciais) mandam para o login único do gov.br
(`sso.acesso.gov.br`). A imagem atende os dois caminhos que uma automação costuma usar:

| Caminho | Quando usar | O que a imagem faz |
|---|---|---|
| **Certificado digital A1** | Conta do titular do certificado (CPF ou CNPJ) | Importa o A1 no Chrome/Firefox e escolhe o certificado sozinha, sem diálogo (`a1cert`) |
| **CPF + senha** | Sem certificado | O script digita; o código da verificação em duas etapas (app gov.br) ou um captcha é resolvido por uma pessoa pelo noVNC (`handoff.py`) |

Exemplo completo dos dois: [`examples/scripts/example_govbr_login.py`](../examples/scripts/example_govbr_login.py).

## Com certificado A1

```python
import a1cert

cert = a1cert.load_from_env()  # A1_PFX_URL/A1_PFX_PATH + A1_PFX_PASSWORD_FILE
# Seleção automática só no login gov.br e no serviço que você vai usar
a1cert.install_chrome(cert, [*a1cert.GOVBR_URL_PATTERNS, "https://servico.example.com"])
try:
    ...  # Driver(uc=True) / SB(uc=True): na página do gov.br, clique em "Seu certificado digital"
finally:
    a1cert.uninstall(cert)
```

- `a1cert.GOVBR_URL_PATTERNS` = `("[*.]acesso.gov.br",)`: cobre `sso.acesso.gov.br` e
  `certificado.sso.acesso.gov.br`, onde o certificado é pedido. Prefira essa lista a `"*"`: o
  certificado só é oferecido onde precisa.
- Antes de usar um certificado novo em produção: `python /app/a1_check.py` no servidor (senha, cadeia
  ICP-Brasil, validade, Chrome/Firefox com mTLS). Guia completo: [A1_CERTIFICATE_GUIDE](A1_CERTIFICATE_GUIDE.md).
- Alguns serviços exigem conta nível prata ou ouro; validar a conta com o certificado ICP-Brasil é uma das
  formas de chegar ao ouro (isso se faz uma vez, na conta, não na automação).

## Com CPF + senha (e o código pelo noVNC)

```python
from handoff import pedir_ajuda

driver.type("#accountId", cpf)          # confira os seletores: a página muda de tempos em tempos
driver.click("#enter-account-id")
driver.type("#password", senha)         # senha lida de arquivo (GOVBR_SENHA_FILE), nunca impressa
driver.click("#submit-button")
if not logado(driver):
    pedir_ajuda("código da verificação em duas etapas do gov.br", concluido=lambda: logado(driver))
```

- Precisa de `USE_XVFB=1` + `USE_NOVNC=1` e `HANDOFF_URL` (o aviso vai para Slack, Google Chat, n8n...).
  O browser tem de estar no display do noVNC: `Driver(uc=True)` ou `SB(uc=True, headed=True)`.
  Detalhes em [Ajuda humana pelo noVNC](../README.md#ajuda-humana-pelo-novnc-handoff_url).
- Passe a senha por arquivo (volume `:ro` ou Docker secret). Nome com `SENHA`/`PASSWORD` também é mascarado
  no POST do log e no `status.json`; para outros nomes, use `WORKER_MASK_VARS`.
- No loop, deixe folga no `WORKER_TIMEOUT` para a pessoa responder (`HANDOFF_TIMEOUT`, padrão 600 s).

## Antes de rodar: o gov.br responde daqui?

```bash
docker run --rm -e PREFLIGHT_URLS="https://sso.acesso.gov.br https://servico.example.com" \
  ghcr.io/nailtongomes/rpa-worker-selenium:latest python /app/preflight.py --browsers none
```

Mostra DNS, conexão, TLS (quem emitiu o certificado do site e se ele é da ICP-Brasil) e a resposta HTTP
de cada URL, pelo relay de saída quando houver. Só avisa, nunca reprova o worker.

## Problemas comuns

| Sintoma | Causa provável |
|---|---|
| O diálogo de escolha do certificado aparece | O padrão de URL não cobre a página (use `a1cert.GOVBR_URL_PATTERNS`) ou o script abriu o Chrome antes do `install_chrome` |
| "Certificado inválido" / não aparece nenhum | Senha errada, `.pfx` sem a chave privada ou certificado vencido: `python /app/a1_check.py` diz qual |
| Volta para o login depois de entrar | Modo anônimo apagando a sessão entre abas, ou relógio errado (o preflight confere o relógio) |
| Captcha toda vez | Saída por IP de data center; o [relay de saída](EGRESS_RELAY.md) sai pela internet do cliente |

O gov.br não entra no CI deste projeto (exige certificado e conta reais). O que o portão de qualidade
confere é a parte da imagem: o A1 de uma ICP de teste no Chrome, UC e Firefox com mTLS, a policy de
seleção automática e a ajuda humana.
