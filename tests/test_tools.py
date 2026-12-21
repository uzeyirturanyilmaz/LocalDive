from types import SimpleNamespace
from unittest.mock import Mock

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
    assert seen == ([("launch", "notepad.exe"), ("focus", 2)] if new else [("focus", 1)])


@pytest.mark.parametrize("existing", [False, True])
def test_open_app_reports_focus_failure(monkeypatch, existing):
    window = WindowInfo(1, "Not Defteri", "notepad.exe", (0, 0, 800, 600), 0, False, False)
    windows = [window] if existing else []
    launch = Mock(side_effect=lambda: windows.append(window))
    monkeypatch.setattr(apps.App, "launch", launch)
    monkeypatch.setattr(apps, "focus", Mock(return_value=False))
    result = tools.run_tool("open_app", {"name": "Not Defteri"}, context(windows))
    assert not result.ok and result.message == "Pencere öne getirilemedi."
    assert launch.call_count == int(not existing)
    apps.focus.assert_called_once_with(window)


@pytest.mark.parametrize("stage,expected", [
    ("restore", ["restore"]), ("direct", ["set"]),
    ("attached", ["set", "input", "attach", "top", "set", "detach"]),
    ("switch", ["set", "input", "attach", "top", "set", "detach", "switch"]),
    ("cycle", ["set", "input", "attach", "top", "set", "detach", "switch", "minimize", "restore"]),
    ("failure", ["set", "input", "attach", "top", "set", "detach", "switch", "minimize", "restore"]),
])
def test_focus_escalates_until_foreground_is_verified(monkeypatch, stage, expected):
    from localdive.agent import executor

    hwnd, owned, other = 0x123456789, 0x123456790, 2
    api = Mock()
    events = []
    state = SimpleNamespace(front=other, iconic=stage == "restore")

    def activate(event, target):
        assert target == hwnd
        events.append(event)
        if stage == "direct" and event == "set" or stage in ("restore", "cycle") and event == "restore":
            state.front = hwnd
        elif stage == "attached" and event == "top" or stage == "switch" and event == "switch":
            state.front = owned
        return True

    def show(target, command):
        state.iconic = command == 6
        return activate("minimize" if state.iconic else "restore", target)

    def send_input(count, entries, size):
        assert count == 2 and [(entry.u.ki.wVk, entry.u.ki.dwFlags) for entry in entries] == [(0xE8, 0), (0xE8, 2)]
        assert executor.injecting_until == float("inf")
        events.append("input")
        return count

    def attach(current, front, enable):
        assert (current, front) == (9, 8)
        events.append("attach" if enable else "detach")
        return True

    api.IsWindow.return_value = True
    api.IsIconic.side_effect = lambda target: state.iconic
    api.ShowWindowAsync.side_effect = show
    api.GetForegroundWindow.side_effect = lambda: state.front
    api.GetAncestor.side_effect = lambda target, flag: hwnd if target == owned and flag == 3 else target
    api.SetForegroundWindow.side_effect = lambda target: activate("set", target)
    api.BringWindowToTop.side_effect = lambda target: activate("top", target)
    api.SwitchToThisWindow.side_effect = lambda target, switch: activate("switch", target)
    api.GetWindowThreadProcessId.return_value = 8
    api.AttachThreadInput.side_effect = attach
    api.SendInput.side_effect = send_input
    monkeypatch.setattr(apps.ctypes, "windll", SimpleNamespace(user32=api, kernel32=SimpleNamespace(GetCurrentThreadId=lambda: 9)))
    monkeypatch.setattr(executor, "injecting_until", 0.0)
    monkeypatch.setattr(apps, "_poll", lambda predicate: predicate())

    assert apps.focus(SimpleNamespace(hwnd=hwnd, minimized=False, focused=True)) is (stage != "failure")
    assert events == expected
    assert api.GetForegroundWindow.restype is apps.wintypes.HWND
    assert api.SetForegroundWindow.argtypes == (apps.wintypes.HWND,)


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
    window = WindowInfo(1, "Önceki sayfa", "chrome.exe", (0, 0, 800, 600), 0, False, False, True)

    def open_page(value):
        opened.append(value)
        window.title = "Yeni sonuç"

    monkeypatch.setattr(tools.apps, "start", open_page)
    result = tools.run_tool(name, args, context([window]))
    assert result.ok and opened == [url]
    assert result.data["focused"] and "Yeni sonuç" in result.message
    assert not tools.run_tool("open_url", {"url": "file:///C:/Windows/notepad.exe"}, context()).ok
    assert opened == [url]


def test_bring_forward_propagates_focus_failure(monkeypatch):
    window = WindowInfo(1, "Chrome", "chrome.exe", (0, 0, 800, 600), 0, False, False)
    focus = Mock(return_value=False)
    monkeypatch.setattr(apps, "focus", focus)
    assert not tools._bring_forward(context([window]), ("chrome.exe",), timeout_s=0)
    focus.assert_called_once_with(window)


