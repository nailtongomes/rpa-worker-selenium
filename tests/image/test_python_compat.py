"""Compatibilidade dos scripts: as chamadas que scripts de produção (inclusive os antigos) fazem nas bibliotecas
da imagem continuam funcionando.

Roda no portão (``scripts/test-image.sh``), inclusive no PR da rotina de vulnerabilidades: se subir uma versão
corrigida quebrar uma destas chamadas, o PR fica vermelho e não é mesclado. Acrescente aqui a chamada que um
script de verdade faz (de preferência copiada dele), sem rede e sem dado real. Scripts próprios inteiros podem ir
em ``tests/image/compat/`` (veja o README de lá).
"""

import datetime as dt
import io
import json

import pytest


@pytest.fixture
def pdf_bytes():
    """PDF de duas páginas com texto, gerado pelo reportlab da imagem."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    for page in ("Processo 0001234-56.2026.8.20.0001", "Intimação: prazo de 15 dias"):
        pdf.drawString(72, 750, page)
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def test_pypdf2_legacy_api(pdf_bytes, tmp_path):
    """API do PyPDF2 3.0 usada pelos scripts antigos: leitura, texto, junção, divisão e senha."""
    from PyPDF2 import PdfMerger, PdfReader, PdfWriter

    reader = PdfReader(io.BytesIO(pdf_bytes))
    assert len(reader.pages) == 2
    assert "0001234-56.2026" in reader.pages[0].extract_text()

    merger = PdfMerger()
    merger.append(io.BytesIO(pdf_bytes))
    merger.append(io.BytesIO(pdf_bytes), pages=(0, 1))
    merged = tmp_path / "junto.pdf"
    merger.write(str(merged))
    merger.close()
    assert len(PdfReader(str(merged)).pages) == 3

    writer = PdfWriter()
    writer.add_page(reader.pages[1])
    writer.encrypt("senha-teste")
    protected = io.BytesIO()
    writer.write(protected)
    locked = PdfReader(io.BytesIO(protected.getvalue()))
    assert locked.is_encrypted and locked.decrypt("senha-teste")
    assert "Intimação" in locked.pages[0].extract_text()


def test_pymupdf_text_and_render(pdf_bytes):
    import fitz  # PyMuPDF

    with fitz.open(stream=pdf_bytes, filetype="pdf") as document:
        assert document.page_count == 2
        assert "Intimação" in document[1].get_text()
        assert document[0].get_pixmap(dpi=50).width > 0


def test_pandas_excel_csv_and_dates(tmp_path):
    """pandas + openpyxl como os scripts usam: planilha, CSV brasileiro (; e vírgula decimal), datas dd/mm."""
    import pandas as pd

    frame = pd.DataFrame({"processo": ["0001", "0002", "0003"], "valor": [10.5, 20.25, 30.0],
                          "data": ["05/12/2026", "31/01/2027", "01/02/2027"], "vara": ["1ª", "2ª", "1ª"]})
    frame["data"] = pd.to_datetime(frame["data"], dayfirst=True)
    assert frame["data"].dt.month.tolist() == [12, 1, 2]

    excel = tmp_path / "relatorio.xlsx"
    frame.to_excel(excel, index=False, sheet_name="Processos")
    back = pd.read_excel(excel, sheet_name="Processos", dtype={"processo": str})
    assert back["processo"].tolist() == ["0001", "0002", "0003"]

    csv = tmp_path / "relatorio.csv"
    frame.to_csv(csv, sep=";", decimal=",", index=False, encoding="utf-8-sig")
    assert "10,5" in csv.read_text(encoding="utf-8-sig")
    again = pd.read_csv(csv, sep=";", decimal=",", encoding="utf-8-sig", dtype={"processo": str})
    assert again["valor"].sum() == pytest.approx(60.75)
    assert again.groupby("vara")["valor"].sum().to_dict() == {"1ª": 40.5, "2ª": 20.25}
    assert pd.concat([frame, frame], ignore_index=True).shape == (6, 4)


def test_openpyxl_workbook(tmp_path):
    from openpyxl import Workbook, load_workbook

    book = Workbook()
    sheet = book.active
    sheet.title = "Pauta"
    sheet.append(["Processo", "Data"])
    sheet.append(["0001", dt.date(2026, 12, 5)])
    path = tmp_path / "pauta.xlsx"
    book.save(path)
    loaded = load_workbook(path, data_only=True)
    assert loaded["Pauta"]["A2"].value == "0001"


def test_pyjwt_encode_decode():
    import jwt

    token = jwt.encode({"sub": "robo", "exp": dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5)},
                       "segredo-de-teste-com-32-bytes-ou-mais", algorithm="HS256")
    assert isinstance(token, str), "PyJWT 2.x devolve str"
    claims = jwt.decode(token, "segredo-de-teste-com-32-bytes-ou-mais", algorithms=["HS256"])
    assert claims["sub"] == "robo"
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(token, "outro-segredo-de-teste-com-32-bytes", algorithms=["HS256"])
    assert jwt.decode(token, options={"verify_signature": False})["sub"] == "robo"


def test_cryptography_pkcs12_roundtrip():
    """O que scripts e o a1cert fazem com um .pfx: gerar, ler chave e certificado, assinar."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from cryptography.hazmat.primitives.serialization import pkcs12
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "TESTE:00000000000")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now)
            .not_valid_after(now + dt.timedelta(days=1)).sign(key, hashes.SHA256()))
    pfx = pkcs12.serialize_key_and_certificates(b"teste", key, cert, None,
                                                serialization.BestAvailableEncryption(b"senha"))
    loaded_key, loaded_cert, _ = pkcs12.load_key_and_certificates(pfx, b"senha")
    assert loaded_cert.subject == name
    signature = loaded_key.sign(b"documento", padding.PKCS1v15(), hashes.SHA256())
    loaded_cert.public_key().verify(signature, b"documento", padding.PKCS1v15(), hashes.SHA256())


