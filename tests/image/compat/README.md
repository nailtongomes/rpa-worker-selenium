# Testes de compatibilidade dos seus scripts

Tudo o que estiver aqui como `test_*.py` roda no portão (`scripts/test-image.sh`, cenário "compatibilidade dos
scripts"), junto com `tests/image/test_python_compat.py`, em todo PR: inclusive no PR que a rotina de
vulnerabilidades abre quando sobe uma biblioteca. Se a versão nova quebrar um destes testes, o PR fica vermelho e
não deve ser mesclado.

Coloque aqui o trecho de um script de produção que depende de uma biblioteca (leitura de PDF, planilha, token,
assinatura...), do jeito que ele chama a biblioteca, mas:

- sem rede (use dados gerados no teste ou arquivos pequenos ao lado);
- sem dado real de processo, CPF, senha ou certificado (o repositório é público);
- rápido (segundos).

```python
# tests/image/compat/test_meu_robo.py
def test_leitura_da_intimacao():
    from PyPDF2 import PdfReader
    ...
```