@pytest.mark.parametrize("browser_shortcut", [False, True])
def test_open_gmail_waits_for_changed_page_and_foreground(monkeypatch, browser_shortcut):
    old = WindowInfo(1, "Google One - Google Chrome", "chrome.exe", (0, 0, 800, 600), 0, False, False, True)
    new = WindowInfo(2, "Yeni sekme - Google Chrome", "chrome.exe", (0, 0, 800, 600), 0, False, False, False)
    windows = [old]
    shortcut = apps.App(("Gmail",), "Gmail.lnk", ("chrome.exe",)) if browser_shortcut else None
    monkeypatch.setattr(apps, "resolve_app", lambda _: shortcut)
    opened = []
    monkeypatch.setattr(tools.apps, "start", opened.append)
    ticks = []

    def sleep(seconds):
        ticks.append(seconds)
        if len(ticks) == 1:
            windows.append(new)
        else:
            new.title = "Gelen kutusu - Gmail - Google Chrome"

    monkeypatch.setattr(tools, "time", SimpleNamespace(monotonic=lambda: sum(ticks), sleep=sleep))
    focused = []

    def focus(window):
        focused.append(window.hwnd)
        old.focused, window.focused = False, True
        return True

    monkeypatch.setattr(apps, "focus", focus)
    result = tools.run_tool("open_app", {"name": "Gmail"}, context(windows))
    assert result.ok and "Gelen kutusu" in result.message
    assert opened == ["https://mail.google.com/"] and focused == [2] and len(ticks) == 3


@pytest.mark.parametrize("title, expected", [("Google One - Google Chrome", False),
                                             ("Gelen kutusu - Gmail - Google Chrome", True)])
def test_web_open_reports_unchanged_title_unless_already_on_requested_site(monkeypatch, title, expected):
    window = WindowInfo(1, title, "chrome.exe", (0, 0, 800, 600), 0, False, False, True)
    elapsed = [0]
    monkeypatch.setattr(tools, "time", SimpleNamespace(monotonic=lambda: elapsed[0],
                                                     sleep=lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds)))
    monkeypatch.setattr(tools.apps, "start", lambda _: None)
    result = tools.run_tool("open_url", {"url": "https://mail.google.com/"}, context([window]))
    assert result.ok == expected and title in result.message
    assert elapsed[0] == pytest.approx(1.5 if expected else 6, abs=0.11)


@pytest.mark.parametrize("url", [
    "https://mail.google.com/mail/?view=cm&to=unspoken@example.org",
    "https://accounts.google.com/login?login_hint=unspoken@example.org",
    "https://mail.google.com/mail/#compose?body=unsaid",
])
def test_open_url_confirms_unsaid_login_or_draft_params(monkeypatch, url):
    monkeypatch.setattr(tools.apps, "start", Mock())
    confirm = Mock(return_value=False)
    result = tools.run_tool("open_url", {"url": url}, context(confirm=confirm))
    assert not result.ok and result.message == tools.DECLINED_MESSAGE
    assert confirm.call_args.args[0] == "text"
    tools.apps.start.assert_not_called()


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


def test_compose_email_opens_a_filled_draft_and_asks_only_for_unsaid_text(monkeypatch):
    opened = []
    monkeypatch.setattr(tools, "_open_web", lambda url, ctx: opened.append(url) or tools.ToolResult(True, "x", {"url": url}))
    asked = []
    ctx = tools.ToolContext("test@gmail.com adresine merhaba yaz", None, lambda *a: asked.append(a) or False)
    result = tools.run_tool("compose_email", {"to": "test@gmail.com", "subject": "", "body": "merhaba"}, ctx)
    assert result.ok and "gönderilmedi" in result.message and not asked
    assert opened == ["https://mail.google.com/mail/?view=cm&fs=1&to=test%40gmail.com&body=merhaba"]
    assert tools.run_tool("compose_email", {"to": "test@gmail.com", "body": "başka bir metin"}, ctx).message == tools.DECLINED_MESSAGE
    assert len(opened) == 1 and len(asked) == 1


def test_opened_apps_leave_the_kill_on_close_job(monkeypatch):
    import subprocess
    from localdive.tools import apps
    calls = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: calls.append((cmd, kw)))
    apps.start("https://example.com/?a=1&b=2")
    cmd, kw = calls[0]
    assert cmd[-2:] == ["https://example.com/?a=1&b=2", ""] and kw["creationflags"] & apps.CREATE_BREAKAWAY_FROM_JOB
    def refuse(*a, **k):
        raise PermissionError
    monkeypatch.setattr(subprocess, "Popen", refuse)
    opened = []
    monkeypatch.setattr(apps.os, "startfile", lambda *a: opened.append(a))
    apps.start("x")
    assert opened == [("x", "open", "")]


def test_open_private_uses_the_browser_switch(monkeypatch):
    launched = []
    monkeypatch.setattr(tools.apps, "private_browser", lambda: (r"C:\Chrome\chrome.exe", "--incognito"))
    window = WindowInfo(9, "YouTube - Google Chrome", "chrome.exe", (0, 0, 800, 600), 0, False, False, True)
    windows = []
    monkeypatch.setattr(tools.apps, "start", lambda *a: launched.append(a) or windows.append(window))
    monkeypatch.setattr(tools, "_windows", lambda ctx: list(windows))
    result = tools.run_tool("open_private", {"url": "https://youtube.com"}, tools.ToolContext("gizli youtube", None, lambda *a: False))
    assert result.ok and launched == [(r"C:\Chrome\chrome.exe", "--incognito https://youtube.com")]
