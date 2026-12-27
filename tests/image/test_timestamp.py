#!/usr/bin/env python3
"""
Assinatura com carimbo do tempo (roda DENTRO da imagem): PDF assinado por dentro (PAdES), PDF -> .p7s attached e
detached, como os scripts de produção fazem com endesive/asn1crypto/a1cert, com carimbo RFC 3161.

- O portão usa uma autoridade de carimbo local (``openssl ts``, ICP de teste gerada na hora): sem internet.
- ``test_public_timestamp_service`` (``online``) usa um serviço público de verdade. Só o hash da assinatura de um PDF
  de teste sai daqui; serviço fora do ar = teste pulado, para uma queda externa não segurar o release.

Serve para saber, antes de publicar, se uma versão nova de uma biblioteca quebra scripts que assinam.
"""

import datetime as dt
import hashlib
import http.server
import io
import re
import subprocess
import sys
import threading

import pytest

sys.path.insert(0, "/app")

import a1_testkit as kit  # noqa: E402
import a1cert  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.trixie]

PASSWORD = "S3nh@ de-teste_2026"
PUBLIC_SERVICES = ("http://timestamp.digicert.com", "http://timestamp.sectigo.com")
QUERY, REPLY = "application/timestamp-query", "application/timestamp-reply"

TSA_CONFIG = """
[tsa]
default_tsa = tsa_teste
[tsa_teste]
serial = {dir}/serial
signer_cert = {dir}/tsa.pem
certs = {dir}/ca.pem
signer_key = {dir}/tsa.key
signer_digest = sha256
default_policy = 1.2.3.4.1
digests = sha256, sha384, sha512
accuracy = secs:1
ess_cert_id_chain = no
ess_cert_id_alg = sha256
"""


def _openssl(*args, data=None):
    return subprocess.run(["openssl", *map(str, args)], input=data, capture_output=True, timeout=60)


# --- autoridade de carimbo local -------------------------------------------------