def test_requests_session_with_retry_legacy_import():
    """Scripts antigos importam o Retry pelo caminho de requests.packages."""
    import requests
    from requests.adapters import HTTPAdapter
    from requests.packages.urllib3.util.retry import Retry  # noqa: F401 - caminho antigo
    from urllib3.util.retry import Retry as NewRetry

    session = requests.Session()
    session.mount("https://", HTTPAdapter(max_retries=NewRetry(total=3, backoff_factor=0.5,
                                                               status_forcelist=[502, 503, 504])))
    request = session.prepare_request(requests.Request("POST", "https://example.com/api", json={"a": 1}))
    assert json.loads(request.body) == {"a": 1}


def test_httpx_flask_and_pymongo_offline():
    import bson
    import httpx
    import pymongo
    from flask import Flask, jsonify

    app = Flask("compat")

    @app.post("/tarefa")
    def tarefa():
        return jsonify(ok=True)

    assert app.test_client().post("/tarefa", json={}).get_json() == {"ok": True}

    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"ok": 1}))) as client:
        assert client.get("https://example.com/").json() == {"ok": 1}

    client = pymongo.MongoClient("mongodb://127.0.0.1:1/?serverSelectionTimeoutMS=100", connect=False)
    assert client.get_database("robos").name == "robos"
    document = {"_id": bson.ObjectId(), "numero": "0001"}
    assert bson.decode(bson.encode(document))["numero"] == "0001"


def test_parsing_and_time_helpers():
    import pytz
    import yaml
    from bs4 import BeautifulSoup

    html = "<table><tr><td class='n'>0001234-56</td><td>Intimação</td></tr></table>"
    for parser in ("lxml", "html.parser"):
        assert BeautifulSoup(html, parser).find("td", class_="n").text == "0001234-56"
    local = pytz.timezone("America/Sao_Paulo").localize(dt.datetime(2026, 12, 5, 10, 0))
    assert local.utcoffset() == dt.timedelta(hours=-3)
    assert yaml.safe_load("tribunal: TJRN\nvaras: [1, 2]") == {"tribunal": "TJRN", "varas": [1, 2]}


def test_signing_libraries():
    """endesive (PAdES) carrega; oscrypto lê a versão do OpenSSL da imagem e assina (o openssl 3.5.10 quebrava a
    detecção de versão do oscrypto 1.3.0: image/patch_oscrypto.py)."""
    from endesive.pdf import cms  # noqa: F401
    from oscrypto import asymmetric

    public, private = asymmetric.generate_pair("rsa", bit_size=2048)
    signature = asymmetric.rsa_pkcs1v15_sign(private, b"documento", "sha256")
    asymmetric.rsa_pkcs1v15_verify(public, signature, b"documento", "sha256")
