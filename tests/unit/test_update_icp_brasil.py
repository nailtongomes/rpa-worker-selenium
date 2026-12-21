"""scripts/update-icp-brasil.py: o site do ITI oscila; um 503 não pode deixar o nightly vermelho."""

import importlib.util
import io
import urllib.error
from pathlib import Path

import pytest

pytest.importorskip("cryptography")
ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("update_icp", ROOT / "scripts" / "update-icp-brasil.py")
icp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(icp)


def _http(code):
    return urllib.error.HTTPError("https://iti", code, "x", {}, io.BytesIO())


def _open(monkeypatch, answers):
    answers = iter(answers)
    waits = []

    def urlopen(_request, timeout):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer)

    monkeypatch.setattr(icp.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(icp.time, "sleep", waits.append)
    return waits


def test_temporary_failures_are_retried(monkeypatch):
    waits = _open(monkeypatch, [_http(503), urllib.error.URLError("reset"), b"ok"])
    assert icp.fetch("https://iti") == b"ok" and waits == [5, 10]


@pytest.mark.parametrize("answers, waits", [([_http(404)], 0), ([_http(503)] * 4, 3)])
def test_real_failures_still_fail(monkeypatch, answers, waits):
    slept = _open(monkeypatch, answers)
    with pytest.raises(urllib.error.HTTPError):
        icp.fetch("https://iti")
    assert len(slept) == waits
