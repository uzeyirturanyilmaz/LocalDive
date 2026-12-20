import sys
from types import SimpleNamespace

import pytest

from localdive.agent import loop, uia, world
from localdive.agent.types import RunResult
from localdive.config import load_settings
from localdive.learning import Store
from localdive.regression import TASKS, _observe, check, run_all


def _after(title, process, text="", **extra):
    return {"windows": [{"title": title, "process": process}], "focused_text": text, **extra}


@pytest.mark.parametrize("id,passed,failed", [
    ("yt_lofi", _after("Music to study to - YouTube", "chrome.exe"),
     _after("YouTube", "chrome.exe")),
    ("yt_tlou", _after("Part 1 Gameplay - YouTube - Google Chrome", "chrome.exe"),
     _after("YouTube", "chrome.exe", "Last of Us")),
    ("gmail_draft", _after("Gmail", "chrome.exe", "New Message\ntest@gmail.com\nmerhaba"),
     _after("Gmail", "chrome.exe", "New Message\ntest@gmail.com\nmerhaba\nMessage sent")),
    ("spotify_search", _after("Spotify", "Spotify.exe", "Billie Eilish"),
     _after("Billie Eilish - Spotify", "chrome.exe", "Billie Eilish")),
    ("notepad_text", _after("Yeni belge - Not Defteri", "notepad.exe", "Bugün hava çok güzel."),
     _after("Yeni belge - Not Defteri", "notepad.exe", "Bugün hava çok soğuk.")),
    ("incognito_site", _after("YouTube - Gizli", "chrome.exe", url="https://www.youtube.com"),
     _after("YouTube", "chrome.exe", url="https://youtube.com")),
])
def test_check_functions(id, passed, failed):
    task = next(task for task in TASKS if task["id"] == id)
    assert check(task, passed)
    assert not check(task, failed)
    assert not check(task, {})


def test_lofi_title_and_foreground_chrome_requirement():
    lofi, tlou = TASKS[:2]
    assert check(lofi, _after("LOFI Radio", "Chrome"))
    assert not check(tlou, _after("The Last of Us", "notepad.exe"))
    assert not check(tlou, _after("Gameplay - YouTube", "msedge.exe"))
    assert not check(tlou, {"windows": [{"title": "Gameplay - YouTube", "process": "chrome.exe",
                                         "focused": False}]})
    assert not check(tlou, _after("YouTube - Google Chrome", "chrome.exe"))


def test_observe_reads_only_foreground_window_title(monkeypatch):
    monkeypatch.setitem(sys.modules, "uiautomation", SimpleNamespace(GetForegroundControl=lambda: None))
    monkeypatch.setattr(uia, "focused_elements", lambda: [])
    monkeypatch.setattr(world, "list_windows", lambda: [
        SimpleNamespace(title="Other tab", process="chrome.exe", focused=False),
        SimpleNamespace(title="Gameplay - YouTube", process="chrome.exe", focused=True),
    ])
    assert _observe()["windows"] == [{"title": "Gameplay - YouTube", "process": "chrome.exe"}]


def test_runner_refuses_confirms(monkeypatch, tmp_path, capsys):
    settings = load_settings()
    llm = object()
    answers = []
    closed = []

    class FakeAgent:
        def __init__(self, model, config, events):
            assert model is llm and config is settings
            self.events = events

        def run(self, command, said_text):
            assert command == said_text
            self.events.emit("confirm", id="gmail-send", kind="action", label="Gönder")
            self.events.emit("confirm", id="generated-text", kind="text", text="Örnek")
            assert answers == [("gmail-send", False), ("generated-text", False)]
            return RunResult(True, "Tamamlandı", command, [], [], 0.2)

        def answer_confirm(self, request_id, ok):
            answers.append((request_id, ok))

        def close(self):
            closed.append(True)

    monkeypatch.setattr(loop, "Agent", FakeAgent)
    store = Store(tmp_path / "regression.db")
    try:
        rows = run_all(llm, settings, store, only="gmail_draft",
                       observe=lambda: _after("Gmail", "chrome.exe", "test@gmail.com\nmerhaba"))
        assert [row["id"] for row in rows] == ["gmail_draft"]
        assert rows[0]["ok"] is False  # Agent success requires an open compose window.
        recorded = store.db.execute("SELECT command, ok FROM runs WHERE id = ?",
                                    (rows[0]["run_id"],)).fetchone()
        assert tuple(recorded) == (next(t["command"] for t in TASKS if t["id"] == "gmail_draft"), 0)
        assert closed == [True]
        assert "gmail_draft" in capsys.readouterr().out
    finally:
        store.close()

