# Certificado A1, ICP-Brasil, relay e URLs no log

Regras para quem altera esta parte do repositório. O contrato da imagem e a validação obrigatória estão no
[AGENTS.md](../../AGENTS.md).

**Mexer no certificado A1:** a API pública é `image/app/a1cert.py` (scripts de produção importam).
Mantenha as assinaturas das funções e a regra de nunca expor a senha (log, argv, repr). Qualquer
mudança precisa passar em `tests/image/test_a1_certificate.py` (Chrome, UC e Firefox com mTLS).
O teste do PJeOffice (`pjeoffice_check.py`) digita a senha só pela entrada padrão do xdotool e devolve a
configuração do PJeOffice como estava.

**Atualizar as ACs da ICP-Brasil:** `scripts/update-icp-brasil.py` (baixa do ITI, confere o SHA-512
publicado, o fingerprint das raízes e a cadeia de cada AC). O nightly avisa quando o ITI muda. A v7 aparece como
ignorada de propósito (algoritmo pós-quântico que o OpenSSL não lê). Raiz nova
exige conferir o fingerprint e fixá-lo no script **e** em `tests/unit/test_a1cert.py`.

**Mexer no relay de saída:** com `EGRESS_PROXY_URL` definido, **nada** pode sair direto: não
adicione downloads antes de `setup_egress_proxy` no `main()` do entrypoint, nem fallback direto no
repassador. A senha do relay nunca vai para log, variáveis exportadas ou `repr`. Valide com
`tests/image/test_egress.py` e os cenários de relay do `test-image.sh`. `HTTP(S)_PROXY`/`ALL_PROXY` definidos à
mão (`guard_manual_proxy`, no topo de `setup_egress_proxy`) sempre ganham o loopback no `NO_PROXY`/`no_proxy`: o
Selenium fala com o ChromeDriver em `http://localhost:<porta>` e, sem isso, manda a conexão ao proxy (o relay
recusa e o webdriver nem abre). Sem `EGRESS_PROXY_URL`, o proxy à mão é conferido na partida (`check_manual_proxy`,
`egress_fail`: para com `EGRESS_REQUIRED=1`); com ele, é trocado pelo repassador. Valores nunca vão para o log.

**Logs com URL:** nunca registre `SCRIPT_URL`/`HELPER_URLS`/`CHROME_PROFILE_URL`/URLs de usuário cruas: use
`mask_url` (bash, entrypoint) ou `script_downloader.mask_url`/`mask_text` (Python). O formato é esquema, host e o
nome do arquivo baixado (`https://***@host/…/job.py?***`): o caminho costuma ser o segredo (Gist secreto,
repositório privado, webhook) e some, assim como usuário/senha, query e um último segmento sem extensão. Preflight e
`egress_check` usam `keep_path=True` (sistemas do tribunal: caminho visível, só senha e valores da query
mascarados). URL para o `curl` vai pelo stdin (`curl_config_url ... | curl --config -`), nunca no argv.
