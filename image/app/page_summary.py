#!/usr/bin/env python3
"""A página da falha em texto, para quem vai corrigir o script (uma pessoa ou um agente de IA).

Uma captura de tela não diz qual seletor usar. O resumo diz, num JSON pequeno: endereço, título, texto
visível, mensagens da página, erros do console e os elementos com que dá para interagir (com um
seletor CSS para cada um, se está oculto, desabilitado ou coberto por outro), inclusive dentro de iframes e
shadow DOM.

Automático (``PAGE_ON_FAIL=1``, padrão): enquanto o script roda, cada ``driver.quit()`` guarda antes o resumo da
página em ``WORKER_PAGE_FILE`` (``hooks/sitecustomize.py``). Se a execução falhar, ele vai para
``/app/logs/falhas/<data>/pagina.json`` (no standby, para o resultado da tarefa); se der certo, é apagado. Browser
que o script deixou aberto é lido no fim, e, quando há prazo, segundos antes dele. ``PAGE_ON_FAIL=0`` desliga.

No script, quando quiser::

    from page_summary import resumo, salvar
    print(resumo(driver)["elementos"])
    salvar(driver, "/app/logs/antes-do-login.json")

Com o Chrome, a leitura é feita direto na porta de depuração dele, com prazo curto: não passa pelo chromedriver
(que esperaria a página carregar), não fecha alertas e nunca levanta exceção no caminho automático.

O valor digitado nos campos nunca entra (só ``preenchido``), a query das URLs vira ``***`` e os segredos do
ambiente são mascarados. O texto da página pode ter dados pessoais: o arquivo fica em ``/app/logs``, fora do POST
do fim do container.

    python /app/page_summary.py ver                 # resumo do Chrome aberto agora (docker exec)
"""

from __future__ import annotations

import argparse
import datetime as dt
import http.client
import json
import os
import re
import shutil
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

FAILURES_DIR = "/app/logs/falhas"
MAX_PAGES = 3  # últimos browsers fechados (e abas por browser) guardados
MAX_ELEMENTS = 100
MAX_TEXT = 2000
BUDGET = 4.0  # segundos, no total, por browser: um quit() nunca espera mais que isto

