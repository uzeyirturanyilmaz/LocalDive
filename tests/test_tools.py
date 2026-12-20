from types import SimpleNamespace

import pytest

from localdive import tools
from localdive.agent import planner
from localdive.agent.world import WindowInfo
from localdive.tools import apps, keyboard


def context(windows=(), said="", confirm=lambda *args: False):
    return tools.ToolContext(said, SimpleNamespace(snapshot=lambda: SimpleNamespace(windows=windows)), confirm)


@pytest.mark.parametrize(("name", "target"), [
    ("not defterİ", "notepad.exe"), ("Notepad", "notepad.exe"), ("Hesap Makinesi", "calc.exe"),
    ("Calculator", "calc.exe"), ("Dosya Gezgini", "explorer.exe"), ("Explorer", "explorer.exe"),
    ("Ayarlar", "ms-settings:"), ("Settings", "ms-settings:"),
])
def test_builtin_aliases(name, target):
    assert apps.resolve_app(name).target == target


@pytest.mark.parametrize("root", ["APPDATA", "ProgramData"])
def test_resolve_start_shortcut(tmp_path, monkeypatch, root):
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.delenv("ProgramData", raising=False)
    monkeypatch.setenv(root, str(tmp_path))
    shortcut = tmp_path / "Microsoft/Windows/Start Menu/Programs/Group/Örnek.lnk"
    shortcut.parent.mkdir(parents=True)
    shortcut.touch()

    def lookup(name, shortcuts):
        assert name == "örnek" and shortcuts == [shortcut]
        return {"target": str(shortcut), "process": "example.exe"}

    monkeypatch.setattr(apps, "_start_entry", lookup)
    assert apps.resolve_app("örnek") == apps.App(("örnek",), str(shortcut), ("example.exe",))


def test_apps_folder_launch(monkeypatch):
    monkeypatch.setattr(apps, "_start_entry", lambda *_: {"target": "Package!App", "app_id": True})
    launch = []
    monkeypatch.setattr(apps.subprocess, "Popen", launch.append)
    apps.resolve_app("Örnek").launch()
    assert launch == [["explorer.exe", r"shell:AppsFolder\Package!App"]]


@pytest.mark.parametrize("new", [False, True])
def test_open_app_focuses_existing_window_unless_new(monkeypatch, new):
    window = WindowInfo(1, "Belge - Not Defteri", "notepad.exe", (0, 0, 800, 600), 0, False, False)
    windows = [window]
    seen = []

    def focus(w):
        seen.append(("focus", w.hwnd))
        w.focused = True
        return True

    def launch(app):
        seen.append(("launch", app.target))
        windows.append(WindowInfo(2, "Not Defteri", "notepad.exe", (0, 0, 800, 600), 0, False, False, True))

    monkeypatch.setattr(apps, "focus", focus)
    monkeypatch.setattr(apps.App, "launch", launch)
    result = tools.run_tool("open_app", {"name": "Not Defteri", "new": new}, context(windows))
    assert result.ok and result.data["hwnd"] == (2 if new else 1)
    assert seen == ([("launch", "notepad.exe")] if new else [("focus", 1)])


def test_wait_and_focus_window(monkeypatch):
    window = WindowInfo(7, "Hesap Makinesi", "calculatorapp.exe", (0, 0, 800, 600), 0, False, False, True)
    ctx = context([window])
    monkeypatch.setattr(apps, "focus", lambda w: w is window)
    assert tools.run_tool("focus_window", {"title": "MAKİNESİ"}, ctx).data["hwnd"] == 7
    assert tools.run_tool("wait_for_window", {"title_contains": "Hesap", "timeout_s": 0}, ctx).ok
    assert not tools.run_tool("wait_for_window", {"title_contains": "Notepad", "timeout_s": 0}, ctx).ok


@pytest.mark.parametrize(("name", "args", "url"), [
    ("web_search", {"query": "çay & kahve"}, "https://www.google.com/search?q=%C3%A7ay+%26+kahve"),
    ("web_search", {"query": "last of us +", "site": "youtube"},
     "https://www.youtube.com/results?search_query=last+of+us+%2B"),
    ("open_url", {"url": "https://example.org/çay demle?q=a b#ışık"},
     "https://example.org/%C3%A7ay%20demle?q=a%20b#%C4%B1%C5%9F%C4%B1k"),
])
def test_url_shell_execution(monkeypatch, name, args, url):
    opened = []
    monkeypatch.setattr(tools.os, "startfile", opened.append)
    assert tools.run_tool(name, args, context()).ok and opened == [url]
    assert not tools.run_tool("open_url", {"url": "file:///C:/Windows/notepad.exe"}, context()).ok
    assert opened == [url]


@pytest.mark.parametrize(("mode", "verified"), [("value", True), ("unicode", True), ("failed", False)])
def test_type_text_verification(monkeypatch, mode, verified):
    from contextlib import nullcontext

    class Value:
        Value = ""
        IsReadOnly = False

        def SetValue(self, text, waitTime):
            if mode == "value":
                self.Value = text
                return True
            return False

    value = Value()
    control = SimpleNamespace(ControlTypeName="EditControl", IsPassword=False, IsEnabled=True,
                              GetPattern=lambda p: value if p == 1 else None)
    auto = SimpleNamespace(PatternId=SimpleNamespace(ValuePattern=1, TextPattern=2))
    monkeypatch.setattr(keyboard, "focused_control", lambda: nullcontext((control, auto)))
    injected = []

    def inject(text, stopped):
        injected.append(text)
        if mode == "unicode":
            value.Value += text

    monkeypatch.setattr(keyboard, "unicode_input", inject)
    result = tools.run_tool("type_text", {"text": "merhaba"}, context(said="merhaba yaz"))
    assert result.ok is verified and result.data["verified"] is verified
    assert injected == ([] if mode == "value" else ["merhaba"])


