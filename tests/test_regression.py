import sys
from types import SimpleNamespace

import pytest

from localdive import regression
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
    settings = load_settings(tmp_path / "settings.json")
    settings.engine = "classic"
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


def test_notepad_preparation_creates_unique_empty_file_and_checks_foreground(monkeypatch, tmp_path):
    from pathlib import Path

    launched = []
    monkeypatch.setattr(regression, "ROOT", tmp_path)
    monkeypatch.setattr(regression.subprocess, "Popen", launched.append)
    personal = SimpleNamespace(hwnd=1, title="Kişisel.txt - Not Defteri", process="Notepad.exe", focused=True)
    monkeypatch.setattr(world, "list_windows", lambda: [personal])
    assert regression._prepare_notepad(timeout=0) is None
    old_path = Path(launched[0][1])
    assert old_path.parent == tmp_path / ".cloudex-tmp" and old_path.name.startswith("localdive_test_")
    assert launched[0][0] == "notepad.exe" and old_path.read_bytes() == b""

    def foreground():
        title = Path(launched[-1][1]).name + " - Not Defteri"
        return [SimpleNamespace(hwnd=2, title=title, process="Notepad.exe", focused=True)]

    monkeypatch.setattr(world, "list_windows", foreground)
    name, hwnd = regression._prepare_notepad(timeout=0)
    assert name != old_path.name and hwnd == 2


def test_notepad_preparation_focuses_only_the_new_document(monkeypatch, tmp_path):
    from pathlib import Path
    from localdive.tools import apps

    personal = SimpleNamespace(hwnd=1, title="Kişisel.txt", process="notepad.exe", focused=True)
    new = SimpleNamespace(hwnd=2, title="", process="notepad.exe", focused=False)
    monkeypatch.setattr(regression, "ROOT", tmp_path)
    monkeypatch.setattr(regression.subprocess, "Popen", lambda args: setattr(new, "title", Path(args[1]).name))
    monkeypatch.setattr(world, "list_windows", lambda: [personal, new])
    focused = []

    def focus(window):
        focused.append(window.hwnd)
        personal.focused, new.focused = False, True
        return True

    monkeypatch.setattr(apps, "focus", focus)
    assert regression._prepare_notepad(timeout=0) == (new.title, new.hwnd)
    assert focused == [new.hwnd]


def test_notepad_verification_ignores_other_tabs_and_ui_labels():
    task = dict(next(t for t in TASKS if t["id"] == "notepad_text"),
                document_name="localdive_test_example.txt", document_hwnd=2)
    target = dict(hwnd=2, process="Notepad.exe", title="localdive_test_example.txt - Not Defteri", focused=True)
    assert check(task, {"windows": [target], "document_text": task["text"]})
    assert not check(task, {"windows": [target], "focused_text": task["text"]})
    assert not check(task, {"windows": [dict(target, title="Kişisel.txt")], "document_text": task["text"]})
    assert not check(task, {"windows": [dict(target, focused=False)], "document_text": task["text"]})
    assert not check(task, {"windows": [dict(target, hwnd=3)], "document_text": task["text"]})


def test_notepad_runner_skips_before_agent_or_observer_can_use_personal_tab(monkeypatch):
    monkeypatch.setattr(regression, "_prepare_notepad", lambda: None)

    class FakeAgent:
        def __init__(self, *_):
            pass

        def close(self):
            pass

    monkeypatch.setattr(loop, "Agent", FakeAgent)
    rows = run_all(None, None, store=object(), only="notepad_text", observe=lambda: pytest.fail("Observed personal tab"))
    assert rows[0]["skipped"] and not rows[0]["ok"] and rows[0]["steps"] == 0
    assert "başlığında doğrulanamadı" in rows[0]["reason"]


@pytest.mark.parametrize("writable", [False, True])
def test_notepad_task_only_writes_to_bound_editor(monkeypatch, writable):
    from contextlib import nullcontext
    from localdive.tools import keyboard

    class Value:
        IsReadOnly = False
        Value = ""

        def SetValue(self, text, waitTime):
            if writable:
                self.Value = text
            return writable

    value = Value()
    editor = SimpleNamespace(IsOffscreen=False, ControlTypeName="DocumentControl", IsPassword=False,
                             IsEnabled=True, GetPattern=lambda p: value if p == 1 else None)
    hidden = SimpleNamespace(IsOffscreen=True)
    root = SimpleNamespace(IsOffscreen=False, ControlTypeName="WindowControl", GetChildren=lambda: [editor, hidden])
    auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext, ControlFromHandle=lambda h: root if h == 2 else None,
                           PatternId=SimpleNamespace(ValuePattern=1, TextPattern=2))
    monkeypatch.setitem(sys.modules, "uiautomation", auto)
    monkeypatch.setattr(keyboard, "unicode_input", lambda *_: pytest.fail("Global input could reach a personal tab"))
    name = "localdive_test_example.txt"
    monkeypatch.setattr(regression, "_prepare_notepad", lambda: (name, 2))
    monkeypatch.setattr(world, "list_windows", lambda: [
        SimpleNamespace(hwnd=2, title=name + " - Not Defteri", process="Notepad.exe", focused=True),
    ])
    task = next(t for t in TASKS if t["id"] == "notepad_text")
    result = regression.run_notepad_task(task)
    assert result["ok"] is writable and not result["skipped"]
    assert value.Value == (task["text"] if writable else "")



@pytest.mark.parametrize("to,ok", [("test@gmail.com", True), ("other@example.com", False)])
def test_full_page_gmail_draft(to, ok):
    after = _after("Posta Oluştur - Gmail", "chrome.exe", "Konu\nGönder (Ctrl-Enter)")
    after["url"] = f"mail.google.com/mail/u/0/?fs=1&to={to}&body=merhaba&tf=cm"
    assert check(next(t for t in TASKS if t["id"] == "gmail_draft"), after) is ok
