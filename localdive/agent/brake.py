"""Policy checks on the actual Windows target of a Pilot action."""
from __future__ import annotations

import re
from dataclasses import replace

from . import hands, policy, uia
from .world import is_own_window

LOOKUP = re.compile(r"\b(?:search|ara|arama|adres|address|bul)\b", re.I)
ADS = re.compile(r"\b(?:ad|ads|advertisement|sponsored|sponsorlu|reklam\w*)\b", re.I)
TERMINALS = {"windowsterminal", "cmd", "powershell", "pwsh", "wt", "openconsole", "conhost"}
TERMINAL_REQUEST = re.compile(r"\b(?:terminal\w*|cmd|powershell\w*|pwsh|wt|komut istemi\w*|claude\w*|codex\w*)\b", re.I)
FORBIDDEN = ({"alt", "f4"}, {"win", "r"}, {"win", "x"}, {"win", "l"},
             {"ctrl", "alt", "delete"}, {"ctrl", "enter"}, {"alt", "s"})
CLICK = {*hands.CLICKS, "drag", "mouse_down"}


def focused_element():
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            control = auto.GetFocusedControl()
            if control is not None:
                return uia.Element(0, control.Name or "", control.ControlTypeName, (0, 0, 0, 0),
                                   control.AutomationId or "", in_document=uia.in_document(control))
    except Exception:
        return None


def own_window(window):
    return window is not None and (
        is_own_window(window) or (window.process or "").casefold() == "localdive.exe"
        or window.title.casefold() in {"localdive", "localdive tepsi"}
    )


def check(action, said, *, foreground=None, point=None, point_window=None,
          hit=None, focused=None, clicked=None, held_keys=(), dialog=False, blocked_apps=(), known_windows=None):
    kind = action.kind
    window = (hit.window if hit else None) or point_window
    process = (foreground.process or "").casefold().removesuffix(".exe") if foreground else ""
    if kind not in {"note", "wait", "hover"}:
        for target in (window, foreground if kind not in CLICK else None):
            if target is not None and (target.process or "").casefold() in blocked_apps:
                return policy.Verdict("block", f"{target.process} dokunulmayacak uygulamalar listesinde.")
    terminal_blocked = process in TERMINALS and not TERMINAL_REQUEST.search(said)
    if kind in CLICK and (own_window(window) or (window is None and own_window(foreground))):
        return policy.Verdict("block", "LocalDive penceresine tıklanamaz.")
    if kind in {"hotkey", "key_down"}:
        names = set(action.keys) | set(held_keys)
        if any(combo <= names for combo in FORBIDDEN) or names == {"delete"}:
            return policy.Verdict("block", "Yasak kısayol: " + "+".join(sorted(names)))
        if terminal_blocked and ({"ctrl", "v"} <= names or {"shift", "insert"} <= names
                                 or (not names & {"ctrl", "alt", "win"} and
                                     any(len(k) == 1 or k == "space" for k in action.keys))):
            return policy.Verdict("block", "Kullanıcı terminale yazmayı istemedi.")
    if kind in CLICK:
        if hit and hit.ad and not ADS.search(said):
            return policy.Verdict("block", "Hedef bir reklam. Kullanıcı reklam istemedi.")
        probe = replace(action, kind="click", x=0, y=0, target=hit.name if hit else "")
        verdict = policy.check(probe, policy.PolicyContext(
            said_text=said, hit=hit, foreground=foreground, point=point,
            point_window=point_window, foreground_is_dialog=dialog))
        if (verdict.kind == "confirm" and verdict.reason.startswith(policy.CLOSE_LABEL) and known_windows is not None
                and window is not None and window.hwnd not in known_windows and not window.title.startswith("*")):
            # Tidying up a window the agent itself opened in this task (a wrong app, a stray panel) needs no
            # question. The user's windows still do, and so does the "save changes?" dialog.
            return policy.Verdict("allow")
        return verdict
    if kind == "type":
        if own_window(foreground):
            return policy.Verdict("block", "LocalDive penceresine yazılamaz.")
        if terminal_blocked:
            return policy.Verdict("block", "Kullanıcı terminale yazmayı istemedi.")
        if "\n" in action.text or "\r" in action.text:
            if any(combo <= ({"enter"} | set(held_keys)) for combo in FORBIDDEN):
                return policy.Verdict("block", "Yasak kısayol: Enter ile basılı tuşlar.")
        verdict = policy.check(action, policy.PolicyContext(said_text=said, foreground=foreground))
        value = action.text.strip()
        lookup = any(element and LOOKUP.search(element.name) for element in (focused, clicked))
        single_line = bool(re.fullmatch(r"[^\r\n]*(?:\r\n|\r|\n)?", action.text))
        # A short name typed in Explorer (rename, new folder) is visible and easy to undo.
        naming = process == "explorer" and len(value) <= 80
        if verdict.kind == "confirm_text" and ((single_line and (lookup or naming or process in {"calculator", "calculatorapp"}))
                                                or re.fullmatch(r"[+-]?\d+(?:[.,]\d+)?", value)):
            return policy.Verdict("allow")
        return verdict
    return policy.Verdict("allow")
