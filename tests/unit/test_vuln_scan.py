"""Rotina de vulnerabilidades: scripts/vuln-scan.py, scripts/vuln-fix.py e .github/workflows/security.yml."""

import importlib.util
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def _load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


vuln_scan = _load_module("vuln_scan", "vuln-scan.py")
vuln_fix = _load_module("vuln_fix", "vuln-fix.py")


def _workflow(name):
    data = yaml.safe_load((WORKFLOWS / name).read_text())
    data["on"] = data.pop(True, data.get("on"))
    return data


# --- versões -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("a, b, expected", [
    ("3.5.9-1~deb13u1", "3.5.10-1~deb13u1", -1),
    ("1.5.7+dfsg-1", "1.5.7+dfsg-1+deb13u1", -1),
    ("1:4.17.4-2", "4.18-1", 1),            # epoch vence
    ("1.0~rc1-1", "1.0-1", -1),             # ~ vem antes de tudo
    ("2.41-12", "2.41-12", 0),
    ("2.41-12+deb13u1", "2.41-12", 1),
    ("1.2.3", "1.2.3-0", 0),                # revisão ausente = 0
    ("7.88.1-10+deb12u5", "7.88.1-10+deb12u12", -1),
])
def test_dpkg_compare(a, b, expected):
    result = vuln_scan.dpkg_compare(a, b)
    assert (result > 0) - (result < 0) == expected


@pytest.mark.parametrize("a, b", [("2.5.0", "2.6.0"), ("2.10.1", "2.15.0"), ("1.0rc1", "1.0"),
                                  ("1.0", "1.0.post1"), ("1.0.dev1", "1.0a1"), ("4.9", "4.10")])
def test_pypi_compare_and_fallback_key(a, b):
    assert vuln_scan.pypi_compare(a, b) < 0
    assert vuln_scan._pep440_key(a) < vuln_scan._pep440_key(b)
    assert vuln_scan._pep440_key("1.0.0") == vuln_scan._pep440_key("1.0")


# --- inventário ----------------------------------------------------------------------------------------------

INVENTORY_TEXT = """##os
13
##dpkg
ii \topenssl\t3.5.9-1~deb13u1\topenssl\t3.5.9-1~deb13u1
ii \tlibssl3t64:amd64\t3.5.9-1~deb13u1\topenssl\t3.5.9-1~deb13u1
ii \tlibzstd1:amd64\t1.5.7+dfsg-1+b1\tlibzstd\t1.5.7+dfsg-1
rc \tremovido\t1.0-1\tremovido\t1.0-1
ii \tbash\t5.2.37-2+b5\tbash\t5.2.37-2
##pip
[{"name": "urllib3", "version": "2.5.0"}, {"name": "PyJWT", "version": "2.10.1"},
 {"name": "evil-pkg", "version": "1.0.1"}, {"name": "squat", "version": "0.1"}, {"name": "safe", "version": "1.0"}]
##apt
Listing...
openssl/stable-security 3.5.10-1~deb13u1 amd64 [upgradable from: 3.5.9-1~deb13u1]
libssl3t64/stable-security 3.5.10-1~deb13u1 amd64 [upgradable from: 3.5.9-1~deb13u1]
libzstd1/stable-security 1.5.7+dfsg-1+deb13u1+b1 amd64 [upgradable from: 1.5.7+dfsg-1+b1]
bash/stable 5.2.37-2+b6 amd64 [upgradable from: 5.2.37-2+b5]
"""


def test_parse_inventory():
    inventory = vuln_scan.parse_inventory(INVENTORY_TEXT)
    assert inventory["os"] == "13"
    assert [p["binary"] for p in inventory["dpkg"]] == ["openssl", "libssl3t64", "libzstd1", "bash"], \
        "só pacotes instalados (ii), sem o sufixo de arquitetura"
    assert inventory["dpkg"][2]["source"] == "libzstd"
    assert [p["name"] for p in inventory["pip"]][:2] == ["urllib3", "PyJWT"]
    assert inventory["apt"][2] == {"binary": "libzstd1", "candidate": "1.5.7+dfsg-1+deb13u1+b1",
                                   "installed": "1.5.7+dfsg-1+b1"}


def test_parse_inventory_without_apt_or_with_apt_offline():
    base = INVENTORY_TEXT.split("##apt")[0]
    assert vuln_scan.parse_inventory(base)["apt"] is None
    assert vuln_scan.parse_inventory(base + "##apt\n!unavailable\n")["apt"] is None
    with pytest.raises(ValueError):
        vuln_scan.parse_inventory("##os\n13\n")