@pytest.fixture(scope="module")
def tsa(tmp_path_factory):
    """(url, ca.pem, pedidos recebidos) de uma autoridade de carimbo do tempo local."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    folder = tmp_path_factory.mktemp("tsa")
    now = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=5)
    ca_key, tsa_key = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
    ca_name, tsa_name = (x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
                         for cn in ("AC CARIMBO DE TESTE", "CARIMBO DO TEMPO DE TESTE"))

    def build(subject, key, ca):
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(ca_name).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now)
                .not_valid_after(now + dt.timedelta(days=2))
                .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))

    ca = build(ca_name, ca_key, True).sign(ca_key, hashes.SHA256())
    signer = (build(tsa_name, tsa_key, False)
              .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.TIME_STAMPING]), critical=True)
              .sign(ca_key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    (folder / "ca.pem").write_bytes(ca.public_bytes(pem))
    (folder / "tsa.pem").write_bytes(signer.public_bytes(pem))
    (folder / "tsa.key").write_bytes(tsa_key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (folder / "serial").write_text("01\n")
    (folder / "tsa.cnf").write_text(TSA_CONFIG.format(dir=folder))
    requests_seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests_seen.append((self.headers["Content-Type"], len(body)))
            query = folder / "pedido.tsq"
            query.write_bytes(body)
            result = _openssl("ts", "-reply", "-config", folder / "tsa.cnf", "-queryfile", query)
            self.send_response(200 if result.returncode == 0 else 500)
            self.send_header("Content-Type", REPLY)
            self.end_headers()
            self.wfile.write(result.stdout or result.stderr)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/tsr", folder / "ca.pem", requests_seen
    server.shutdown()


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    return a1cert.load_pfx(kit.make_test_pki(tmp_path_factory.mktemp("pki"), PASSWORD)["pfx"], PASSWORD)


@pytest.fixture(scope="module")
def pdf_bytes():
    """Petição como os scripts antigos montam: páginas do reportlab juntadas com o PyPDF2."""
    from PyPDF2 import PdfMerger
    from reportlab.pdfgen import canvas

    merger = PdfMerger()
    for text in ("Petição inicial 0001234-56.2026.8.20.0001", "Procuração e documentos"):
        part = io.BytesIO()
        page = canvas.Canvas(part)
        page.drawString(72, 750, text)
        page.save()
        part.seek(0)
        merger.append(part)
    out = io.BytesIO()
    merger.write(out)
    merger.close()
    return out.getvalue()


# --- leitura e conferência ---------------------------------------------------------

def _signer_info(der):
    from asn1crypto import cms

    return cms.ContentInfo.load(der)["content"]["signer_infos"][0]


def _token(der):
    """Carimbo (RFC 3161) dentro da assinatura CMS: atributo não assinado signature_time_stamp_token."""
    attrs = {a["type"].native: a for a in _signer_info(der)["unsigned_attrs"]}
    assert "signature_time_stamp_token" in attrs, f"sem carimbo: {list(attrs)}"
    return attrs["signature_time_stamp_token"]["values"][0]


def _token_info(token):
    return token["content"]["encap_content_info"]["content"].parsed


def _check_token(der, ca_pem, tmp_path):
    """O OpenSSL aceita o carimbo, ele é desta assinatura e a hora é a de agora."""
    token, signature = _token(der), _signer_info(der)["signature"].native
    path = tmp_path / "carimbo.der"
    path.write_bytes(token.dump())
    result = _openssl("ts", "-verify", "-digest", hashlib.sha256(signature).hexdigest(), "-in", path, "-token_in",
                      "-CAfile", ca_pem)
    assert result.returncode == 0, result.stderr.decode()
    _check_time(token)


def _check_time(token):
    age = dt.datetime.now(dt.timezone.utc) - _token_info(token)["gen_time"].native
    assert abs(age) < dt.timedelta(minutes=10), f"hora do carimbo muito diferente da do container: {age}"


def _pdf_signature(pdf):
    """CMS e bytes assinados de um PDF, pelo /ByteRange e /Contents."""
    a, b, c, d = map(int, re.findall(rb"/ByteRange\s*\[\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)", pdf)[-1])
    assert (a, c + d) == (0, len(pdf)), "a assinatura precisa cobrir o arquivo inteiro"
    der = bytes.fromhex(pdf[b + 1:c - 1].decode())
    size = 4 + int.from_bytes(der[2:4], "big")  # SEQUENCE com tamanho em 2 bytes; o resto é preenchimento
    assert der[:2] == b"\x30\x82"
    return der[:size], pdf[a:a + b] + pdf[c:c + d]


def _sign_p7s(cert, data, url, attached, **options):
    """PDF -> .p7s com carimbo (o trecho de docs/A1_CERTIFICATE_GUIDE.md)."""
    from asn1crypto import cms
    from endesive import signer

    der = signer.sign(data, cert.private_key, cert.certificate, cert.chain, "sha256", attrs=True,
                      timestampurl=url, **options)
    if not attached:
        return der
    info = cms.ContentInfo.load(der)
    info["content"]["encap_content_info"] = cms.ContentInfo({"content_type": "data", "content": data})
    out = info.dump()  # sem force=True: com o carimbo dentro, ele leva dezenas de segundos
    assert _token(out).dump() == _token(der).dump(), "o carimbo precisa continuar byte a byte igual"
    return out


def _sign_pdf(cert, data, url, aligned=16384, **options):
    """PDF assinado por dentro com carimbo. ``aligned`` reserva espaço para a assinatura: sem ele o endesive carimba
    duas vezes e falha (AssertionError) se o segundo carimbo tiver outro tamanho, o que acontece com serviço público."""
    from endesive.pdf import cms

    dct = {"aligned": aligned, "sigflags": 3, "contact": cert.subject_cn, "location": "Brasil", "reason": "Teste",
           "signingdate": dt.datetime.now(dt.timezone.utc).strftime("D:%Y%m%d%H%M%S+00'00'")}
    return data + cms.sign(data, dct, cert.private_key, cert.certificate, cert.chain, "sha256",
                           timestampurl=url, **options)


# --- testes ----------------------------------------------------------------------------

@pytest.mark.parametrize("attached", [True, False], ids=["attached", "detached"])
def test_pdf_to_p7s_with_timestamp(cert, pdf_bytes, tsa, tmp_path, attached):
    url, ca_pem, seen = tsa
    seen.clear()
    p7s, pdf = tmp_path / "peticao.pdf.p7s", tmp_path / "peticao.pdf"
    pdf.write_bytes(pdf_bytes)
    p7s.write_bytes(_sign_p7s(cert, pdf_bytes, url, attached))
    assert [kind for kind, _ in seen] == [QUERY] and seen[0][1] < 200, "só o hash vai para o serviço"
    assert a1cert.p7s_content(p7s) == (pdf_bytes if attached else None)
    assert a1cert.verify_p7s(p7s, content=None if attached else pdf, ca_certs=cert.chain) == pdf_bytes
    _check_token(p7s.read_bytes(), ca_pem, tmp_path)


@pytest.mark.parametrize("aligned", [16384, 0], ids=["espaco_reservado", "tamanho_exato"])
def test_signed_pdf_with_timestamp(cert, pdf_bytes, tsa, tmp_path, aligned):
    """PAdES com carimbo: a assinatura confere, o carimbo é dela e o PDF continua legível."""
    import fitz
    from PyPDF2 import PdfReader

    signed = _sign_pdf(cert, pdf_bytes, tsa[0], aligned)
    path = tmp_path / "assinado.pdf"
    path.write_bytes(signed)
    assert signed.startswith(pdf_bytes), "assinatura incremental: o original fica intacto"
    assert a1cert.verify_pdf(path, cert.chain) == [(True, True, True)]
    der, content = _pdf_signature(signed)
    _check_token(der, tsa[1], tmp_path)
    (tmp_path / "pdf.p7s").write_bytes(der)
    (tmp_path / "pdf.bin").write_bytes(content)
    assert a1cert.verify_p7s(tmp_path / "pdf.p7s", content=tmp_path / "pdf.bin", ca_certs=cert.chain) == content
    assert len(PdfReader(io.BytesIO(signed)).pages) == 2
    with fitz.open(stream=signed, filetype="pdf") as document:
        assert "0001234-56.2026" in document[0].get_text() and document.get_sigflags() == 3


def test_signed_pdf_to_p7s(cert, pdf_bytes, tsa, tmp_path):
    """O caminho dos dois formatos: PDF assinado por dentro que depois vira .p7s."""
    signed = _sign_pdf(cert, pdf_bytes, tsa[0])
    p7s = tmp_path / "assinado.pdf.p7s"
    p7s.write_bytes(_sign_p7s(cert, signed, tsa[0], attached=True))
    inner = tmp_path / "extraido.pdf"
    inner.write_bytes(a1cert.verify_p7s(p7s, ca_certs=cert.chain))
    assert inner.read_bytes() == signed
    assert a1cert.verify_pdf(inner, cert.chain) == [(True, True, True)]


def test_tampered_pdf_and_foreign_timestamp_are_rejected(cert, pdf_bytes, tsa, tmp_path):
    """Controles negativos: PDF alterado não confere; carimbo de outra assinatura também não."""
    signed = bytearray(_sign_pdf(cert, pdf_bytes, tsa[0]))
    signed[20] ^= 0x01
    path = tmp_path / "alterado.pdf"
    path.write_bytes(bytes(signed))
    assert a1cert.verify_pdf(path, cert.chain)[0][0] is False

    token = _token(_sign_p7s(cert, b"um documento", tsa[0], attached=False))
    (tmp_path / "t.der").write_bytes(token.dump())
    other = _signer_info(_sign_p7s(cert, b"outro documento", tsa[0], attached=False))["signature"].native
    result = _openssl("ts", "-verify", "-digest", hashlib.sha256(other).hexdigest(), "-in", tmp_path / "t.der",
                      "-token_in", "-CAfile", tsa[1])
    assert result.returncode != 0


def test_timestamp_service_error_is_not_silent(cert, tsa):
    """Serviço que não responde um carimbo: a biblioteca avisa, não devolve assinatura sem carimbo."""
    with pytest.raises(Exception):
        _sign_p7s(cert, b"documento", "http://127.0.0.1:1/tsr", attached=False)


def test_timestamp_request_by_hand(tsa, tmp_path):
    """Scripts que falam com o serviço direto: requests + asn1crypto."""
    import requests
    from asn1crypto import tsp

    digest = hashlib.sha256(b"documento").digest()
    query = tsp.TimeStampReq({"version": 1, "nonce": 42, "cert_req": True, "message_imprint": {
        "hash_algorithm": {"algorithm": "sha256"}, "hashed_message": digest}})
    answer = requests.post(tsa[0], data=query.dump(), headers={"Content-Type": QUERY}, timeout=20)
    reply = tsp.TimeStampResp.load(answer.content)
    assert reply["status"]["status"].native == "granted"
    info = _token_info(reply["time_stamp_token"])
    assert info["nonce"].native == 42 and info["message_imprint"]["hashed_message"].native == digest
    _check_time(reply["time_stamp_token"])


@pytest.mark.online
def test_public_timestamp_service(cert, pdf_bytes, tmp_path):
    """Serviço público de carimbo, do jeito que um script usa. Fora do ar = pulado."""
    import requests

    probe = _openssl("ts", "-query", "-digest", hashlib.sha256(b"rpa-worker-selenium").hexdigest(), "-sha256",
                     "-cert").stdout
    for url in PUBLIC_SERVICES:
        try:
            answer = requests.post(url, data=probe, headers={"Content-Type": QUERY}, timeout=15)
        except requests.RequestException:
            continue
        if answer.status_code == 200 and answer.headers.get("Content-Type", "") == REPLY:
            break
    else:
        pytest.skip("nenhum serviço público de carimbo respondeu")
    try:
        p7s = _sign_p7s(cert, pdf_bytes, url, attached=True, timestamp_req_options={"timeout": 30})
        signed = _sign_pdf(cert, pdf_bytes, url, timestamp_req_options={"timeout": 30})
    except requests.RequestException as error:
        pytest.skip(f"{url} parou de responder: {type(error).__name__}")
    print("carimbo de", url)
    path = tmp_path / "publico.p7s"
    path.write_bytes(p7s)
    assert a1cert.verify_p7s(path, ca_certs=cert.chain) == pdf_bytes
    for der in (p7s, _pdf_signature(signed)[0]):
        info = _token_info(_token(der))
        assert info["message_imprint"]["hashed_message"].native == \
            hashlib.sha256(_signer_info(der)["signature"].native).digest()
        _check_time(_token(der))
