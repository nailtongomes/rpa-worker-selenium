"""Testes rápidos (host) do image/app/handoff.py: ajuda humana pelo noVNC.

A janela de verdade (xmessage no Xvfb, botão clicado pelo xdotool) e o aviso chegando a um
receptor rodam no portão (cenário de ajuda humana no scripts/test-image.sh)."""

import json

import pytest
import requests

import handoff
import worker_events as we

SECRET_URL = "https://n8n.example.com/webhook/SEGREDO-ID?token=SEGREDO-Q"


class Posts(list):
    """POSTs feitos; ``answers`` = respostas (código ou exceção) dos próximos."""

    answers: list


class FakeResponse:
    def __init__(self, status_code=200):
        self.status_code = status_code


class FakeWindow:
    """xmessage que "responde" (returncode) depois de ``after`` consultas."""

    def __init__(self, code, after=2):
        self.code, self.after, self.returncode, self.terminated = code, after, None, False

    def poll(self):
        self.after -= 1
        if self.after <= 0:
            self.returncode = self.code
        return self.returncode

    def terminate(self):
        self.terminated = True


@pytest.fixture
def env(monkeypatch, tmp_path):
    for name in ("HANDOFF_URL", "HANDOFF_URL_FILE", "HANDOFF_VNC_URL", "HANDOFF_TIMEOUT", "HANDOFF_EXIT_CODE",
                 "HANDOFF_DISPLAY", "EGRESS_PROXY_URL", "EGRESS_PROXY_URL_FILE", "HTTPS_PROXY", "https_proxy",
                 "WORKER_STATUS", "WORKER_ID", "SCRIPT_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HANDOFF_URL", SECRET_URL)
    monkeypatch.setenv("HANDOFF_DONE_FILE", str(tmp_path / "ajuda-concluida"))
    monkeypatch.setenv("HANDOFF_DISPLAY", ":99")
    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.setattr(we, "STATUS_FILE", tmp_path / "status.json")
    clock = [0.0]
    monkeypatch.setattr(handoff.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(handoff.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(handoff, "_button", lambda *_: None)
    return monkeypatch


@pytest.fixture
def posts(monkeypatch):
    made, answers = Posts(), []

    def fake_post(url, **kwargs):
        made.append({"url": url, **kwargs["json"]})
        answer = answers.pop(0) if answers else 200
        if isinstance(answer, Exception):
            raise answer
        return FakeResponse(answer)

    monkeypatch.setattr(requests, "post", fake_post)
    made.answers = answers
    return made


def test_disabled_without_url(env, posts, capsys):
    env.delenv("HANDOFF_URL")
    assert handoff.pedir_ajuda("2FA do gov.br", concluido=lambda: True) is False
    assert posts == [] and "desligada" in capsys.readouterr().out


def test_script_check_concludes_and_both_events_are_sent(env, posts, capsys):
    env.setenv("HANDOFF_VNC_URL", "https://vnc.example.com/vnc.html")
    env.setenv("WORKER_ID", "w3")
    checks = iter([False, RuntimeError("navegando"), False, True])
    assert handoff.pedir_ajuda("2FA do gov.br", concluido=lambda: _next(checks), prazo=60) is True
    assert [p["evento"] for p in posts] == ["ajuda_pedida", "ajuda_concluida"]
    first, last = posts
    assert first["url"] == SECRET_URL and first["motivo"] == "2FA do gov.br" and first["prazo_s"] == 60
    assert "w3" in first["text"] and "https://vnc.example.com/vnc.html" in first["text"]
    assert last["como"] == "script" and last["duracao_s"] == 6.0
    out = capsys.readouterr().out
    assert "SEGREDO" not in out and "✅ Ajuda concluída (script" in out


def _next(values):
    value = next(values)
    if isinstance(value, Exception):
        raise value
    return value


def test_done_file_concludes_and_is_removed(env, posts, tmp_path):
    done = tmp_path / "ajuda-concluida"
    done.write_text("velho")  # de um pedido anterior: não vale
    calls = []

    def check():
        calls.append(1)
        if len(calls) == 3:
            done.touch()
        return False

    assert handoff.pedir_ajuda("captcha", concluido=check, prazo=60) is True
    assert posts[-1]["como"] == "arquivo" and not done.exists()


@pytest.mark.parametrize("code, outcome, expected", [
    (handoff.BUTTON_DONE, "ajuda_concluida", True),
    (handoff.BUTTON_GIVE_UP, "ajuda_recusada", False),
])
def test_buttons(env, posts, code, outcome, expected):
    window = FakeWindow(code)
    env.setattr(handoff, "_button", lambda *_: window)
    assert handoff.pedir_ajuda("captcha", prazo=60) is expected
    assert posts[-1]["evento"] == outcome and posts[-1]["como"] == "botao"


def test_window_that_cannot_open_keeps_waiting_for_the_rest(env, posts):
    window = FakeWindow(1, after=1)  # xmessage sem display: sai com 1
    env.setattr(handoff, "_button", lambda *_: window)
    checks = iter([False, False, True])
    assert handoff.pedir_ajuda("captcha", concluido=lambda: next(checks), prazo=60) is True
    assert posts[-1]["como"] == "script"


def test_timeout_closes_the_window_and_exigir_exits(env, posts, capsys):
    window = FakeWindow(handoff.BUTTON_DONE, after=10 ** 6)
    env.setattr(handoff, "_button", lambda *_: window)
    env.setenv("HANDOFF_TIMEOUT", "30")
    assert handoff.pedir_ajuda("captcha") is False
    assert window.terminated and posts[-1]["evento"] == "ajuda_expirada" and posts[0]["prazo_s"] == 30
    assert "⌛ Ajuda não veio" in capsys.readouterr().out
    with pytest.raises(SystemExit) as stop:
        handoff.exigir_ajuda("captcha", prazo=5)
    assert stop.value.code == 69


@pytest.mark.parametrize("value, expected", [("", 69), ("50", 50), ("124", 69), ("137", 69), ("0", 69),
                                             ("300", 69), ("x", 69)])
def test_exit_code(env, value, expected):
    env.setenv("HANDOFF_EXIT_CODE", value)
    assert handoff.exit_code() == expected


def test_status_while_waiting(env, posts, tmp_path):
    env.setenv("WORKER_STATUS", "1")
    we.write_status({"fase": "executando"})
    seen = []

    def check():
        seen.append(json.loads((tmp_path / "status.json").read_text()))
        return True

    assert handoff.pedir_ajuda("2FA", concluido=check, prazo=60)
    assert seen[0]["fase"] == "aguardando_ajuda" and seen[0]["ajuda"]["motivo"] == "2FA"
    after = json.loads((tmp_path / "status.json").read_text())
    assert after["fase"] == "executando" and "ajuda" not in after


def test_failed_notice_only_warns_and_never_shows_the_url(env, posts, capsys):
    posts.answers.extend([requests.ConnectionError(f"Max retries exceeded with url: {SECRET_URL}"), 500, 503])
    assert handoff.pedir_ajuda("2FA", concluido=lambda: True, prazo=60) is True
    out = capsys.readouterr().out
    assert "não foi possível avisar (https://n8n.example.com/***): HTTP 503" in out and "SEGREDO" not in out


def test_url_file_wins(env, posts, tmp_path):
    (tmp_path / "url").write_text("https://hooks.example.com/SEGREDO-2\n")
    env.setenv("HANDOFF_URL_FILE", str(tmp_path / "url"))
    handoff.pedir_ajuda("2FA", concluido=lambda: True, prazo=60)
    assert {p["url"] for p in posts} == {"https://hooks.example.com/SEGREDO-2"}


def test_nothing_leaves_directly_when_the_relay_is_not_up(env, posts, capsys):
    env.setenv("EGRESS_PROXY_URL", "socks5://rpa:x@relay:1080")
    assert handoff.pedir_ajuda("2FA", concluido=lambda: True, prazo=60) is False
    assert posts == [] and "relay de saída ainda não ligado" in capsys.readouterr().out


def test_warns_when_the_browser_is_on_a_display_vnc_does_not_show(env, posts, capsys):
    env.setenv("DISPLAY", ":1003")  # o SB(uc=True) headful trocou o DISPLAY do script
    handoff.pedir_ajuda("2FA", concluido=lambda: True, prazo=60)
    assert "display :1003, que o VNC (:99) não mostra" in capsys.readouterr().out


def test_vnc_display_comes_from_the_container_start(env, monkeypatch, tmp_path):
    monkeypatch.delenv("HANDOFF_DISPLAY")
    environ = tmp_path / "environ"
    environ.write_bytes(b"PATH=/bin\0DISPLAY=:42\0")
    real = handoff.Path

    monkeypatch.setattr(handoff, "Path", lambda p: environ if p == "/proc/1/environ" else real(p))
    assert handoff.vnc_display() == ":42"
    environ.write_bytes(b"PATH=/bin\0")
    assert handoff.vnc_display() == ":99"


def test_cli(env, posts):
    env.setattr(handoff, "_button", lambda *_: FakeWindow(handoff.BUTTON_DONE))
    assert handoff.main(["2FA do gov.br", "--prazo", "30"]) == 0
    env.setattr(handoff, "_button", lambda *_: FakeWindow(handoff.BUTTON_GIVE_UP))
    env.setenv("HANDOFF_EXIT_CODE", "42")
    assert handoff.main(["2FA do gov.br"]) == 42