SCRIPT = r"""
(function (maxElements, maxText) {
  const clean = (s, n) => (s || '').replace(/\s+/g, ' ').trim().slice(0, n);
  const INTERACTIVE = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[onclick],[contenteditable=""],' +
    '[contenteditable=true],[role=button],[role=link],[role=tab],[role=menuitem],[role=checkbox],[role=radio],' +
    '[role=combobox],[role=option],[role=switch]';
  const MESSAGES = '[role=alert],[role=status],[aria-live=assertive],[class*="messag" i],[class*="mensag" i],' +
    '[class*="erro" i],[class*="alert" i],[class*="aviso" i]';
  const FIELDS = /^(INPUT|SELECT|TEXTAREA)$/;
  const items = [], messages = [], frames = [];

  function count(root, sel) { try { return root.querySelectorAll(sel).length; } catch (e) { return 0; } }
  function quote(v) { return '"' + v.replace(/\\/g, '\\\\').replace(/"/g, '\\"') + '"'; }
  function selector(el, root) {
    const tag = el.tagName.toLowerCase();
    for (const attr of ['id', 'data-testid', 'name', 'aria-label', 'title', 'placeholder']) {
      const value = el.getAttribute(attr);
      if (!value || value.length > 120 || /[\n\r]/.test(value)) continue;
      const sel = attr === 'id' && /^[A-Za-z][\w-]*$/.test(value) ? '#' + value : tag + '[' + attr + '=' + quote(value) + ']';
      if (count(root, sel) === 1) return sel;
    }
    const parts = [];
    for (let node = el; node && node.nodeType === 1 && parts.length < 6; node = node.parentElement) {
      const id = node.getAttribute('id');
      if (node !== el && id && count(root, '[id=' + quote(id) + ']') === 1) { parts.unshift('[id=' + quote(id) + ']'); break; }
      let step = node.tagName.toLowerCase();
      const parent = node.parentElement;
      if (parent) {
        const same = Array.from(parent.children).filter(c => c.tagName === node.tagName);
        if (same.length > 1) step += ':nth-of-type(' + (same.indexOf(node) + 1) + ')';
      }
      parts.unshift(step);
    }
    return parts.join(' > ');
  }
  function visible(el, win) {
    const box = el.getBoundingClientRect();
    if (box.width < 1 || box.height < 1) return false;
    const style = win.getComputedStyle(el);
    return style.visibility !== 'hidden' && style.display !== 'none' && style.opacity !== '0';
  }
  function label(el) {
    if (el.tagName === 'INPUT' && /^(submit|button|reset)$/i.test(el.type)) return clean(el.value, 80);
    let text = el.getAttribute('aria-label') || '';
    if (!text && el.labels && el.labels.length) text = el.labels[0].innerText;
    if (!text && !FIELDS.test(el.tagName)) text = el.innerText || el.textContent;
    if (!text) { const img = el.querySelector && el.querySelector('img[alt]'); text = img ? img.alt : ''; }
    return clean(text || el.getAttribute('title') || el.getAttribute('placeholder'), 80);
  }
  function describe(el, root, win, where) {
    const tag = el.tagName.toLowerCase(), item = {seletor: selector(el, root), tag: tag};
    const put = (k, v) => { if (v) item[k] = v; };
    if (tag === 'input') item.tipo = el.type;
    put('papel', el.getAttribute('role'));
    put('texto', label(el));
    put('name', el.getAttribute('name'));
    if (tag === 'a') {
      const href = el.getAttribute('href') || '';
      if (!/^javascript:/i.test(href)) put('href', href.split(/[?#;]/)[0].slice(0, 120));
    }
    if (tag === 'select') item.opcoes = Array.from(el.options).slice(0, 10).map(o => clean(o.text, 50));
    if (/^(checkbox|radio)$/.test(el.type || '')) item.marcado = !!el.checked;
    else if (FIELDS.test(el.tagName) && !/^(submit|button|reset|image)$/.test(el.type || '')) item.preenchido = !!el.value;
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') item.desabilitado = true;
    if (el.readOnly && tag !== 'select') item.somente_leitura = true;
    const shown = visible(el, win);
    if (!shown) item.oculto = true;
    else {
      const box = el.getBoundingClientRect(), x = box.left + box.width / 2, y = box.top + box.height / 2;
      if (x >= 0 && y >= 0 && x < win.innerWidth && y < win.innerHeight) {
        const top = (root.elementFromPoint ? root : win.document).elementFromPoint(x, y);
        if (top && top !== el && !el.contains(top) && !top.contains(el) &&
            !(el.labels && Array.from(el.labels).some(l => l.contains(top)))) item.coberto_por = selector(top, root);
      } else item.fora_da_tela = true;
    }
    if (where.frame) item.frame = where.frame;
    if (where.shadow) item.shadow = where.shadow;
    return item;
  }
  function walk(root, win, where, depth) {
    for (const el of root.querySelectorAll(INTERACTIVE)) {
      if (items.length >= 2000) break;
      items.push([el, root, win, where]);
    }
    for (const el of root.querySelectorAll(MESSAGES)) {
      if (messages.length >= 10) break;
      if (!visible(el, win) || FIELDS.test(el.tagName)) continue;
      const text = clean(el.innerText, 300);
      if (text && !messages.some(m => m.includes(text) || text.includes(m))) messages.push(text);
    }
    if (depth >= 4) return;
    let seen = 0;
    for (const el of root.querySelectorAll('*')) {
      if (++seen > 20000) break;
      if (el.shadowRoot) walk(el.shadowRoot, win, {frame: where.frame, shadow: (where.shadow ? where.shadow + ' >> ' : '') + selector(el, root)}, depth + 1);
    }
    for (const el of root.querySelectorAll('iframe,frame')) {
      if (frames.length >= 15) break;
      const path = (where.frame ? where.frame + ' >> ' : '') + selector(el, root);
      const entry = {seletor: path, src: (el.src || '').slice(0, 300)};
      if (!visible(el, win)) entry.oculto = true;
      frames.push(entry);
      let doc = null;
      try { doc = el.contentDocument; } catch (e) { /* outra origem */ }
      if (doc && doc.documentElement) {
        const text = clean(doc.body && doc.body.innerText, 600);
        if (text) entry.texto = text;
        walk(doc, el.contentWindow, {frame: path}, depth + 1);
      } else entry.outra_origem = true;
    }
  }
  walk(document, window, {}, 0);
  const described = [];
  for (const args of items) { try { described.push(describe(...args)); } catch (e) { /* saiu da página */ } }
  const rank = i => (i.oculto ? 10 : 0) + (/^(input|select|textarea)$/.test(i.tag) ? 0 : i.tag === 'button' || i.papel === 'button' ? 1 : 2);
  described.forEach((item, i) => { item.o = i; });
  described.sort((a, b) => rank(a) - rank(b) || a.o - b.o);
  described.forEach(item => { delete item.o; });
  const out = {url: location.href, titulo: clean(document.title, 200), carregamento: document.readyState,
    texto: clean(document.body && document.body.innerText, maxText), elementos: described.slice(0, maxElements)};
  if (described.length > maxElements) out.elementos_omitidos = described.length - maxElements;
  if (messages.length) out.mensagens = messages;
  if (frames.length) out.frames = frames;
  return out;
})""".strip()