def test_inventory_script_runs_nothing_from_the_entrypoint():
    command = []

    class Done:
        returncode, stdout, stderr = 0, INVENTORY_TEXT, ""

    def fake_run(cmd, **kwargs):
        command.append(cmd)
        return Done()

    original = vuln_scan.subprocess.run
    vuln_scan.subprocess.run = fake_run
    try:
        inventory = vuln_scan.collect_inventory("img:tag", apt=False)
    finally:
        vuln_scan.subprocess.run = original
    run = command[0]
    assert run[:4] == ["docker", "run", "--rm", "--entrypoint"] and run[4] == "/bin/bash"
    assert "VULN_APT=0" in run and "LC_ALL=C" in run
    assert inventory["image"] == "img:tag"


# --- OSV falso -------------------------------------------------------------------------------------------------

VULNS = {
    "GHSA-urllib3": {"id": "GHSA-urllib3", "aliases": ["CVE-1", "PYSEC-urllib3"], "summary": "descompressão",
                     "database_specific": {"severity": "HIGH"},
                     "affected": [{"package": {"name": "urllib3", "ecosystem": "PyPI"},
                                   "ranges": [{"type": "ECOSYSTEM",
                                               "events": [{"introduced": "1.0"}, {"fixed": "2.6.0"}]}]}]},
    "PYSEC-urllib3": {"id": "PYSEC-urllib3", "aliases": ["GHSA-urllib3"],
                      "affected": [{"package": {"name": "urllib3", "ecosystem": "PyPI"},
                                    "ranges": [{"type": "ECOSYSTEM",
                                                "events": [{"introduced": "0"}, {"fixed": "2.6.0"}]}]}]},
    "GHSA-jwt-1": {"id": "GHSA-jwt-1", "database_specific": {"severity": "CRITICAL"},
                   "affected": [{"package": {"name": "pyjwt", "ecosystem": "PyPI"},
                                 "ranges": [{"type": "ECOSYSTEM", "events": [
                                     {"introduced": "0"}, {"fixed": "2.4.0"},
                                     {"introduced": "2.5.0"}, {"fixed": "2.12.0"}]}]}]},
    "GHSA-jwt-2": {"id": "GHSA-jwt-2", "database_specific": {"severity": "MODERATE"},
                   "affected": [{"package": {"name": "PyJWT", "ecosystem": "PyPI"},
                                 "ranges": [{"type": "ECOSYSTEM",
                                             "events": [{"introduced": "2.0"}, {"fixed": "2.15.0"}]}]}]},
    "GHSA-jwt-open": {"id": "GHSA-jwt-open",
                      "affected": [{"package": {"name": "PyJWT", "ecosystem": "PyPI"},
                                    "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}]}]}]},
    "GHSA-evil": {"id": "GHSA-evil", "aliases": ["MAL-2026-1"], "summary": "versões com malware",
                  "affected": [{"package": {"name": "evil-pkg", "ecosystem": "PyPI"},
                                "ranges": [{"type": "ECOSYSTEM", "events": [
                                    {"introduced": "1.0.1"}, {"last_affected": "1.0.2"}]}],
                                "versions": ["1.0.1", "1.0.2"]}]},
    "MAL-squat": {"id": "MAL-squat", "summary": "typosquat",
                  "affected": [{"package": {"name": "squat", "ecosystem": "PyPI"},
                                "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}]}]}]},
    "DEBIAN-CVE-ssl": {"id": "DEBIAN-CVE-ssl",
                       "affected": [{"package": {"name": "openssl", "ecosystem": "Debian:12"},
                                     "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}]}]},
                                    {"package": {"name": "openssl", "ecosystem": "Debian:13"},
                                     "ranges": [{"type": "ECOSYSTEM", "events": [
                                         {"introduced": "0"}, {"fixed": "3.5.10-1~deb13u1"}]}],
                                     "ecosystem_specific": {"urgency": "high"}}]},
    "DEBIAN-CVE-ssl-unfixed": {"id": "DEBIAN-CVE-ssl-unfixed",
                               "affected": [{"package": {"name": "openssl", "ecosystem": "Debian:13"},
                                             "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}]}]}]},
    "DSA-zstd": {"id": "DSA-zstd",
                 "affected": [{"package": {"name": "libzstd", "ecosystem": "Debian:13"},
                               "ranges": [{"type": "ECOSYSTEM", "events": [
                                   {"introduced": "0"}, {"fixed": "1.5.7+dfsg-1+deb13u1"}]}]}]},
    "DEBIAN-CVE-glibc": {"id": "DEBIAN-CVE-glibc",
                         "affected": [{"package": {"name": "glibc", "ecosystem": "Debian:13"},
                                       "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}]}]}]},
    "DEBIAN-CVE-bash": {"id": "DEBIAN-CVE-bash",
                        "affected": [{"package": {"name": "bash", "ecosystem": "Debian:13"},
                                      "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}]}]}]},
}
RESULTS = {
    ("PyPI", "urllib3"): ["GHSA-urllib3", "PYSEC-urllib3"],
    ("PyPI", "PyJWT"): ["GHSA-jwt-1", "GHSA-jwt-2", "GHSA-jwt-open"],
    ("PyPI", "evil-pkg"): ["GHSA-evil"],
    ("PyPI", "squat"): ["MAL-squat"],
    ("Debian:13", "openssl"): ["DEBIAN-CVE-ssl", "DEBIAN-CVE-ssl-unfixed"],
    ("Debian:13", "libzstd"): ["DSA-zstd"],
    ("Debian:13", "bash"): ["DEBIAN-CVE-bash"],
}


class FakeOsv(BaseHTTPRequestHandler):
    calls = []
    fail = False
    page = False

    def log_message(self, *args):
        pass

    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        FakeOsv.calls.append(self.path)
        if FakeOsv.fail:
            return self._send(503, {})
        queries = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["queries"]
        results = []
        for query in queries:
            ids = RESULTS.get((query["package"]["ecosystem"], query["package"]["name"]), [])
            if FakeOsv.page and len(ids) > 1:
                if query.get("page_token"):
                    ids = ids[1:]
                else:
                    results.append({"vulns": [{"id": ids[0]}], "next_page_token": "p2"})
                    continue
            results.append({"vulns": [{"id": i} for i in ids]} if ids else {})
        self._send(200, {"results": results})

    def do_GET(self):
        FakeOsv.calls.append(self.path)
        vuln_id = self.path.rsplit("/", 1)[-1]
        if vuln_id in VULNS:
            return self._send(200, VULNS[vuln_id])
        self._send(404, {})


@pytest.fixture
def osv_url():
    FakeOsv.calls, FakeOsv.fail, FakeOsv.page = [], False, False
    server = HTTPServer(("127.0.0.1", 0), FakeOsv)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def inventory():
    data = vuln_scan.parse_inventory(INVENTORY_TEXT)
    data.update(image="img:test", arch="amd64")
    return data


def test_scan_classifies_everything(osv_url, inventory):
    result = vuln_scan.scan(inventory, vuln_scan.Osv(osv_url, retries=1))
    assert result["status"] == "ok"
    pypi = {p["package"]: p for p in result["pypi"]}
    assert set(pypi) == {"urllib3", "PyJWT"}
    assert [v["id"] for v in pypi["urllib3"]["vulns"]] == ["GHSA-urllib3"], "aliases contam uma vez só"
    assert pypi["urllib3"]["target"] == "2.6.0"
    jwt = pypi["PyJWT"]
    assert jwt["target"] == "2.15.0", "a maior das menores correções de cada aviso"
    assert {v["id"]: v["fixed"] for v in jwt["vulns"]}["GHSA-jwt-1"] == "2.12.0", \
        "o intervalo que contém a versão instalada, não o primeiro"
    assert jwt["unfixed"] == ["GHSA-jwt-open"]

    compromised = {c["package"]: c for c in result["compromised"]}
    assert compromised["evil-pkg"]["exclude"] == ["1.0.1", "1.0.2"] and not compromised["evil-pkg"]["whole_package"]
    assert compromised["evil-pkg"]["ids"] == ["GHSA-evil"], "MAL- como alias também conta"
    assert compromised["squat"]["whole_package"] and compromised["squat"]["exclude"] == []

    debian = result["debian"]
    assert debian["ecosystem"] == "Debian:13" and debian["apt_checked"]
    assert debian["vulnerable_sources"] == 3
    fixes = {f["source"]: f for f in debian["fixes"]}
    assert set(fixes) == {"openssl", "libzstd"}, "bash tem update no apt, mas não corrige o aviso"
    assert fixes["openssl"]["ids"] == ["DEBIAN-CVE-ssl"] and fixes["openssl"]["severity"] == "HIGH" and fixes["openssl"]["levels"] == {"DEBIAN-CVE-ssl": "HIGH"}
    assert fixes["libzstd"]["candidate"] == "1.5.7+dfsg-1+deb13u1", "sem o +bN do binário"
    details = [c for c in FakeOsv.calls if c.startswith("/v1/vulns/")]
    assert "/v1/vulns/DEBIAN-CVE-glibc" not in details, "detalhe do Debian só de pacote com update no apt"

    text = vuln_scan.markdown(result)
    assert "Dependência comprometida: 2" in text and "Fora da cobertura" in text
    assert vuln_scan.should_fail(result, "compromised") and vuln_scan.should_fail(result, "fixable")
    assert not vuln_scan.should_fail(result, "none")


def test_scan_follows_pagination(osv_url, inventory):
    FakeOsv.page = True
    result = vuln_scan.scan(inventory, vuln_scan.Osv(osv_url, retries=1))
    pypi = {p["package"]: p for p in result["pypi"]}
    assert {v["id"] for v in pypi["PyJWT"]["vulns"]} == {"GHSA-jwt-1", "GHSA-jwt-2", "GHSA-jwt-open"}


def test_scan_without_apt_only_counts_debian(osv_url, inventory):
    inventory["apt"] = None
    result = vuln_scan.scan(inventory, vuln_scan.Osv(osv_url, retries=1))
    assert result["debian"]["fixes"] == [] and not result["debian"]["apt_checked"]
    assert not any(c.startswith("/v1/vulns/DEBIAN") or c.startswith("/v1/vulns/DSA") for c in FakeOsv.calls)
    assert "não conferidas" in vuln_scan.markdown(result)


def test_cli_exit_codes(osv_url, inventory, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(vuln_scan.time, "sleep", lambda _: None)
    path = tmp_path / "inv.json"
    path.write_text(json.dumps(inventory))
    common = ["--inventory", str(path), "--osv-url", osv_url, "--json", str(tmp_path / "r.json")]
    assert vuln_scan.main(common + ["--fail-on", "compromised"]) == 1
    assert "::error::dependência comprometida: squat 0.1" in capsys.readouterr().out
    assert vuln_scan.main(common + ["--fail-on", "none", "--markdown", str(tmp_path / "r.md")]) == 0
    assert json.loads((tmp_path / "r.json").read_text())["status"] == "ok"

    inventory["pip"] = [{"name": "safe", "version": "1.0"}]
    path.write_text(json.dumps(inventory))
    assert vuln_scan.main(common + ["--fail-on", "compromised"]) == 0

    FakeOsv.fail = True
    assert vuln_scan.main(common) == 3, "OSV fora do ar não pode passar como 'nada encontrado'"
    assert vuln_scan.main(common + ["--allow-unavailable"]) == 0
    assert json.loads((tmp_path / "r.json").read_text())["status"] == "unavailable"


# --- correção --------------------------------------------------------------------------------------------------

REQUIREMENTS = """# comentário
seleniumbase>=4.48.4
selenium
PyJWT==2.10.1
urllib3>=2.5.0,<3
cryptography>=44,<47
psutil==6.1.0
pandas==2.2.3
requests>=2.32.3  # HTTP
evil-pkg>=1.0
"""

POLICY = {"min_severity": "HIGH", "hold": {"pandas": "scripts antigos"},
          "raise_ceiling": {"cryptography": "teto só evita conflito"}, "accept": []}
TODAY = "2026-12-05"


@pytest.mark.parametrize("vector, score", [
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", 9.8),
    ("CVSS:3.1/AV:L/AC:L/PR:N/UI:N/S:U/C:H/I:N/A:H", 7.7),
    ("CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:C/C:L/I:L/A:N", 6.4),
    ("CVSS:3.0/AV:N/AC:H/PR:N/UI:R/S:U/C:L/I:N/A:N", 3.1),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:N", 0.0),
])
def test_cvss3_score(vector, score):
    assert vuln_scan.cvss3_score(vector) == score


def test_severity_normalization():
    assert vuln_scan.severity({"database_specific": {"severity": "MODERATE"}}) == "MODERATE"
    assert vuln_scan.severity({"database_specific": {"severity": "medium"}}) == "MODERATE"
    assert vuln_scan.severity({"severity": [{"type": "CVSS_V3",
                                             "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}]}) == "CRITICAL"
    assert vuln_scan.severity({"severity": [{"type": "CVSS_V4", "score": "CVSS:4.0/AV:N"}],
                               "affected": [{"ecosystem_specific": {"urgency": "high"}}]}) == "HIGH"
    assert vuln_scan.severity({"affected": [{"ecosystem_specific": {"urgency": "not yet assigned"}}]}) == "—"
    assert vuln_scan.level_rank("—") < vuln_scan.level_rank("LOW") < vuln_scan.level_rank("CRITICAL")


@pytest.mark.parametrize("spec, installed, target, exclude, expected", [
    ("==2.10.1", "2.10.1", "2.15.0", [], "==2.15.0"),
    (">=2.5.0,<3", "2.5.0", "2.6.0", [], ">=2.6.0,<3"),
    ("", "1.0", "1.2", [], ">=1.2"),
    (">=3.0", "3.1", "2.9", [], ">=3.0"),            # o piso já cobre
    (">=1.0", "1.0.1", None, ["1.0.1", "1.0.2"], ">=1.0,!=1.0.1,!=1.0.2"),
])
def test_new_spec(spec, installed, target, exclude, expected):
    assert vuln_fix.new_spec(spec, installed, target, exclude) == (expected, "")


def test_new_spec_raises_an_allowed_ceiling():
    assert vuln_fix.new_spec(">=44,<47", "46.0.7", "50.0.0", [], raise_ceiling=True) == (">=50.0.0,<51", "")
    assert vuln_fix.new_spec(">=44,<47", "46.0.7", "46.0.9", [], raise_ceiling=True) == (">=46.0.9,<47", ""), \
        "dentro do teto, o teto fica"


@pytest.mark.parametrize("spec, installed, target, exclude, reason", [
    (">=44,<47", "46.0.7", "50.0.0", [], "teto"),
    ("==6.1.0", "7.2.2", "7.2.3", [], "não é a versão que roda"),
    ("~=1.0", "1.0", "1.5", [], "~="),
    ("==1.0.1", "1.0.1", None, ["1.0.1"], "fixado na versão comprometida"),
])
def test_new_spec_needs_a_person(spec, installed, target, exclude, reason):
    spec, why = vuln_fix.new_spec(spec, installed, target, exclude)
    assert spec is None and reason in why


def _vuln(vuln_id, severity, fixed, aliases=()):
    return {"id": vuln_id, "aliases": list(aliases), "severity": severity, "fixed": fixed}


def _pkg(name, version, *vulns):
    return {"package": name, "version": version, "vulns": list(vulns),
            "target": max((v["fixed"] for v in vulns if v["fixed"]), default=None,
                          key=vuln_scan._pep440_key),
            "unfixed": [v["id"] for v in vulns if not v["fixed"]]}


def _scan(**overrides):
    result = {"image": "img:latest", "arch": "amd64", "status": "ok", "error": "", "compromised": [],
              "pypi": [_pkg("PyJWT", "2.10.1", _vuln("GHSA-jwt-c", "CRITICAL", "2.12.0"),
                            _vuln("GHSA-jwt-m", "MODERATE", "2.15.0")),
                       _pkg("urllib3", "2.5.0", _vuln("GHSA-urllib3", "HIGH", "2.6.0")),
                       _pkg("cryptography", "46.0.7", _vuln("GHSA-c", "HIGH", "50.0.0")),
                       _pkg("Jinja2", "3.1.4", _vuln("GHSA-j", "HIGH", "3.1.6")),
                       _pkg("seleniumbase", "4.59.2", _vuln("GHSA-sb", "HIGH", "4.60.0")),
                       _pkg("pip", "25.0", _vuln("GHSA-pip", "HIGH", "25.3")),
                       _pkg("pandas", "2.2.3", _vuln("GHSA-pd", "HIGH", "2.3.1")),
                       _pkg("PyPDF2", "3.0.1", _vuln("GHSA-pdf", "MODERATE", None)),
                       _pkg("lxml", "5.0", _vuln("GHSA-lx", "CRITICAL", None)),
                       _pkg("bs4-low", "1.0", _vuln("GHSA-low", "LOW", "1.1"))],
              "debian": {"fixes": [
                  {"source": "openssl", "installed": "3.5.9-1~deb13u1", "candidate": "3.5.10-1~deb13u1",
                   "ids": ["DEBIAN-CVE-1", "DEBIAN-CVE-2"], "severity": "HIGH",
                   "levels": {"DEBIAN-CVE-1": "HIGH", "DEBIAN-CVE-2": "LOW"}},
                  {"source": "shadow", "installed": "1:4.17.4-2", "candidate": "1:4.17.4-2+deb13u1",
                   "ids": ["DSA-6661-1"], "severity": "—", "levels": {"DSA-6661-1": "—"}},
                  {"source": "tar", "installed": "1.35", "candidate": "1.35+deb13u1",
                   "ids": ["DEBIAN-CVE-3"], "severity": "LOW", "levels": {"DEBIAN-CVE-3": "LOW"}}]}}
    result.update(overrides)
    return result


def _files(tmp_path, scans, policy=None):
    (tmp_path / "requirements.txt").write_text(REQUIREMENTS)
    (tmp_path / "Dockerfile").write_text('FROM x\nARG SECURITY_REFRESH=""\nRUN apt-get update\n')
    (tmp_path / "policy.json").write_text(json.dumps(POLICY if policy is None else policy))
    args = []
    for index, scan in enumerate(scans):
        path = tmp_path / f"scan{index}.json"
        path.write_text(json.dumps(scan))
        args += ["--scan", str(path)]
    return args + ["--requirements", str(tmp_path / "requirements.txt"), "--dockerfile", str(tmp_path / "Dockerfile"),
                   "--policy", str(tmp_path / "policy.json"), "--today", TODAY,
                   "--pr-body", str(tmp_path / "pr.md"), "--issue-body", str(tmp_path / "issue.md"),
                   "--github-output", str(tmp_path / "out.txt")]


def _outputs(tmp_path):
    return dict(line.split("=", 1) for line in (tmp_path / "out.txt").read_text().splitlines())


def test_fix_follows_the_policy_and_refreshes_the_build(tmp_path):
    arm = _scan(arch="arm64", pypi=[_pkg("PyJWT", "2.10.1", _vuln("GHSA-jwt-arm", "HIGH", "2.13.0"))],
                debian={"fixes": []})
    args = _files(tmp_path, [_scan(), arm]) + ["--scan", str(tmp_path / "nao-existe.json")]
    assert vuln_fix.main(args) == 0
    requirements = (tmp_path / "requirements.txt").read_text()
    assert "PyJWT==2.13.0" in requirements, "a menor versão que corrige os avisos sérios (o MODERATE fica de fora)"
    assert "urllib3>=2.6.0,<3" in requirements
    assert "cryptography>=50.0.0,<51" in requirements, "raise_ceiling: o teto sobe"
    assert "pandas==2.2.3" in requirements, "hold: congelado"
    assert "seleniumbase>=4.48.4" in requirements and "pip" not in requirements.split(vuln_fix.SECTION)[0]
    assert requirements.rstrip().endswith(f"{vuln_fix.SECTION}\nJinja2>=3.1.6"), "dependência indireta: piso na seção"
    assert "bs4-low" not in requirements, "LOW fica abaixo da política"
    assert "requests>=2.32.3  # HTTP" in requirements, "comentários e linhas intactos"

    dockerfile = (tmp_path / "Dockerfile").read_text()
    assert len(dockerfile.split('SECURITY_REFRESH="')[1].split('"')[0]) == 12
    # PyJWT, urllib3, cryptography, Jinja2 + pip (rebuild) + Debian openssl (HIGH) e shadow (DSA); tar (LOW) não
    assert _outputs(tmp_path) == {"changed": "true", "fixes": "7", "compromised": "0", "manual": "3", "status": "ok"}
    pr = (tmp_path / "pr.md").read_text()
    assert "Debian `openssl`" in pr and "DEBIAN-CVE-1" in pr and "DEBIAN-CVE-2" not in pr
    assert "Debian `shadow`" in pr and "Debian `tar`" not in pr
    assert "(só rebuild)" in pr and "só avisos HIGH ou acima" in pr and "Só faça o merge com o CI verde" in pr
    issue = (tmp_path / "issue.md").read_text()
    assert "`pandas` 2.2.3 congelado pela política (scripts antigos): GHSA-pd (HIGH)" in issue
    assert "canário do nightly" in issue and "GHSA-lx" in issue
    assert "GHSA-pdf" not in issue, "MODERATE sem correção não vira cobrança"

    # mesmo conjunto de correções = mesmo valor: nada muda (o PR não é reaberto à toa)
    (tmp_path / "out.txt").unlink()
    vuln_fix.main([a for a in args if a not in ("--pr-body", "--issue-body")
                   and not a.endswith((".md",))])
    assert _outputs(tmp_path)["changed"] == "false"
    assert (tmp_path / "Dockerfile").read_text() == dockerfile


def test_accepted_advisories_stop_counting_until_they_expire(tmp_path):
    policy = {**POLICY, "accept": [{"id": "CVE-JWT", "until": "2026-12-31", "reason": "scripts usam a 2.10"},
                                   {"id": "GHSA-lx", "until": "2026-11-30", "reason": "venceu"}]}
    scan = _scan(debian={"fixes": []}, pypi=[
        _pkg("PyJWT", "2.10.1", _vuln("GHSA-jwt-c", "CRITICAL", "2.12.0", aliases=["CVE-JWT"])),
        _pkg("lxml", "5.0", _vuln("GHSA-lx", "CRITICAL", None))])
    vuln_fix.main(_files(tmp_path, [scan], policy))
    assert "PyJWT==2.10.1" in (tmp_path / "requirements.txt").read_text(), "aceito pelo alias, até 31/12"
    assert _outputs(tmp_path)["fixes"] == "0"
    issue = (tmp_path / "issue.md").read_text()
    assert "GHSA-lx" in issue and "aceite de `GHSA-lx` venceu em 2026-11-30" in issue


def test_policy_validation(tmp_path):
    (tmp_path / "p.json").write_text(json.dumps({"min_severity": "URGENTE"}))
    with pytest.raises(SystemExit):
        vuln_fix.load_policy(tmp_path / "p.json")
    (tmp_path / "p.json").write_text(json.dumps({"accept": [{"id": "X", "until": "amanhã"}]}))
    with pytest.raises(SystemExit):
        vuln_fix.load_policy(tmp_path / "p.json")
    assert vuln_fix.load_policy(tmp_path / "nao-existe.json")["min_severity"] == "HIGH"


def test_repository_policy():
    """scripts/vuln-policy.json: o que o mantenedor decidiu (scripts antigos e o teto do cryptography)."""
    policy = vuln_fix.load_policy(ROOT / "scripts" / "vuln-policy.json")
    assert policy["min_severity"] in ("HIGH", "CRITICAL")
    assert {"pandas", "pypdf2"} <= set(policy["hold"])
    assert "cryptography" in policy["raise_ceiling"]
    requirements = {vuln_fix.normalize(vuln_fix.REQUIREMENT.match(line)["name"])
                    for line in (ROOT / "requirements.txt").read_text().splitlines()
                    if line.strip() and not line.startswith("#")}
    for name in [*policy["hold"], *policy["raise_ceiling"]]:
        assert name in requirements, f"{name} na política, mas não no requirements.txt"


def test_fix_excludes_compromised_versions(tmp_path):
    scan = _scan(pypi=[], debian={"fixes": []}, compromised=[
        {"package": "evil-pkg", "version": "1.0.1", "ids": ["GHSA-evil"], "exclude": ["1.0.1", "1.0.2"],
         "whole_package": False},
        {"package": "squat", "version": "0.1", "ids": ["MAL-1"], "exclude": [], "whole_package": True},
        {"package": "transitive-evil", "version": "2.0", "ids": ["MAL-2"], "exclude": ["2.0"],
         "whole_package": False},
        {"package": "pandas", "version": "2.2.3", "ids": ["MAL-3"], "exclude": ["2.2.3"],
         "whole_package": False}])
    vuln_fix.main(_files(tmp_path, [scan], {**POLICY, "min_severity": "CRITICAL",
                                            "accept": [{"id": "MAL-2", "until": "2099-01-01"}]}))
    requirements = (tmp_path / "requirements.txt").read_text()
    assert "evil-pkg>=1.0,!=1.0.1,!=1.0.2" in requirements
    assert "transitive-evil!=2.0" in requirements, "comprometido ignora severidade e aceite"
    outputs = _outputs(tmp_path)
    assert outputs["compromised"] == "4" and outputs["changed"] == "true"
    issue = (tmp_path / "issue.md").read_text()
    assert "Dependência comprometida" in issue and "remover da imagem" in issue
    assert "⛔ `pandas` 2.2.3 (MAL-3): congelado pela política" in issue


def test_fix_does_nothing_when_osv_was_unavailable(tmp_path):
    vuln_fix.main(_files(tmp_path, [_scan(status="unavailable", error="503")]))
    assert (tmp_path / "requirements.txt").read_text() == REQUIREMENTS
    assert _outputs(tmp_path) == {"changed": "false", "fixes": "0", "compromised": "0", "manual": "0",
                                  "status": "unavailable"}
    assert "Base OSV indisponível" in (tmp_path / "issue.md").read_text()


def test_fix_rejects_unexpected_version_strings(tmp_path):
    scan = _scan(debian={"fixes": []}, pypi=[_pkg("urllib3", "2.5.0", _vuln("X", "HIGH", "2.6.0\nmalicious==1"))])
    vuln_fix.main(_files(tmp_path, [scan]))
    assert (tmp_path / "requirements.txt").read_text() == REQUIREMENTS
    assert "formato inesperado" in (tmp_path / "issue.md").read_text()


def test_dockerfile_has_the_security_refresh_before_the_first_runtime_apt():
    text = (ROOT / "Dockerfile.trixie").read_text()
    runtime = text[text.index("FROM debian:trixie-slim\n", text.index("STAGE 2")):]
    arg = re.search(r'^ARG SECURITY_REFRESH="(?:[0-9a-f]{12})?"$', runtime, re.M)
    assert arg is not None
    first_apt = runtime.index("RUN apt-get update")
    assert arg.start() < first_apt, "o valor novo precisa invalidar o cache do primeiro apt do runtime"
    assert "apt-get upgrade -y" in runtime[first_apt:runtime.index("\n\n", first_apt)], \
        "o rebuild precisa trazer também as correções dos pacotes da base"
    assert vuln_fix.apply_dockerfile(text, "abc").count('ARG SECURITY_REFRESH="abc"') == 1


def test_requirements_parse_with_the_fix_regex():
    for line in (ROOT / "requirements.txt").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            match = vuln_fix.REQUIREMENT.match(line.strip())
            assert match, line
            vuln_fix._parse_spec(match["spec"])


# --- workflows -------------------------------------------------------------------------------------------------

def test_security_workflow_runs_daily_on_both_architectures():
    workflow = _workflow("security.yml")
    assert "schedule" in workflow["on"] and "workflow_dispatch" in workflow["on"]
    assert workflow["permissions"] == {"contents": "read"}, "escrita só no job que corrige"
    runners = {i["arch"]: i["runner"] for i in workflow["jobs"]["scan"]["strategy"]["matrix"]["include"]}
    assert runners == {"amd64": "ubuntu-latest", "arm64": "ubuntu-24.04-arm"}
    assert "permissions" not in workflow["jobs"]["scan"]
    scan_run = "\n".join(s.get("run", "") for s in workflow["jobs"]["scan"]["steps"])
    assert "scripts/vuln-scan.py" in scan_run and "--fail-on none" in scan_run


def test_security_workflow_opens_a_pr_and_never_merges_or_publishes():
    workflow = _workflow("security.yml")
    fix = workflow["jobs"]["fix"]
    assert "refs/heads/main" in fix["if"]
    assert fix["permissions"] == {"contents": "write", "pull-requests": "write", "issues": "write",
                                  "actions": "write"}
    text = (WORKFLOWS / "security.yml").read_text()
    assert "scripts/vuln-fix.py" in text
    assert "git add requirements.txt Dockerfile.trixie" in text, "o bot só mexe nesses dois arquivos"
    assert "actions/workflows/ci.yml/dispatches" in text, "PR do GITHUB_TOKEN não dispara o CI sozinho"
    for forbidden in ("/merge", "docker push", "packages: write", "build-push-ghcr.yml/dispatches", "HEAD:main",
                      "HEAD:refs/heads/main"):
        assert forbidden not in text, forbidden
    steps = [s["name"] for s in fix["steps"]]
    assert steps[-1] == "Fail on compromised dependency"


@pytest.mark.parametrize("name, job, image, before", [
    ("ci.yml", "image", "rpa-worker:ci", None),
    ("build-push-ghcr.yml", "build-and-push", "rpa-worker:candidate", "docker push"),
])
def test_ci_and_release_block_compromised_dependencies(name, job, image, before):
    steps = _workflow(name)["jobs"][job]["steps"]
    gate = next(i for i, s in enumerate(steps) if "scripts/test-image.sh" in s.get("run", ""))
    scan = next(i for i, s in enumerate(steps) if "scripts/vuln-scan.py" in s.get("run", ""))
    run = steps[scan]["run"]
    assert gate < scan and image in run
    assert "--fail-on compromised" in run and "--allow-unavailable" in run
    assert not steps[scan].get("continue-on-error") and "if" not in steps[scan]
    if before:
        push = next(i for i, s in enumerate(steps) if before in s.get("run", ""))
        assert scan < push, "dependência comprometida não pode ser publicada"


def test_gate_runs_the_script_compatibility_scenario():
    gate = (ROOT / "scripts" / "test-image.sh").read_text()
    assert "/repo/tests/image/test_python_compat.py /repo/tests/image/compat" in gate
    assert ":scenario_python_compat\"" in gate
    assert (ROOT / "tests" / "image" / "compat" / "README.md").is_file()


def test_scripts_are_executable():
    import os
    for name in ("vuln-scan.py", "vuln-fix.py"):
        assert os.access(ROOT / "scripts" / name, os.X_OK), name


def test_last_affected_is_solved_by_a_higher_target(tmp_path):
    """Aviso sem "fixed", só "last_affected" (ex.: PYSEC-2025-183 no PyJWT 2.10.1): a versão-alvo de outro aviso
    acima dele resolve; sozinho, vai para a issue dizendo que qualquer versão acima resolve."""
    record = {"affected": [{"package": {"name": "PyJWT", "ecosystem": "PyPI"},
                            "ranges": [{"type": "ECOSYSTEM",
                                        "events": [{"introduced": "0"}, {"last_affected": "2.10.1"}]}]}]}
    assert vuln_scan.last_affected(record, "pyjwt", "PyPI", "2.10.1", vuln_scan.pypi_compare) == "2.10.1"
    assert vuln_scan.last_affected(record, "pyjwt", "PyPI", "2.11", vuln_scan.pypi_compare) is None
    disputed = {**_vuln("PYSEC-jwt", "HIGH", None), "last_affected": "2.10.1"}
    scan = _scan(debian={"fixes": []}, pypi=[_pkg("PyJWT", "2.10.1", _vuln("GHSA-jwt-c", "CRITICAL", "2.12.0"),
                                                  disputed),
                                             _pkg("urllib3", "2.5.0", {**_vuln("PYSEC-u", "HIGH", None),
                                                                       "last_affected": "2.5.0"})])
    vuln_fix.main(_files(tmp_path, [scan]))
    issue = (tmp_path / "issue.md").read_text()
    assert "PYSEC-jwt" not in issue
    assert "PYSEC-u (afetado até 2.5.0: qualquer versão acima resolve)" in issue
