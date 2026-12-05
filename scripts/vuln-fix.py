#!/usr/bin/env python3
"""Tenta corrigir na imagem o que ``scripts/vuln-scan.py`` achou, editando só ``requirements.txt`` e o
``ARG SECURITY_REFRESH`` do ``Dockerfile.trixie``. Quem valida é o CI do PR (build + portão); o merge é humano.

- Python com versão corrigida: ``==velha`` vira ``==corrigida``; ``>=``/sem versão ganha o piso ``>=corrigida``;
  dependência indireta entra na seção "Security floors" do ``requirements.txt``.
- Dependência comprometida (aviso ``MAL-``): as versões afetadas saem com ``!=versão``.
- Debian com correção já no apt e qualquer mudança acima: ``SECURITY_REFRESH`` recebe um valor novo, o que
  reconstrói o runtime (com ``apt-get upgrade``) e o ``pip install`` no CI e no release.

Política em ``scripts/vuln-policy.json``: só avisos a partir de ``min_severity`` (HIGH) contam; ``hold`` congela
pacotes (scripts antigos); ``raise_ceiling`` deixa um teto subir; ``accept`` aceita um aviso até uma data.
Dependência comprometida ignora a severidade e os aceites.

Fica para uma pessoa (vai para a issue): pacote congelado com aviso sério, versão corrigida acima de um teto,
pin que não é a versão que roda (outro pacote instala por cima), SeleniumBase (só depois do canário do nightly),
pacote malicioso por inteiro, aviso sério sem versão corrigida e aceite vencido.

    scripts/vuln-fix.py --scan vuln/amd64.json --scan vuln/arm64.json --pr-body pr.md --issue-body issue.md
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("vuln_scan", Path(__file__).resolve().parent / "vuln-scan.py")
vuln_scan = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vuln_scan)
pypi_compare, normalize = vuln_scan.pypi_compare, vuln_scan.normalize

SECTION = "# Security floors (scripts/vuln-fix.py): fixed versions of vulnerable dependencies"
# Instalados fora do requirements.txt, sempre na versão mais nova a cada build: basta reconstruir
REBUILD_ONLY = {"pip": "atualizado a cada build (pip install --upgrade pip)",
                "websockify": "instalado à parte (noVNC), na versão mais nova a cada build"}
MANUAL = {"seleniumbase": "fixo em ARG SELENIUMBASE_VERSION: suba o pin depois do canário do nightly"}
SAFE_VERSION = re.compile(r"^[0-9][0-9A-Za-z.+!_-]{0,63}$")
REQUIREMENT = re.compile(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?P<extras>\[[^\]]*\])?\s*(?P<spec>[^#;]*?)"
                         r"(?P<rest>\s*(?:;[^#]*)?(?:\s*#.*)?)$")
ARG_LINE = re.compile(r"^ARG SECURITY_REFRESH=.*$", re.MULTILINE)


def _parse_spec(spec: str) -> list[tuple[str, str]]:
    parts = []
    for item in (s.strip() for s in spec.split(",") if s.strip()):
        match = re.match(r"(===|==|!=|~=|>=|<=|>|<)\s*(\S+)$", item)
        if not match:
            raise ValueError(item)
        parts.append((match.group(1), match.group(2)))
    return parts


def _join_spec(parts: list[tuple[str, str]]) -> str:
    return ",".join(op + version for op, version in parts)


def new_spec(spec: str, installed: str, target: str | None, exclude: list[str],
             raise_ceiling: bool = False) -> tuple[str | None, str]:
    """Especificador corrigido -> (novo spec | None se precisa de gente, motivo).

    ``raise_ceiling``: um teto (``<X``) abaixo da versão corrigida sobe para a próxima major dela
    (``cryptography>=44,<47`` + 50.0.0 -> ``>=50.0.0,<51``); o CI do PR diz se isso gera conflito.
    """
    try:
        parts = _parse_spec(spec)
    except ValueError as exc:
        return None, f"especificador não reconhecido ({exc})"
    if target:
        for op, version in list(parts):
            if op in ("<", "<=") and pypi_compare(target, version) >= (0 if op == "<" else 1):
                if not raise_ceiling:
                    return None, f"versão corrigida {target} fora do teto `{op}{version}`"
                parts = [(o, v) for o, v in parts if o not in ("<", "<=")]
                parts.append(("<", str(int(re.match(r"\d+", target).group()) + 1)))
                parts = [(o, v) for o, v in parts if o not in (">=", ">")]
                parts.insert(0, (">=", target))
                break
            if op == "~=":
                return None, f"`~={version}` não acompanha a versão corrigida {target}"
        pins = [version for op, version in parts if op in ("==", "===")]
        if pins:
            if any(pypi_compare(p, installed) != 0 for p in pins):
                return None, f"o pin `=={pins[0]}` não é a versão que roda ({installed}): outro pacote instala por cima"
            parts = [(op, target if op in ("==", "===") else v) for op, v in parts]
        else:
            lower = [(op, v) for op, v in parts if op in (">=", ">")]
            if not (lower and any(pypi_compare(v, target) >= 0 for _, v in lower)):
                parts = [(op, v) for op, v in parts if op not in (">=", ">")]
                parts.insert(0, (">=", target))
    for version in exclude:
        pinned = [v for op, v in parts if op in ("==", "===")]
        if pinned and pypi_compare(pinned[0], version) == 0:
            return None, f"fixado na versão comprometida {version}"
        if ("!=", version) not in parts:
            parts.append(("!=", version))
    return _join_spec(parts), ""


def apply_requirements(text: str, changes: dict[str, dict]) -> tuple[str, list[str], list[str]]:
    """changes: nome normalizado -> {name, installed, target, exclude}. -> (texto, feitas, para gente)."""
    lines = text.splitlines()
    done, manual, pending = [], [], dict(changes)
    for index, line in enumerate(lines):
        match = REQUIREMENT.match(line.strip())
        if not match or line.lstrip().startswith("#"):
            continue
        key = normalize(match["name"])
        if key not in pending:
            continue
        change = pending.pop(key)
        spec, reason = new_spec(match["spec"], change["installed"], change["target"], change["exclude"],
                                change.get("raise_ceiling", False))
        if spec is None:
            manual.append(f"`{change['name']}` {change['installed']}: {reason}")
            continue
        updated = f"{match['name']}{match['extras'] or ''}{spec}{match['rest'] or ''}"
        if updated != line.strip():
            lines[index] = updated
            done.append(f"`{match['name']}`: `{line.strip()}` → `{updated}`")
    additions = []
    for change in pending.values():
        spec, reason = new_spec("", change["installed"], change["target"], change["exclude"])
        if spec is None:
            manual.append(f"`{change['name']}` {change['installed']}: {reason}")
            continue
        additions.append(f"{change['name']}{spec}")
        done.append(f"`{change['name']}` (dependência indireta): piso `{spec}`")
    if additions:
        if SECTION not in lines:
            lines += ["", SECTION]
        position = lines.index(SECTION) + 1
        while position < len(lines) and lines[position].strip() and not lines[position].startswith("#"):
            position += 1
        lines[position:position] = additions
    return "\n".join(lines) + "\n", done, manual


def merge_scans(scans: list[dict]) -> dict:
    """Junta amd64 e arm64: avisos por pacote (com severidade e correção), exclusões e correções do Debian."""
    plan = {"pypi": {}, "compromised": {}, "debian": {}, "images": [], "unavailable": []}
    for scan in scans:
        plan["images"].append(f"{scan.get('image', '?')} ({scan.get('arch', '?')})")
        if scan.get("status") != "ok":
            plan["unavailable"].append(f"{scan.get('image', '?')} ({scan.get('arch', '?')}): {scan.get('error', '')}")
            continue
        for item in scan.get("pypi", []):
            key = normalize(item["package"])
            entry = plan["pypi"].setdefault(key, {"name": item["package"], "installed": item["version"], "vulns": {}})
            for vuln in item.get("vulns", []):
                known = entry["vulns"].setdefault(vuln["id"], {**vuln})
                fix = vuln.get("fixed")
                if fix and (not known.get("fixed") or pypi_compare(fix, known["fixed"]) > 0):
                    known["fixed"] = fix
        for item in scan.get("compromised", []):
            key = normalize(item["package"])
            entry = plan["compromised"].setdefault(key, {"name": item["package"], "installed": item["version"],
                                                         "exclude": set(), "whole": False, "ids": set()})
            entry["exclude"] |= set(item.get("exclude", []))
            entry["whole"] = entry["whole"] or item.get("whole_package", False)
            entry["ids"] |= set(item.get("ids", []))
        for item in (scan.get("debian") or {}).get("fixes", []):
            plan["debian"].setdefault(item["source"], item)
    return plan


def load_policy(path: Path | None) -> dict:
    """scripts/vuln-policy.json (sem arquivo: só HIGH/CRITICAL, nada congelado)."""
    data = json.loads(path.read_text(encoding="utf-8")) if path and path.is_file() else {}
    minimum = str(data.get("min_severity", "HIGH")).upper()
    if vuln_scan.level_rank(minimum) < 0:
        raise SystemExit(f"min_severity inválido: {minimum}")
    accept = []
    for item in data.get("accept", []):
        try:
            accept.append({"id": item["id"], "until": dt.date.fromisoformat(item["until"]),
                           "reason": item.get("reason", "")})
        except (KeyError, TypeError, ValueError):
            raise SystemExit(f"accept inválido (precisa de id e until AAAA-MM-DD): {item}")
    return {"min_rank": vuln_scan.level_rank(minimum), "min_severity": minimum,
            "hold": {normalize(k): v for k, v in data.get("hold", {}).items()},
            "raise_ceiling": {normalize(k): v for k, v in data.get("raise_ceiling", {}).items()},
            "accept": accept}


def _accepted(policy: dict, names, today: dt.date, notes: list[str]) -> bool:
    for item in policy["accept"]:
        if item["id"] in names:
            if today <= item["until"]:
                return True
            note = f"aceite de `{item['id']}` venceu em {item['until'].isoformat()}: voltou a contar"
            if note not in notes:
                notes.append(note)
    return False


def serious(plan: dict, policy: dict, today: dt.date) -> tuple[dict, dict, list[str], int]:
    """Filtra pela política -> (pypi sério {key: {name, installed, target, unfixed, ids}}, debian sério,
    notas, quantos avisos ficaram de fora por severidade)."""
    notes, below = [], 0
    pypi = {}
    for key, entry in plan["pypi"].items():
        kept = []
        for vuln in entry["vulns"].values():
            if _accepted(policy, {vuln["id"], *vuln.get("aliases", [])}, today, notes):
                continue
            if vuln_scan.level_rank(vuln.get("severity", "—")) < policy["min_rank"]:
                below += 1
                continue
            kept.append(vuln)
        if not kept:
            continue
        target = None
        for vuln in kept:
            fix = vuln.get("fixed")
            if fix and (target is None or pypi_compare(fix, target) > 0):
                target = fix
        unfixed = []
        for vuln in kept:
            last = vuln.get("last_affected")
            if vuln.get("fixed") or (target and last and pypi_compare(target, last) > 0):
                continue  # corrigido, ou a versão-alvo já passou da última afetada
            unfixed.append(vuln["id"] + (f" (afetado até {last}: qualquer versão acima resolve)" if last else ""))
        pypi[key] = {"name": entry["name"], "installed": entry["installed"], "target": target,
                     "unfixed": sorted(unfixed),
                     "ids": [f"{v['id']} ({v.get('severity', '—')})" for v in kept]}
    debian = {}
    for source, item in plan["debian"].items():
        levels = item.get("levels") or {i: item.get("severity", "—") for i in item.get("ids", [])}
        hits = [i for i, level in levels.items()
                if not _accepted(policy, {i}, today, notes)
                and (vuln_scan.level_rank(level) >= policy["min_rank"] or i.startswith(("DSA-", "DLA-")))]
        if hits:
            debian[source] = {**item, "ids": sorted(hits)}
        else:
            below += len(levels)
    return pypi, debian, notes, below


def build_changes(plan: dict, pypi: dict, policy: dict) -> tuple[dict[str, dict], list[str], list[str]]:
    """-> (mudanças no requirements, só rebuild, para gente)."""
    changes, rebuild, manual = {}, [], []
    for key, entry in pypi.items():
        ids = ", ".join(entry["ids"])
        if key in policy["hold"]:
            manual.append(f"`{entry['name']}` {entry['installed']} congelado pela política ({policy['hold'][key]}): "
                          f"{ids}. Aceite com prazo em `accept` ou teste a versão {entry['target'] or 'nova'}")
            continue
        if entry["unfixed"]:
            manual.append(f"`{entry['name']}` {entry['installed']}: sem versão corrigida para "
                          + ", ".join(entry["unfixed"]))
        if not entry["target"]:
            continue
        if not SAFE_VERSION.match(entry["target"]):
            manual.append(f"`{entry['name']}`: versão corrigida em formato inesperado, conferir à mão")
        elif key in MANUAL:
            manual.append(f"`{entry['name']}` {entry['installed']} → {entry['target']}: {MANUAL[key]}")
        elif key in REBUILD_ONLY:
            rebuild.append(f"`{entry['name']}` {entry['installed']} → {entry['target']}: {REBUILD_ONLY[key]}")
        else:
            changes[key] = {"name": entry["name"], "installed": entry["installed"], "target": entry["target"],
                            "exclude": [], "raise_ceiling": key in policy["raise_ceiling"]}
    for key, entry in plan["compromised"].items():
        ids = ", ".join(sorted(entry["ids"]))
        if entry["whole"]:
            manual.append(f"⛔ `{entry['name']}` {entry['installed']} ({ids}): malicioso em todas as versões, "
                          "remover da imagem")
            continue
        exclude = sorted(v for v in entry["exclude"] if SAFE_VERSION.match(v))
        if key in MANUAL or key in REBUILD_ONLY or key in policy["hold"]:
            why = MANUAL.get(key) or REBUILD_ONLY.get(key) or f"congelado pela política ({policy['hold'][key]})"
            manual.append(f"⛔ `{entry['name']}` {entry['installed']} ({ids}): {why}")
            continue
        change = changes.setdefault(key, {"name": entry["name"], "installed": entry["installed"], "target": None,
                                          "exclude": [], "raise_ceiling": key in policy["raise_ceiling"]})
        change["exclude"] = exclude
    return changes, rebuild, manual


def refresh_token(changes: dict, rebuild: list[str], debian: dict) -> str:
    """Valor do SECURITY_REFRESH: o mesmo conjunto de correções dá o mesmo valor (nada de PR novo à toa)."""
    payload = {"pypi": sorted((k, v["target"] or "", sorted(v["exclude"])) for k, v in changes.items()),
               "rebuild": sorted(rebuild),
               "debian": sorted((k, v["candidate"]) for k, v in debian.items())}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:12]


def apply_dockerfile(text: str, token: str) -> str:
    if not ARG_LINE.search(text):
        raise SystemExit("Dockerfile sem `ARG SECURITY_REFRESH=`")
    return ARG_LINE.sub(f'ARG SECURITY_REFRESH="{token}"', text, count=1)


def _ids(ids, limit: int = 6) -> str:
    ids = sorted(ids)
    return ", ".join(ids[:limit]) + (f" (+{len(ids) - limit})" if len(ids) > limit else "")


def bodies(plan: dict, debian: dict, done: list[str], rebuild: list[str], manual: list[str], notes: list[str],
           below: int, policy: dict, token: str | None) -> tuple[str, str]:
    images = "\n".join(f"- `{i}`" for i in plan["images"])
    fixes = list(done)
    fixes += [f"{line} (só rebuild)" for line in rebuild]
    for source, item in sorted(debian.items()):
        fixes.append(f"Debian `{source}` {item['installed']} → {item['candidate']} ({_ids(item['ids'])})")
    threshold = (f"Política (`scripts/vuln-policy.json`): só avisos {policy['min_severity']} ou acima"
                 + (f"; {below} aviso(s) abaixo disso ficaram de fora" if below else "") + ".")
    pr = ["Correção automática da rotina de vulnerabilidades (`.github/workflows/security.yml`).", "",
          "**Imagens conferidas:**", images, "", threshold, "", "**O que este PR corrige:**"]
    pr += [f"- {line}" for line in fixes] or ["- (nada)"]
    if token:
        pr += ["", f"`ARG SECURITY_REFRESH=\"{token}\"` no `Dockerfile.trixie`: o build do CI e do release "
                   "reconstrói o runtime com `apt-get upgrade` e reinstala os pacotes Python."]
    if manual or notes:
        pr += ["", "**Fica para uma pessoa** (na issue da rotina):"] + [f"- {line}" for line in manual + notes]
    pr += ["", "O CI (build + portão nas duas arquiteturas, inclusive a compatibilidade dos scripts) foi disparado "
               "nesta branch. **Só faça o merge com o CI verde.** Se a versão nova quebrar scripts, não faça o merge: "
               "congele o pacote (`hold`) ou aceite o aviso com prazo (`accept`) em `scripts/vuln-policy.json` e "
               "veja as alternativas em `docs/VULNERABILITIES.md`.", "",
           "_Aberto por `scripts/vuln-fix.py`; o próximo run atualiza este PR se o conjunto de correções mudar._"]

    issue = ["A rotina de vulnerabilidades (`.github/workflows/security.yml`) achou algo que precisa de uma pessoa.",
             "", "**Imagens conferidas:**", images, "", threshold, ""]
    if plan["compromised"]:
        issue += ["### ⛔ Dependência comprometida", "",
                  "Aviso de pacote malicioso na versão que está na imagem publicada. O release e o CI já reprovam "
                  "imagens novas com ele; para a que está em produção, use o rollback das notas de um release "
                  "anterior se a versão afetada estiver nele.", ""]
        issue += [f"- `{e['name']}` {e['installed']}: {_ids(e['ids'])}" for e in plan["compromised"].values()]
        issue.append("")
    if manual or notes:
        issue += ["### Correção manual", ""] + [f"- {line}" for line in manual + notes] + [""]
    if plan["unavailable"]:
        issue += ["### Base OSV indisponível", ""] + [f"- {line}" for line in plan["unavailable"]] + [""]
    if fixes:
        issue += ["### Correções automáticas", ""] + [f"- {line}" for line in fixes] + [""]
    issue.append("_Esta issue é atualizada a cada run e fechada quando não houver mais nada a fazer._")
    return "\n".join(pr) + "\n", "\n".join(issue) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scan", action="append", type=Path, required=True, help="JSON do vuln-scan.py (repetível)")
    parser.add_argument("--requirements", type=Path, default=ROOT / "requirements.txt")
    parser.add_argument("--dockerfile", type=Path, default=ROOT / "Dockerfile.trixie")
    parser.add_argument("--policy", type=Path, default=ROOT / "scripts" / "vuln-policy.json")
    parser.add_argument("--today", type=dt.date.fromisoformat, default=dt.date.today(),
                        help="data para os aceites (AAAA-MM-DD; testes)")
    parser.add_argument("--pr-body", type=Path)
    parser.add_argument("--issue-body", type=Path)
    parser.add_argument("--github-output", type=Path, help="acrescenta changed/fixes/compromised/manual/status")
    args = parser.parse_args(argv)

    policy = load_policy(args.policy)
    scans = []
    for path in args.scan:
        if path.is_file():
            scans.append(json.loads(path.read_text(encoding="utf-8")))
        else:
            print(f"⚠️  {path}: não existe (scan dessa arquitetura falhou?)")
    if not scans:
        print("❌ nenhum resultado de scan")
        return 2

    plan = merge_scans(scans)
    pypi, debian, notes, below = serious(plan, policy, args.today)
    changes, rebuild, manual = build_changes(plan, pypi, policy)
    status = "ok" if not plan["unavailable"] else ("partial" if len(plan["unavailable"]) < len(scans) else "unavailable")

    requirements = args.requirements.read_text(encoding="utf-8")
    new_requirements, done, manual_req = apply_requirements(requirements, changes)
    manual += manual_req
    fixes = len(done) + len(rebuild) + len(debian)
    token = refresh_token(changes, rebuild, debian) if fixes else None

    changed = False
    if status != "unavailable":
        if new_requirements != requirements:
            args.requirements.write_text(new_requirements, encoding="utf-8")
            changed = True
        if token:
            dockerfile = args.dockerfile.read_text(encoding="utf-8")
            new_dockerfile = apply_dockerfile(dockerfile, token)
            if new_dockerfile != dockerfile:
                args.dockerfile.write_text(new_dockerfile, encoding="utf-8")
                changed = True

    pr, issue = bodies(plan, debian, done, rebuild, manual, notes, below, policy, token)
    if args.pr_body:
        args.pr_body.write_text(pr, encoding="utf-8")
    if args.issue_body:
        args.issue_body.write_text(issue, encoding="utf-8")
    outputs = {"changed": str(changed).lower(), "fixes": fixes, "compromised": len(plan["compromised"]),
               "manual": len(manual) + len(notes), "status": status}
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as out:
            out.writelines(f"{k}={v}\n" for k, v in outputs.items())
    print(json.dumps(outputs))
    print(pr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