# --- máscara ---------------------------------------------------------------------

def _clean_url(url: str) -> str:
    from script_downloader import mask_url
    url = re.sub(r";jsessionid=[^/?#]*", "", url, flags=re.I)
    if not re.match(r"https?://", url, re.I):
        return url[:200]
    return mask_url(url, keep_path=True)[:500]


def _masked(data):
    """Sem os segredos do ambiente (como tudo o que o worker grava para fora do script)."""
    try:
        import worker_events
        return worker_events.mask(data)
    except Exception:  # noqa: BLE001 - na dúvida, não guarda
        return {}


def _tidy(page: dict) -> dict:
    page["url"] = _clean_url(page.get("url") or "")
    for frame in page.get("frames", []):
        frame["src"] = _clean_url(frame.get("src") or "")
    return page


# --- Chrome: porta de depuração ------------------------------------------------------

def _get_json(host: str, port: int, path: str, timeout: float):
    # http.client direto: nunca passa por HTTP_PROXY (relay de saída)
    connection = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        connection.request("GET", path)
        return json.loads(connection.getresponse().read())
    finally:
        connection.close()


class _Target:
    """Conversa com uma aba pela porta de depuração. Conexão própria, só durante o resumo."""

    def __init__(self, host: str, port: int, target: str, deadline: float):
        import websocket  # websocket-client: dependência do Selenium
        self._error = websocket.WebSocketException
        self.deadline = deadline
        self.next_id = 0
        self.events: list = []
        raw = socket.create_connection((host, port), timeout=self._left())
        try:
            self.ws = websocket.create_connection(f"ws://{host}:{port}/devtools/page/{target}", socket=raw,
                                                  timeout=self._left(), suppress_origin=True)
        except BaseException:
            raw.close()
            raise

    def _left(self, cap: float = BUDGET) -> float:
        return max(min(self.deadline - time.monotonic(), cap), 0.05)

    def send(self, method: str, **params) -> int:
        self.next_id += 1
        self.ws.send(json.dumps({"id": self.next_id, "method": method, "params": params}))
        return self.next_id

    def wait(self, message_id: int, seconds: float) -> Optional[dict]:
        """Resposta do comando, ou None no fim do prazo. Os eventos que chegarem ficam em ``events``."""
        until = min(time.monotonic() + seconds, self.deadline)
        while time.monotonic() < until:
            self.ws.settimeout(max(until - time.monotonic(), 0.01))
            try:
                message = json.loads(self.ws.recv())
            except (self._error, OSError, ValueError):
                return None
            if message.get("id") == message_id:
                return message
            if "method" in message:
                self.events.append(message)
        return None

    def close(self) -> None:
        try:
            self.ws.close(timeout=0.2)
        except Exception:  # noqa: BLE001
            pass


def _read_target(host: str, port: int, info: dict, deadline: float) -> dict:
    page = {"url": info.get("url", ""), "titulo": info.get("title", "")}
    target = _Target(host, port, info["id"], deadline)
    try:
        target.send("Log.enable")  # devolve também o que o console já tinha
        answer = target.wait(target.send(
            "Runtime.evaluate", expression=f"{SCRIPT}({MAX_ELEMENTS}, {MAX_TEXT})", returnByValue=True,
            timeout=2500), 3)
        value = ((answer or {}).get("result") or {}).get("result", {}).get("value")
        if isinstance(value, dict):
            page = value
        else:
            page["observacao"] = "a página não respondeu (alerta aberto, travada ou carregando)"
        notes = []
        for event in target.events:
            entry = event["params"].get("entry", {}) if event["method"] == "Log.entryAdded" else {}
            if entry.get("level") == "error":
                url = _clean_url(entry.get("url") or "")
                notes.append(f"{(entry.get('text') or '')[:200]}{' (' + url + ')' if url else ''}")
        if notes:
            page["erros_do_console"] = notes[-10:]
    finally:
        target.close()
    return _tidy(page)


