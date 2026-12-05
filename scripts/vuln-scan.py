#!/usr/bin/env python3
"""Vulnerabilidades e dependências comprometidas numa imagem do worker (base OSV, sem scanner de terceiros).

Inventário (``docker run --entrypoint /bin/bash``: nada do entrypoint roda, nada é instalado):

- pacotes Debian (dpkg), pelo pacote fonte, que é como o OSV registra;
- pacotes Python da venv (``/opt/venv``);
- o que o apt já tem mais novo em trixie/trixie-security (``apt list --upgradable``; ``--no-apt`` pula).

Consulta a base OSV (https://osv.dev: avisos do Debian, GitHub, PyPA e pacotes maliciosos da OpenSSF) e classifica:

- **comprometido**: aviso de pacote malicioso (``MAL-...``, inclusive como alias) na versão instalada;
- **corrigível**: Python com versão corrigida publicada; Debian com a versão corrigida já disponível no apt;
- **sem correção**: o resto (no Debian, só a contagem: a maioria é "unimportant"/"no-dsa").

Fora da cobertura: Chrome, Firefox, drivers e o JRE do PJeOffice (binários com versão fixa no Dockerfile.trixie).

Saídas: ``--json`` (plano para ``scripts/vuln-fix.py``), ``--markdown`` (resumo). Exit code: 0 nada a reprovar,
1 condição de ``--fail-on`` encontrada, 2 erro de uso/inventário, 3 OSV indisponível (``--allow-unavailable``
transforma em aviso com exit 0: uma queda do OSV não segura o release).

    scripts/vuln-scan.py --image ghcr.io/nailtongomes/rpa-worker-selenium:latest --markdown -
    scripts/vuln-scan.py --image rpa-worker:ci --no-apt --fail-on compromised --allow-unavailable
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

OSV_URL = "https://api.osv.dev"
BATCH = 1000          # limite de consultas por querybatch
WORKERS = 8           # detalhes dos avisos em paralelo
TABLE_ROWS = 40       # linhas por tabela no markdown
COVERAGE_NOTE = ("Fora da cobertura: Chrome, Firefox, drivers e o JRE do PJeOffice "
                 "(versões fixas no `Dockerfile.trixie`, atualizadas à mão).")

# Roda dentro da imagem. Seções separadas por "##"; LC_ALL=C para o apt responder em inglês.
INVENTORY_SCRIPT = r"""
echo '##os'; . /etc/os-release; echo "${VERSION_ID:-}"
echo '##dpkg'
dpkg-query -W -f='${db:Status-Abbrev}\t${binary:Package}\t${Version}\t${source:Package}\t${source:Version}\n'
echo '##pip'
if [ -x /opt/venv/bin/python ]; then
  /opt/venv/bin/python -m pip list --format=json --disable-pip-version-check 2>/dev/null || echo '[]'
else
  echo '[]'
fi
if [ "${VULN_APT:-1}" = "1" ]; then
  echo '##apt'
  if apt-get update -qq >/dev/null 2>&1; then apt list --upgradable 2>/dev/null; else echo '!unavailable'; fi
