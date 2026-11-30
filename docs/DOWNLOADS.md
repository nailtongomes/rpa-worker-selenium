# Downloads no modo anônimo (`uc=True` + `incognito=True`)

## O problema

Com `Driver(uc=True, incognito=True)` (com ou sem `external_pdf=True`), o comando que costuma liberar downloads
**não vale para a janela anônima**:

```python
driver.execute_cdp_cmd("Browser.setDownloadBehavior",
                       {"behavior": "allow", "downloadPath": str(pasta), "eventsEnabled": True})
```

O comando não dá erro, mas o Chrome não o aplica à janela anônima. Mesmo passando o `browserContextId` da aba, o
Chrome responde que não encontra esse contexto. O resultado depende do modo:

| Modo | Sem CDP | `Browser.setDownloadBehavior` | `Page.setDownloadBehavior` (contorno) |
|---|---|---|---|
| `uc` + `incognito`, com tela | janela **"Salvar arquivo"**, nada gravado | janela **"Salvar arquivo"** | ✅ na pasta |
| `uc` + `incognito` + `headless2` | **some** (sem janela, sem arquivo) | **some** | ✅ na pasta |
| `incognito` sem UC | **some** | **some** | ✅ na pasta |
| `uc` sem `incognito` | `downloaded_files/` do SeleniumBase | ✅ na pasta | ✅ na pasta |

"Some" significa que o arquivo não fica em nenhuma pasta do disco: o script espera um download que nunca chega.

Medido com o SeleniumBase 4.59.2, o Chrome 158 da imagem e o Chrome 159.0.8154.34 no Linux, e visto também no Windows.
Valeu para todas as formas de download testadas:
- link para PDF;
- PDF com `Content-Disposition: attachment`;
- link com `download`;
- blob gerado por JavaScript;
- PDF aberto em aba nova;
- `driver.get()` direto na URL do arquivo.

## O contorno

Use `Page.setDownloadBehavior`:

```python
from pathlib import Path


def liberar_downloads(driver, pasta) -> Path:
    pasta = Path(pasta).resolve()
    pasta.mkdir(parents=True, exist_ok=True)
    driver.execute_cdp_cmd("Page.setDownloadBehavior",
                           {"behavior": "allow", "downloadPath": str(pasta)})
    return pasta
```

O portão testa exatamente este bloco: `tests/image/test_downloads.py` lê a função deste arquivo.

### Quando chamar de novo

A configuração vale para todas as abas, inclusive as que abrirem depois, mas se perde quando:

- o UC desconecta o driver: `uc_open_with_reconnect`, `uc_click`, `uc_gui_*`, `reconnect()`,
  `disconnect()`/`connect()`. Volta a janela "Salvar arquivo" (sem `incognito`, o arquivo cai em `downloaded_files/`);
- a aba em que ela foi chamada por último é fechada. A configuração se desfaz em todas as abas.

O mais simples é chamar `liberar_downloads()` logo antes de cada clique que baixa algo; é rápido.

## Vigilância no CI

O cenário "downloads no modo anônimo" do `scripts/test-image.sh` roda `tests/image/test_downloads.py`, em todo PR,
no release e no nightly, nas duas arquiteturas. Ele fica vermelho em dois casos:

- **"o problema sumiu"**: o `Browser.setDownloadBehavior` voltou a valer no modo anônimo, ou a configuração deixou de
  se perder ao reconectar ou fechar a aba. É uma boa notícia: confira a mudança, atualize este guia e ajuste o teste.
  Os scripts continuam funcionando com o contorno.
- **"o contorno parou de funcionar"**: um Chrome ou SeleniumBase novo quebrou o `Page.setDownloadBehavior`
  (o comando é marcado como obsoleto no protocolo). Os scripts que baixam no modo anônimo vão travar. Não publique;
  procure outro caminho. Uma alternativa já testada: a policy do Chrome `{"PromptForDownloadLocation": false}` em
  `/etc/opt/chrome*/policies/managed/` acaba com a janela e com o sumiço nos modos acima, mas sem o contorno os arquivos
  caem em `downloaded_files/` do SeleniumBase, não na pasta pedida.

A imagem não muda nada nisso de propósito: o contorno fica nos scripts.