def test_media_and_unicode_use_sendinput(monkeypatch):
    keys = []
    monkeypatch.setattr(keyboard.executor, "key", lambda vk=0, scan=0, flags=0: keys.append((vk, scan, flags)))
    assert tools.run_tool("media", {"action": "play_pause"}, context()).ok
    keyboard.unicode_input("😀")
    assert keys == [(0xB3, 0, 0), (0xB3, 0, 2), (0, 0xD83D, 4), (0, 0xD83D, 6),
                    (0, 0xDE00, 4), (0, 0xDE00, 6)]


def test_type_text_uses_text_pattern_to_verify_document(monkeypatch):
    from contextlib import nullcontext

    content = ["başlangıç "]
    text_range = SimpleNamespace(GetText=lambda: content[0], GetAttributeValue=lambda _: False)
    document = SimpleNamespace(DocumentRange=text_range)
    control = SimpleNamespace(ControlTypeName="DocumentControl", IsPassword=False, IsEnabled=True,
                              GetPattern=lambda p: document if p == 2 else None)
    auto = SimpleNamespace(PatternId=SimpleNamespace(ValuePattern=1, TextPattern=2),
                           TextAttributeId=SimpleNamespace(IsReadOnlyAttribute=40015))
    monkeypatch.setattr(keyboard, "focused_control", lambda: nullcontext((control, auto)))
    monkeypatch.setattr(keyboard, "unicode_input", lambda text, _: content.__setitem__(0, content[0] + text))
    result = tools.run_tool("type_text", {"text": "merhaba"}, context(said="merhaba yaz"))
    assert result.ok and result.data["verified"] and content == ["başlangıç merhaba"]


def test_press_policy_blocks_aliases_and_confirms_dialog(monkeypatch):
    from contextlib import nullcontext

    prompts, executed = [], []
    ctx = context(confirm=lambda kind, label: prompts.append((kind, label)) or True)
    ctx._execute = lambda action, xy: executed.append(action.keys)
    ctx._is_dialog = lambda: True
    monkeypatch.setattr(keyboard, "focused_control", lambda: nullcontext((None, None)))
    assert not tools.run_tool("press", {"keys": ["Control", "Return"]}, ctx).ok
    assert not tools.run_tool("press", {"keys": ["Return", "Shift", "Control"]}, ctx).ok
    assert tools.run_tool("press", {"keys": ["Return"]}, ctx).ok
    assert prompts == [("action", "Tamam")]
    assert executed == [["enter"]]


def test_type_text_policy_blocks_wrong_app(monkeypatch):
    window = WindowInfo(5, "Claude", "claude.exe", (0, 0, 800, 600), 0, False, False, True)
    monkeypatch.setattr(keyboard, "type_text", lambda *_: pytest.fail("unexpected typing"))
    result = tools.run_tool("type_text", {"text": "merhaba"}, context([window], said="Not Defteri'ne merhaba yaz"))
    assert not result.ok and "claude.exe" in result.message


@pytest.mark.parametrize(("command", "expected"), [
    ("Not Defteri'ni aç", False), ("Chrome ve Firefox", False), ("Chrome veya Firefox aç", False),
    ("Not Defteri'ni aç ve merhaba yaz", True), ("Spotify'ı aç, sonra müzik çal", True),
    ("Chrome'u aç, bir sekme oluştur", True), ("Open Chrome and search for cats", True),
    ("Open Chrome, visit YouTube", True), ("Open Chrome then play music", True),
    ("Open Chrome and Firefox", False), ('Search for "open and close"', False),
    ("YouTube'da the last of us gameplay ara", False),
])
def test_needs_plan(command, expected):
    assert planner.needs_plan(command) is expected


def test_spotify_search_opens_app_search():
    from localdive.tools import search_url
    assert search_url("Ahmet Kaya", "spotify") == "spotify:search:Ahmet%20Kaya"


@pytest.mark.parametrize(("query", "expected"), [
    ("Ahmet Kaya Arat", "Ahmet Kaya"), ("Billie Eilish araması yap.", "Billie Eilish"),
    ("lofi müzik ara", "lofi müzik"), ("Billie Eilish", "Billie Eilish"), ("ara", "ara"),
])
def test_search_query_drops_request_verb(query, expected):
    from localdive.tools import _validated
    assert _validated("web_search", {"query": query})["query"] == expected


@pytest.mark.parametrize(("prog_id", "name"), [
    ("ChromeHTML", "Google Chrome"), ("BraveHTML", "Brave"), ("MSEdgeHTM", "Microsoft Edge"),
    ("FirefoxURL-308046B0AF4A39CB", "Firefox"), ("Unknown", None),
])
def test_browser_name(prog_id, name):
    from localdive.tools.apps import browser_name
    assert browser_name(prog_id) == name