def read_chrome(host: str, port: int, budget: float = BUDGET) -> list:
    """Resumo das abas (a usada por último primeiro) do Chrome dessa porta de depuração."""
    deadline = time.monotonic() + budget
    targets = _get_json(host, port, "/json/list", min(budget, 2))
    tabs = [t for t in targets if t.get("type") == "page" and not str(t.get("url", "")).startswith("devtools://")]
    pages = []
    for info in tabs[:MAX_PAGES]:
        if time.monotonic() >= deadline:
            break
        try:
            pages.append(_read_target(host, port, info, deadline))
        except Exception as exc:  # noqa: BLE001 - uma aba com problema não perde as outras
            pages.append(_tidy({"url": info.get("url", ""), "titulo": info.get("title", ""),
                                "observacao": f"não foi possível ler a aba ({type(exc).__name__})"}))
    if pages and len(tabs) > len(pages):
        pages[0]["abas"] = len(tabs)
    # iframes de outra origem rodam em processo próprio e aparecem como alvos separados
    others = [t for t in targets if t.get("type") == "iframe"]
    for info in others[:MAX_PAGES]:
        if not pages or time.monotonic() >= deadline:
            break
        try:
            frame = _read_target(host, port, info, deadline)
        except Exception:  # noqa: BLE001
            continue
        pages[0].setdefault("frames_de_outra_origem", []).append(frame)
    return pages


def _debugger(driver) -> Optional[tuple]:
    try:
        address = (driver.capabilities.get("goog:chromeOptions") or {}).get("debuggerAddress") or ""
    except Exception:  # noqa: BLE001
        return None
    host, _, port = address.rpartition(":")
    return (host or "127.0.0.1", int(port)) if port.isdigit() else None


