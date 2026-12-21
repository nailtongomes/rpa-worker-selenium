"""Carregado pelo Python só no script do worker (o entrypoint e o standby põem /app/hooks no PYTHONPATH dele).

Guarda a página em texto antes de cada ``driver.quit()`` (``/app/page_summary.py``, ``PAGE_ON_FAIL=1``). Não importa o
Selenium: espera o script importar. Qualquer erro aqui é ignorado, e o script roda como sempre.
"""

import atexit
import os
import sys


def _summary():
    import page_summary  # /app está no PYTHONPATH do worker
    return page_summary


def _on_exit():
    if "selenium" not in sys.modules and getattr(sys, "last_exc", None) is None:
        return
    try:
        _summary().on_exit()
    except Exception:  # noqa: BLE001
        pass


def _wrap_quit(cls):
    original = cls.quit

    def quit(self, *args, **kwargs):  # noqa: A001 - mesmo nome do método
        try:
            _summary().before_quit(self)
        except Exception:  # noqa: BLE001
            pass
        return original(self, *args, **kwargs)

    quit.__doc__ = original.__doc__
    quit.__wrapped__ = original
    cls.quit = quit


def _exit_first(_module):
    """O SeleniumBase fecha os browsers dele no atexit: registrado depois, o nosso roda antes."""
    atexit.unregister(_on_exit)
    atexit.register(_on_exit)


# módulo -> o que fazer logo depois que o script o importa
HOOKS = {
    "selenium.webdriver.remote.webdriver": lambda module: _wrap_quit(module.WebDriver),
    "seleniumbase.undetected": lambda module: _wrap_quit(module.Chrome),  # não chama o quit() do Selenium
    "seleniumbase.undetected.dprocess": _exit_first,
    "seleniumbase.undetected.cdp_driver.browser": _exit_first,
}


class _AfterImport:
    """Finder que não acha nada por conta própria: deixa os outros acharem e roda o hook no fim."""

    _busy: set = set()

    @classmethod
    def find_spec(cls, name, path=None, target=None):
        if name not in HOOKS or name in cls._busy:
            return None
        cls._busy.add(name)
        try:
            for finder in sys.meta_path:
                if finder is cls or not hasattr(finder, "find_spec"):
                    continue
                spec = finder.find_spec(name, path, target)
                if spec is not None:
                    break
            else:
                return None
        finally:
            cls._busy.discard(name)
        loader = spec.loader
        try:
            run = loader.exec_module

            def exec_module(module):
                run(module)
                try:
                    HOOKS[name](module)
                except Exception:  # noqa: BLE001
                    pass

            loader.exec_module = exec_module
        except AttributeError:
            pass
        return spec


if os.getenv("WORKER_PAGE_FILE"):
    atexit.register(_on_exit)
    sys.meta_path.insert(0, _AfterImport)