fi
"""

APT_LINE = re.compile(r"^(?P<name>[^/\s]+)/\S+\s+(?P<candidate>\S+)\s+\S+\s+\[upgradable from: (?P<installed>[^\]\s]+)\]")


class OsvUnavailable(RuntimeError):
    """A base OSV não respondeu (rede, 5xx): o resultado seria incompleto."""


# --- versões ---------------------------------------------------------------------------------------------

def _dpkg_order(char: str) -> int:
    if char == "~":
        return -1
    if char.isdigit():
        return 0
    if char.isalpha():
        return ord(char)
    return ord(char) + 256


def _dpkg_part(a: str, b: str) -> int:
    """Comparação de uma parte (upstream ou revisão) pelo algoritmo do dpkg."""
    i = j = 0
    while i < len(a) or j < len(b):
        first_diff = 0
        while (i < len(a) and not a[i].isdigit()) or (j < len(b) and not b[j].isdigit()):
            ac = _dpkg_order(a[i]) if i < len(a) and not a[i].isdigit() else 0
            bc = _dpkg_order(b[j]) if j < len(b) and not b[j].isdigit() else 0
            if ac != bc:
                return ac - bc
            i += 1
            j += 1
        while i < len(a) and a[i] == "0":
            i += 1
        while j < len(b) and b[j] == "0":
            j += 1
        while i < len(a) and a[i].isdigit() and j < len(b) and b[j].isdigit():
            if not first_diff:
                first_diff = ord(a[i]) - ord(b[j])
            i += 1
            j += 1
        if i < len(a) and a[i].isdigit():
            return 1
        if j < len(b) and b[j].isdigit():
            return -1
        if first_diff:
            return first_diff
    return 0


def _dpkg_split(version: str) -> tuple[int, str, str]:
    epoch, _, rest = version.rpartition(":") if ":" in version else ("0", "", version)
    upstream, _, revision = rest.rpartition("-") if "-" in rest else (rest, "", "0")
    return int(epoch or 0), upstream, revision


def dpkg_compare(a: str, b: str) -> int:
    """<0, 0 ou >0, como ``dpkg --compare-versions``."""
    ea, ua, ra = _dpkg_split(a)
    eb, ub, rb = _dpkg_split(b)
    if ea != eb:
        return ea - eb
    return _dpkg_part(ua, ub) or _dpkg_part(ra, rb)


_PRE = {"dev": -4, "a": -3, "alpha": -3, "b": -2, "beta": -2, "c": -1, "rc": -1, "pre": -1, "preview": -1}


def _pep440_key(version: str):
    """Chave aproximada do PEP 440 para quando o ``packaging`` não estiver instalado."""
    v = version.lower().split("+", 1)[0].lstrip("v")
    v = v.split("!", 1)[-1]
    match = re.match(r"(\d+(?:\.\d+)*)(.*)", v)
    if not match:
        return ((0,), 0, 0)
    release = [int(x) for x in match.group(1).split(".")]
    while len(release) > 1 and release[-1] == 0:
        release.pop()
    tail = match.group(2)
    kind = 0
    number = 0
    tag = re.search(r"(dev|alpha|beta|preview|pre|rc|post|a|b|c)\.?(\d*)", tail)
    if tag:
        kind = 1 if tag.group(1) == "post" else _PRE[tag.group(1)]
        number = int(tag.group(2) or 0)
    return (tuple(release), kind, number)


try:  # o packaging vem com o pytest e com o pip; se faltar, a chave aproximada resolve
    from packaging.version import InvalidVersion, Version
except ImportError:  # pragma: no cover - depende do ambiente
    Version = None


def pypi_compare(a: str, b: str) -> int:
    if Version is not None:
        try:
            va, vb = Version(a), Version(b)
            return (va > vb) - (va < vb)
        except InvalidVersion:
            pass
    ka, kb = _pep440_key(a), _pep440_key(b)
    return (ka > kb) - (ka < kb)


def normalize(name: str) -> str:
    """Nome de pacote Python normalizado (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


# --- inventário ------------------------------------------------------------------------------------------

def parse_inventory(text: str) -> dict:
    """Saída do INVENTORY_SCRIPT -> {os, dpkg: [...], pip: [...], apt: [...] | None}."""
    sections: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        if line.startswith("##") and line[2:].strip() in ("os", "dpkg", "pip", "apt"):
            current = line[2:].strip()
            sections[current] = []
        elif current:
            sections[current].append(line)
    if "dpkg" not in sections or "pip" not in sections:
        raise ValueError("inventário incompleto (faltam as seções dpkg/pip)")

    dpkg = []
    for line in sections["dpkg"]:
        parts = line.split("\t")
        if len(parts) != 5 or len(parts[0]) < 2 or parts[0][1] != "i":
            continue  # só pacotes instalados
        _, binary, version, source, source_version = parts
        dpkg.append({"binary": binary.split(":", 1)[0], "version": version,
                     "source": source or binary.split(":", 1)[0], "source_version": source_version or version})

    pip_text = "\n".join(sections["pip"]).strip() or "[]"
    pip = [{"name": p["name"], "version": p["version"]} for p in json.loads(pip_text)]

    apt = None
    if "apt" in sections and "!unavailable" not in sections["apt"]:
        apt = []
        for line in sections["apt"]:
            match = APT_LINE.match(line)
            if match:
                apt.append({"binary": match["name"].split(":", 1)[0], "candidate": match["candidate"],
                            "installed": match["installed"]})
    os_version = next((line.strip() for line in sections.get("os", []) if line.strip()), "")
    return {"os": os_version, "dpkg": dpkg, "pip": pip, "apt": apt}


def collect_inventory(image: str, apt: bool = True, docker: str = "docker") -> dict:
    command = [docker, "run", "--rm", "--entrypoint", "/bin/bash", "-e", "LC_ALL=C", "-e", "LANG=C",
               "-e", f"VULN_APT={1 if apt else 0}", image, "-c", INVENTORY_SCRIPT]
    result = subprocess.run(command, capture_output=True, text=True, timeout=600, check=False)
    if result.returncode != 0:
        raise ValueError(f"inventário de {image} falhou (exit {result.returncode}): {result.stderr.strip()[-400:]}")
    inventory = parse_inventory(result.stdout)
    arch = subprocess.run([docker, "image", "inspect", "--format", "{{.Architecture}}", image],
                          capture_output=True, text=True, check=False).stdout.strip()
    inventory.update(image=image, arch=arch or "?")
    return inventory


# --- OSV -------------------------------------------------------------------------------------------------

class Osv:
    def __init__(self, base_url: str = OSV_URL, timeout: float = 30, retries: int = 3):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.retries = retries
        self.cache: dict[str, dict] = {}

    def _request(self, path: str, payload: dict | None = None) -> dict:
        data = json.dumps(payload).encode() if payload is not None else None
        last = None
        for attempt in range(self.retries):
            request = urllib.request.Request(self.base_url + path, data=data, method="POST" if data else "GET",
                                             headers={"Content-Type": "application/json",
                                                      "User-Agent": "rpa-worker-selenium-vuln-scan"})
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.load(response)
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    return {}
                last = exc
                if exc.code < 500 and exc.code != 429:
                    break
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                last = exc
            if attempt + 1 < self.retries:
                time.sleep(min(2 ** attempt, 8))
        raise OsvUnavailable(f"{path}: {type(last).__name__}: {last}")

    def query_batch(self, queries: list[dict]) -> list[list[str]]:
        """Ids dos avisos de cada consulta (com a paginação de cada uma)."""
        ids: list[list[str]] = []
        for start in range(0, len(queries), BATCH):
            chunk = queries[start:start + BATCH]
            results = self._request("/v1/querybatch", {"queries": chunk}).get("results", [])
            if len(results) != len(chunk):
                raise OsvUnavailable("/v1/querybatch: resposta com tamanho diferente da consulta")
            for query, result in zip(chunk, results):
                found = [v["id"] for v in result.get("vulns", [])]
                token = result.get("next_page_token")
                while token:
                    page = self._request("/v1/querybatch", {"queries": [{**query, "page_token": token}]})
                    page = (page.get("results") or [{}])[0]
                    found += [v["id"] for v in page.get("vulns", [])]
                    token = page.get("next_page_token")
                ids.append(found)
        return ids

    def vulns(self, ids) -> dict[str, dict]:
        missing = sorted({i for i in ids if i not in self.cache})
        with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
            for vuln_id, record in zip(missing, pool.map(lambda i: self._request(f"/v1/vulns/{i}"), missing)):
                self.cache[vuln_id] = record or {"id": vuln_id}
        return {i: self.cache[i] for i in ids}


# --- análise ---------------------------------------------------------------------------------------------

def is_malicious(record: dict) -> bool:
    return any(i.startswith("MAL-") for i in [record.get("id", ""), *record.get("aliases", [])])


LEVELS = ("LOW", "MODERATE", "HIGH", "CRITICAL")
_LEVEL_ALIASES = {"MEDIUM": "MODERATE", "IMPORTANT": "HIGH", "UNIMPORTANT": "LOW", "NEGLIGIBLE": "LOW"}
_CVSS3 = {"AV": {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2}, "AC": {"L": 0.77, "H": 0.44},
          "UI": {"N": 0.85, "R": 0.62}, "CIA": {"H": 0.56, "L": 0.22, "N": 0.0}}


def level_rank(level: str) -> int:
    """LOW=0 ... CRITICAL=3; desconhecido = -1."""
    level = _LEVEL_ALIASES.get(str(level).upper(), str(level).upper())
    return LEVELS.index(level) if level in LEVELS else -1


def _roundup(value: float) -> float:
    integer = round(value * 100000)
    return integer / 100000.0 if integer % 10000 == 0 else (integer // 10000 + 1) / 10.0


def cvss3_score(vector: str) -> float | None:
    """Nota base de um vetor CVSS 3.x (especificação do FIRST); None se o vetor não for 3.x válido."""
    if not vector.startswith("CVSS:3"):
        return None
    try:
        m = dict(part.split(":", 1) for part in vector.split("/")[1:])
        changed = m["S"] == "C"
        pr = {"N": 0.85, "L": 0.68 if changed else 0.62, "H": 0.5 if changed else 0.27}[m["PR"]]
        iss = 1 - (1 - _CVSS3["CIA"][m["C"]]) * (1 - _CVSS3["CIA"][m["I"]]) * (1 - _CVSS3["CIA"][m["A"]])
        impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15 if changed else 6.42 * iss
        exploitability = 8.22 * _CVSS3["AV"][m["AV"]] * _CVSS3["AC"][m["AC"]] * pr * _CVSS3["UI"][m["UI"]]
    except (KeyError, ValueError):
        return None
    if impact <= 0:
        return 0.0
    total = 1.08 * (impact + exploitability) if changed else impact + exploitability
    return _roundup(min(total, 10))


def severity(record: dict) -> str:
    """LOW/MODERATE/HIGH/CRITICAL (GitHub; senão a nota CVSS 3; senão a urgência do Debian) ou "—"."""
    level = (record.get("database_specific") or {}).get("severity")
    if level and level_rank(level) >= 0:
        return LEVELS[level_rank(level)]
    for item in record.get("severity") or []:
        score = cvss3_score(item.get("score", ""))
        if score is not None and score > 0:
            return "CRITICAL" if score >= 9 else "HIGH" if score >= 7 else "MODERATE" if score >= 4 else "LOW"
    for affected in record.get("affected", []):
        urgency = str((affected.get("ecosystem_specific") or {}).get("urgency") or "").rstrip("*").upper()
        if level_rank(urgency) >= 0:
            return LEVELS[level_rank(urgency)]
    return "—"


def _affected_entries(record: dict, name: str, ecosystem: str):
    for affected in record.get("affected", []):
        package = affected.get("package") or {}
        same_name = (normalize(package.get("name", "")) == normalize(name) if ecosystem == "PyPI"
                     else package.get("name") == name)
        if same_name and package.get("ecosystem") == ecosystem:
            yield affected


def fixed_version(record: dict, name: str, ecosystem: str, version: str, compare) -> str | None:
    """Menor versão corrigida do intervalo que contém ``version`` (None: sem correção publicada)."""
    best = None
    for affected in _affected_entries(record, name, ecosystem):
        for rng in affected.get("ranges", []):
            if rng.get("type") not in ("ECOSYSTEM", "SEMVER"):
                continue
            introduced = None
            for event in rng.get("events", []):
                if "introduced" in event:
                    introduced = event["introduced"]
                elif introduced is not None and ("fixed" in event or "last_affected" in event):
                    start_ok = introduced == "0" or compare(version, introduced) >= 0
                    if "fixed" in event:
                        fix = event["fixed"]
                        if start_ok and compare(version, fix) < 0 and (best is None or compare(fix, best) < 0):
                            best = fix
                    introduced = None
    return best


def last_affected(record: dict, name: str, ecosystem: str, version: str, compare) -> str | None:
    """Última versão afetada do intervalo que contém ``version`` (aviso sem "fixed": qualquer versão acima resolve)."""
    for affected in _affected_entries(record, name, ecosystem):
        for rng in affected.get("ranges", []):
            if rng.get("type") not in ("ECOSYSTEM", "SEMVER"):
                continue
            introduced = None
            for event in rng.get("events", []):
                if "introduced" in event:
                    introduced = event["introduced"]
                elif introduced is not None and ("fixed" in event or "last_affected" in event):
                    start_ok = introduced == "0" or compare(version, introduced) >= 0
                    last = event.get("last_affected")
                    if last and start_ok and compare(version, last) <= 0:
                        return last
                    introduced = None
    return None


def affected_versions(record: dict, name: str, ecosystem: str) -> list[str]:
    versions: list[str] = []
    for affected in _affected_entries(record, name, ecosystem):
        versions += affected.get("versions", [])
    return versions


def whole_package_malicious(record: dict, name: str) -> bool:
    """Pacote malicioso por inteiro (typosquat): intervalo aberto desde 0, sem lista finita de versões."""
    for affected in _affected_entries(record, name, "PyPI"):
        for rng in affected.get("ranges", []):
            events = rng.get("events", [])
            if events and events[0].get("introduced") == "0" and not any(
                    "fixed" in e or "last_affected" in e for e in events):
                return True
    return False


def _dedupe(records: list[dict]) -> list[dict]:
    """Um aviso por problema (GHSA, PYSEC e CVE costumam ser aliases uns dos outros)."""
    order = {"GHSA": 0, "PYSEC": 1, "MAL": 2}
    kept, seen = [], set()
    for record in sorted(records, key=lambda r: (order.get(r.get("id", "").split("-")[0], 9), r.get("id", ""))):
        names = {record.get("id", ""), *record.get("aliases", [])}
        if names & seen:
            continue
        seen |= names
        kept.append(record)
    return kept


def analyze_pypi(packages: list[dict], osv: Osv) -> tuple[list[dict], list[dict]]:
    """-> (vulneráveis, comprometidos)."""
    if not packages:
        return [], []
    queries = [{"package": {"name": p["name"], "ecosystem": "PyPI"}, "version": p["version"]} for p in packages]
    ids = osv.query_batch(queries)
    details = osv.vulns({i for found in ids for i in found})
    vulnerable, compromised = [], []
    for package, found in zip(packages, ids):
        if not found:
            continue
        name, version = package["name"], package["version"]
        records = [details[i] for i in found]
        malicious = [r for r in records if is_malicious(r)]
        if malicious:
            exclude = sorted({v for r in malicious for v in affected_versions(r, name, "PyPI")} | {version},
                             key=lambda v: _pep440_key(v))
            whole = any(whole_package_malicious(r, name) for r in malicious)
            compromised.append({"package": name, "version": version,
                                "ids": sorted({r.get("id", "") for r in malicious}),
                                "summary": malicious[0].get("summary", ""),
                                "exclude": [] if whole else exclude, "whole_package": whole})
        vulns = []
        for record in _dedupe([r for r in records if not is_malicious(r)]):
            vulns.append({"id": record.get("id", ""), "aliases": record.get("aliases", []),
                          "severity": severity(record), "summary": (record.get("summary") or "")[:160],
                          "fixed": fixed_version(record, name, "PyPI", version, pypi_compare),
                          "last_affected": last_affected(record, name, "PyPI", version, pypi_compare)})
        if not vulns:
            continue
        fixes = [v["fixed"] for v in vulns if v["fixed"]]
        target = None
        for fix in fixes:
            if target is None or pypi_compare(fix, target) > 0:
                target = fix
        unfixed = [v["id"] for v in vulns if not v["fixed"]
                   and not (target and v["last_affected"] and pypi_compare(target, v["last_affected"]) > 0)]
        vulnerable.append({"package": name, "version": version, "vulns": vulns, "target": target,
                           "unfixed": unfixed})
    return vulnerable, compromised


def _source_candidate(binary_candidate: str) -> str:
    """Versão fonte provável do candidato do apt (o sufixo de binNMU "+bN" não existe no pacote fonte)."""
    return re.sub(r"\+b\d+$", "", binary_candidate)


def analyze_debian(inventory: dict, osv: Osv) -> dict:
    ecosystem = f"Debian:{inventory.get('os') or '13'}"
    sources: dict[str, str] = {}
    by_binary: dict[str, dict] = {}
    for package in inventory["dpkg"]:
        sources.setdefault(package["source"], package["source_version"])
        by_binary[package["binary"]] = package
    names = sorted(sources)
    ids = osv.query_batch([{"package": {"name": n, "ecosystem": ecosystem}, "version": sources[n]} for n in names])
    found = {n: i for n, i in zip(names, ids) if i}
    report = {"ecosystem": ecosystem, "sources": len(names), "vulnerable_sources": len(found),
              "vulns": sum(len(i) for i in found.values()), "apt_checked": inventory.get("apt") is not None,
              "fixes": []}
    if inventory.get("apt") is None:
        return report

    candidates: dict[str, str] = {}
    for item in inventory["apt"]:
        package = by_binary.get(item["binary"])
        if not package or package["source"] not in found:
            continue
        candidate = _source_candidate(item["candidate"])
        current = candidates.get(package["source"])
        if current is None or dpkg_compare(candidate, current) > 0:
            candidates[package["source"]] = candidate

    details = osv.vulns({i for name in candidates for i in found[name]})
    for name, candidate in sorted(candidates.items()):
        levels = {}
        for vuln_id in found[name]:
            record = details[vuln_id]
            fix = fixed_version(record, name, ecosystem, sources[name], dpkg_compare)
            if fix and dpkg_compare(candidate, fix) >= 0:
                levels[vuln_id] = severity(record)
        if levels:
            worst = max(levels.values(), key=level_rank)
            report["fixes"].append({"source": name, "installed": sources[name], "candidate": candidate,
                                    "ids": sorted(levels), "levels": levels, "severity": worst})
    return report


def scan(inventory: dict, osv: Osv) -> dict:
    result = {"image": inventory.get("image", "?"), "arch": inventory.get("arch", "?"), "status": "ok",
              "pypi": [], "compromised": [], "debian": None, "error": ""}
    try:
        result["pypi"], result["compromised"] = analyze_pypi(inventory["pip"], osv)
        result["debian"] = analyze_debian(inventory, osv)
    except OsvUnavailable as exc:
        result.update(status="unavailable", error=str(exc))
    return result


# --- relatório -------------------------------------------------------------------------------------------

def _cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def markdown(result: dict) -> str:
    lines = [f"### 🛡️ Vulnerabilidades: `{_cell(result['image'])}` ({_cell(result['arch'])})", ""]
    if result["status"] != "ok":
        lines += [f"- ⚠️ Base OSV indisponível: resultado incompleto (`{_cell(result['error'][:200])}`)", ""]
    compromised = result["compromised"]
    if compromised:
        lines += [f"- ⛔ **Dependência comprometida: {len(compromised)}** (aviso de pacote malicioso)", "",
                  "| Pacote | Versão | Avisos | Correção |", "|---|---|---|---|"]
        for item in compromised:
            fix = ("remover o pacote (malicioso em todas as versões)" if item["whole_package"]
                   else "excluir " + ", ".join(f"`!={v}`" for v in item["exclude"]))
            lines.append(f"| {_cell(item['package'])} | {_cell(item['version'])} | {_cell(', '.join(item['ids']))} "
                         f"| {_cell(fix)} |")
        lines.append("")
    else:
        lines.append("- ✅ Nenhuma dependência comprometida")

    pypi = result["pypi"]
    fixable = [p for p in pypi if p["target"]]
    lines.append(f"- Python: {len(pypi)} pacote(s) com aviso, {len(fixable)} com versão corrigida")
    if pypi:
        lines += ["", "| Pacote | Instalada | Corrige em | Avisos |", "|---|---|---|---|"]
        for item in pypi[:TABLE_ROWS]:
            ids = ", ".join(f"{v['id']} ({v['severity']})" for v in item["vulns"])
            lines.append(f"| {_cell(item['package'])} | {_cell(item['version'])} | {_cell(item['target'] or '—')} "
                         f"| {_cell(ids)} |")
        lines.append("")

    debian = result["debian"]
    if debian:
        line = (f"- Debian ({debian['ecosystem']}): {debian['vulnerable_sources']} de {debian['sources']} pacote(s) "
                f"fonte com aviso ({debian['vulns']} aviso(s), a maioria sem correção no Debian)")
        lines.append(line)
        if not debian["apt_checked"]:
            lines.append("  - correções disponíveis no apt: não conferidas (`--no-apt`)")
        elif debian["fixes"]:
            lines += [f"  - **{len(debian['fixes'])} com correção já no apt** (rebuild com `apt-get upgrade` corrige)",
                      "", "| Pacote fonte | Instalada | No apt | Pior | Avisos corrigidos |", "|---|---|---|---|---|"]
            for item in debian["fixes"][:TABLE_ROWS]:
                ids = ", ".join(item["ids"][:6]) + (f" (+{len(item['ids']) - 6})" if len(item["ids"]) > 6 else "")
                lines.append(f"| {_cell(item['source'])} | {_cell(item['installed'])} | {_cell(item['candidate'])} "
                             f"| {_cell(item['severity'])} | {_cell(ids)} |")
            lines.append("")
        else:
            lines.append("  - nenhuma correção esperando no apt")
    lines += [f"- {COVERAGE_NOTE}", ""]
    return "\n".join(lines)


def should_fail(result: dict, fail_on: str) -> bool:
    if fail_on == "compromised":
        return bool(result["compromised"])
    if fail_on == "fixable":
        return bool(result["compromised"] or any(p["target"] for p in result["pypi"])
                    or (result["debian"] and result["debian"]["fixes"]))
    return False


def _write(path: str, text: str) -> None:
    if path == "-":
        sys.stdout.write(text)
    else:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text, encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--image", help="imagem local a inventariar (docker run)")
    source.add_argument("--inventory", type=Path, help="inventário salvo antes (--save-inventory)")
    parser.add_argument("--save-inventory", type=Path)
    parser.add_argument("--no-apt", action="store_true", help="não pergunta ao apt o que já tem correção")
    parser.add_argument("--osv-url", default=OSV_URL)
    parser.add_argument("--json", help="resultado completo (entrada do scripts/vuln-fix.py)")
    parser.add_argument("--markdown", help="resumo em markdown ('-' = saída padrão)")
    parser.add_argument("--fail-on", choices=("none", "compromised", "fixable"), default="compromised")
    parser.add_argument("--allow-unavailable", action="store_true",
                        help="OSV fora do ar vira aviso (exit 0) em vez de exit 3")
    args = parser.parse_args(argv)

    try:
        if args.image:
            inventory = collect_inventory(args.image, apt=not args.no_apt)
        else:
            inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 2
    if args.save_inventory:
        _write(str(args.save_inventory), json.dumps(inventory, indent=1))

    result = scan(inventory, Osv(args.osv_url))
    if args.json:
        _write(args.json, json.dumps(result, indent=1, ensure_ascii=False))
    text = markdown(result)
    if args.markdown:
        _write(args.markdown, text)
    if args.markdown != "-":
        print(text)

    if result["status"] != "ok":
        print(f"⚠️  base OSV indisponível: {result['error']}", file=sys.stderr)
        if not args.allow_unavailable:
            return 3
    if should_fail(result, args.fail_on):
        for item in result["compromised"]:
            print(f"::error::dependência comprometida: {item['package']} {item['version']} "
                  f"({', '.join(item['ids'])})")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