def chrome_ports(proc: Path = Path("/proc")) -> list:
    """Portas de depuração dos Chrome abertos neste container."""
    ports = []
    for entry in sorted((p for p in proc.iterdir() if p.name.isdigit()), key=lambda p: -int(p.name)):
        try:
            if not os.readlink(entry / "exe").endswith("/chrome"):  # argv[0] pode ser o link google-chrome
                continue
            args = (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if any(a.startswith(b"--type=") for a in args):
            continue
        options = dict(a.decode("utf-8", "replace").split("=", 1) for a in args if a.startswith(b"--") and b"=" in a)
        port = options.get("--remote-debugging-port", "")
        if port == "0":
            try:
                port = Path(options.get("--user-data-dir", "/nada"), "DevToolsActivePort").read_text().split()[0]
            except (OSError, IndexError):
                continue
        if port.isdigit() and int(port) and int(port) not in ports:
            ports.append(int(port))
    return ports


def read_open_browsers() -> list:
    """Páginas dos Chrome que ainda estão abertos no container (script travado, sem quit)."""
    pages = []
    for port in chrome_ports()[:MAX_PAGES]:
        try:
            pages.extend(read_chrome("127.0.0.1", port))
        except Exception:  # noqa: BLE001
            continue
    return pages[:MAX_PAGES]


# --- API dos scripts -----------------------------------------------------------------

def _read_driver(driver) -> list:
    """Páginas do driver: porta de depuração no Chrome; ``execute_script`` no Firefox."""
    address = _debugger(driver)
    if address:
        return read_chrome(*address)
    return [_tidy(driver.execute_script(f"return {SCRIPT}(arguments[0], arguments[1])", MAX_ELEMENTS, MAX_TEXT))]


def resumo(driver=None) -> dict:
    """Resumo da página atual do ``driver`` (sem driver: do Chrome aberto no container)."""
    pages = _read_driver(driver) if driver is not None else read_open_browsers()
    if not pages:
        raise RuntimeError("nenhuma página aberta")
    return _masked(pages[0])


def salvar(driver=None, destino: str = "/app/logs/pagina.json") -> str:
    """Grava o resumo da página num arquivo e devolve o caminho."""
    _write(Path(destino), resumo(driver))
    return str(destino)


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


# --- captura automática (hooks/sitecustomize.py) ----------------------------------------

_lock = threading.Lock()


def page_file() -> Optional[Path]:
    path = os.getenv("WORKER_PAGE_FILE", "")
    return Path(path) if path else None


def read_page_file(path: Optional[Path] = None) -> Optional[dict]:
    path = path or page_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path else None
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def describe_error(exc: BaseException) -> dict:
    """Tipo, mensagem e a linha do script (não da biblioteca) onde a exceção passou."""
    message = re.split(r"\n\s*Stacktrace:|\n\s*\(Session info", str(exc))[0].strip()
    error = {"tipo": type(exc).__name__, "mensagem": message[:600]}
    tb = exc.__traceback__
    while tb is not None:
        name = tb.tb_frame.f_code.co_filename
        if not re.search(r"site-packages|dist-packages|/lib/python3|^<", name):
            error["arquivo"], error["linha"] = name, tb.tb_lineno
        tb = tb.tb_next
    return error


def remember(pages: list, exc: Optional[BaseException] = None) -> None:
    """Junta ao arquivo da execução (os últimos MAX_PAGES resumos; o mais recente por último)."""
    path = page_file()
    if path is None or not (pages or exc):
        return
    with _lock:
        data = read_page_file(path) or {"paginas": []}
        data["paginas"] = (data.get("paginas") or []) + _masked(pages)
        data["paginas"] = data["paginas"][-MAX_PAGES:]
        if exc is not None and not isinstance(exc, (SystemExit, KeyboardInterrupt, GeneratorExit)):
            data["erro"] = _masked(describe_error(exc))
        data["capturado_em"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        _write(path, data)


def before_quit(driver) -> None:
    """Antes de um ``driver.quit()``: nunca levanta exceção nem passa de BUDGET segundos."""
    try:
        if driver.__dict__.get("_page_summary_done"):
            return
        driver.__dict__["_page_summary_done"] = True
        exc = sys.exc_info()[1]
        pages = []
        if _debugger(driver):
            pages = _read_driver(driver)
        elif exc is not None:
            # Firefox: passa pelo geckodriver, então só com um erro em andamento
            driver.set_script_timeout(3)
            pages = _read_driver(driver)
        remember(pages, exc)
    except Exception:  # noqa: BLE001 - o resumo nunca atrapalha o script
        pass


def on_exit() -> None:
    """Fim do processo do script: o erro que o derrubou e o browser que ficou aberto."""
    try:
        remember(read_open_browsers() if "selenium" in sys.modules else [], getattr(sys, "last_exc", None))
    except Exception:  # noqa: BLE001
        pass


# --- fim da execução (entrypoint e task_server) ---------------------------------------------

def collect(live: bool = True) -> Optional[dict]:
    """O que guardar de uma execução que falhou: o arquivo dela e/ou os browsers ainda abertos."""
    data = read_page_file() or {}
    if live and not data.get("paginas"):
        pages = read_open_browsers()
        if pages:
            data["paginas"] = _masked(pages)
            data.setdefault("capturado_em", dt.datetime.now().astimezone().isoformat(timespec="seconds"))
    return data if data.get("paginas") or data.get("erro") else None


def discard() -> None:
    path = page_file()
    if path is not None:
        path.unlink(missing_ok=True)


def headline(data: dict) -> str:
    """Uma linha para o log: sem título nem texto da página (podem ter dados pessoais)."""
    parts = []
    error = data.get("erro") or {}
    if error:
        where = f" em {Path(error['arquivo']).name}:{error['linha']}" if error.get("arquivo") else ""
        parts.append(f"{error['tipo']}{where}")
    if data.get("paginas"):
        page = data["paginas"][-1]
        host = re.sub(r"^(\w+://[^/]*).*", r"\1", page.get("url") or "")
        parts.append(f"{host[:100]} ({len(page.get('elementos') or [])} elementos)")
    return " · ".join(parts)


def cmd_keep(args) -> int:
    """Falhou: guarda em /app/logs/falhas/<data>/pagina.json."""
    data = collect()
    discard()
    if data is None:
        return 0
    base = Path(args.to)
    dest = base / (args.stamp or time.strftime("%Y%m%d-%H%M%S"))
    _write(dest / "pagina.json", data)
    old_dirs = sorted(p for p in base.iterdir() if p.is_dir())
    for old in old_dirs[:-max(args.keep, 1)]:
        shutil.rmtree(old, ignore_errors=True)
    print(f"{time.strftime('[%Y-%m-%d %H:%M:%S]')} 📄 Página da falha: {dest / 'pagina.json'} ({headline(data)})",
          flush=True)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ver", help="resumo do Chrome aberto agora")
    keep = sub.add_parser("keep", help="guarda o resumo da execução que falhou (entrypoint)")
    keep.add_argument("--to", default=FAILURES_DIR)
    keep.add_argument("--stamp", default="")
    keep.add_argument("--keep", type=int, default=20)
    sub.add_parser("deadline", help="guarda a página pouco antes de o prazo parar o script (entrypoint)")
    args = parser.parse_args(argv)
    if args.cmd == "deadline":
        remember(read_open_browsers())
        return 0
    if args.cmd == "keep":
        try:
            return cmd_keep(args)
        except Exception as exc:  # noqa: BLE001 - nunca muda o exit code do worker
            print(f"⚠️  página da falha não guardada: {type(exc).__name__}", flush=True)
            return 0
    try:
        print(json.dumps(resumo(), ensure_ascii=False, indent=1))
    except RuntimeError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
