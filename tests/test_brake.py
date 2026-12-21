import pytest

from localdive.agent.brake import check
from localdive.agent.types import Action
from localdive.agent.uia import Element
from localdive.agent.world import WindowInfo


def window(process="chrome.exe", title="Pencere"):
    return WindowInfo(1, title, process, (0, 0, 1000, 700), 0, False, False, True)


def element(name, *, kind="Edit", **kw):
    return Element(1, name, kind, (10, 10, 160, 35), **kw)


@pytest.mark.parametrize("name", ["Search", "Ara", "Arama kutusu", "Adres çubuğu", "Address bar", "Bul"])
def test_lookup_from_focused_or_clicked_element(name):
    action = Action("type", text="önerilen sorgu\n")
    assert check(action, "", focused=element(name)).kind == "allow"
    assert check(action, "", clicked=element(name)).kind == "allow"
    assert check(action, "", focused=element("Mesaj")).kind == "confirm_text"


def test_typing_exceptions_and_dictation():
    assert check(Action("type", text="bir metin"), "bir metin yaz").kind == "allow"
    assert check(Action("type", text="42"), "").kind == "allow"
    assert check(Action("type", text="42 43"), "").kind == "confirm_text"
    assert check(Action("type", text="4+7="), "", foreground=window("CalculatorApp.exe")).kind == "allow"
    assert check(Action("type", text="sorgu\nbaşka metin"), "", focused=element("Ara")).kind == "confirm_text"


@pytest.mark.parametrize("process", ["WindowsTerminal.exe", "cmd.exe", "powershell.exe", "wt.exe"])
def test_terminal_needs_request(process):
    action = Action("type", text="dir")
    front = window(process)
    assert check(action, "dir yaz", foreground=front, focused=element("Ara")).kind == "block"
    for term in ("terminal", "Claude", "Codex"):
        assert check(action, f"{term} aç, dir yaz", foreground=front).kind == "allow"
        assert check(action, f"{term} aç", foreground=front).kind == "confirm_text"


@pytest.mark.parametrize("keys", [["alt", "f4"], ["win", "r"], ["win", "x"], ["win", "l"],
                                   ["delete", "alt", "ctrl"]])
def test_forbidden_chords_and_held_modifiers(keys):
    assert check(Action("hotkey", keys=keys), "").kind == "block"
    assert check(Action("key_down", keys=keys[-1:]), "", held_keys=keys[:-1]).kind == "block"


@pytest.mark.parametrize("name", ["Gönder", "Sil", "Pay", "Abone ol", "Pencereyi kapat", "İzin ver", "Tamam"])
def test_confirmation_uses_actual_element(name):
    assert check(Action("double_click"), "", hit=element(name, kind="Button"), dialog=True).kind == "confirm"


def test_own_windows_and_ads():
    action = Action("click")
    assert check(action, "", point_window=window("LocalDive.exe")).kind == "block"
    assert check(action, "", hit=element("Sonuç", ad=True)).kind == "block"
    assert check(action, "reklama tıkla", hit=element("Sonuç", ad=True)).kind == "allow"


def test_blocked_apps_are_never_touched():
    from localdive.agent import brake
    from localdive.agent.types import Action
    from localdive.agent.world import WindowInfo
    notes = WindowInfo(3, "game pass.txt, Not Defteri", "Notepad.exe", (0, 0, 800, 600), 0, False, False, True)
    other = WindowInfo(4, "Yaris", "explorer.exe", (0, 0, 800, 600), 0, False, False, True)
    deny = {"notepad.exe"}
    assert brake.check(Action("type", text="final"), "final", foreground=notes, blocked_apps=deny).kind == "block"
    assert brake.check(Action("click", x=1, y=1), "", foreground=notes, point=(5, 200), point_window=notes, blocked_apps=deny).kind == "block"
    # Clicking another window is still possible while the blocked one is in front.
    assert brake.check(Action("click", x=1, y=1), "", foreground=notes, point=(5, 200), point_window=other, blocked_apps=deny).kind == "allow"


def test_agent_may_close_only_windows_it_opened_itself():
    from localdive.agent import brake
    from localdive.agent.types import Action
    from localdive.agent.world import WindowInfo
    stray = WindowInfo(9, "Copilot", "copilotapp.exe", (0, 0, 800, 600), 0, False, False, True)
    close = lambda window, known: brake.check(Action("click", x=1, y=1), "", foreground=window, point=(790, 10),
                                              point_window=window, known_windows=known).kind
    assert close(stray, {1, 2}) == "allow"
    assert close(stray, {9}) == "confirm" and close(stray, None) == "confirm"
    dirty = WindowInfo(9, "*Adsız - Not Defteri", "notepad.exe", (0, 0, 800, 600), 0, False, False, True)
    assert close(dirty, {1}) == "confirm"
