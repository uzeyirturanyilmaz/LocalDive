"""Mouse and keyboard only. The brake sees the real element under a click; it never helps the model aim."""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import re
import time

from localdive.agent import executor as ex, policy, uia
from localdive.agent.types import Action
from localdive.agent.world import list_windows

# The user's own windows and anything that could run code stay out of reach.
ALLOWED = {"chrome.exe", "explorer.exe", "applicationframehost.exe", "calculatorapp.exe", "systemsettings.exe",
           "searchhost.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe", "shellhost.exe"}
SHELLS = re.compile(r"\b(?:terminal|powershell|cmd|komut istemi|wsl|bash|regedit)\b", re.I)
ALIASES = {"return": "enter", "control": "ctrl", "super": "win", "meta": "win", "cmd": "win", "windows": "win",
           "page_down": "pagedown", "page_up": "pageup", "arrowdown": "down", "arrowup": "up", "arrowleft": "left",
           "arrowright": "right", "del": "delete", "escape": "esc"}
MIDDLE = {"triple_click": 3, "double_click": 2, "click": 1, "right_click": 1}


class Blocked(Exception):
    pass


def _front():
    return next((w for w in list_windows() if w.focused), None)


def _guard_window(window):
    if window is not None and window.process and window.process.casefold() not in ALLOWED:
        raise Blocked(f"izin verilmeyen pencere: {window.process}")


def glide(x, y):
    """Move the way a hand does: from where the pointer is, easing in and out."""
    w, h = ex.screen.size()
    point = ctypes.wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(point))
    sx, sy = point.x, point.y
    for i in range(1, 13):
        t = i / 12
        t = t * t * (3 - 2 * t)
        ex.mouse(round((sx + (x - sx) * t) * 65535 / (w - 1)), round((sy + (y - sy) * t) * 65535 / (h - 1)), ex.MOVE_ABS)
        time.sleep(0.01)


def _keys(keys):
    if len(keys) == 1 and len(keys[0]) == 1 and not keys[0].isalnum():
        return _type(keys[0])
    codes = []
    for k in keys:
        k = ALIASES.get(k.lower().replace("_l", "").replace("_r", ""), k.lower())
        code = ex.VK.get(k) or (ord(k.upper()) if len(k) == 1 and k.isalnum() else None)
        if code is None:
            raise Blocked(f"bilinmeyen tuş: {k}")
        codes.append(code)
    names = {ALIASES.get(k.lower(), k.lower()) for k in keys}
    if {"alt", "f4"} <= names or {"win", "r"} <= names or {"win", "x"} <= names or {"win", "l"} <= names:
        raise Blocked("yasak kısayol: " + "+".join(keys))
    ex._chord(codes)


def _type(text):
    for ch in text:
        if ch in "\r\n":
            ex._chord([ex.VK["enter"]])
            time.sleep(0.05)
            continue
        units = ch.encode("utf-16-le")
        for i in range(0, len(units), 2):
            unit = int.from_bytes(units[i:i + 2], "little")
            ex.key(0, unit, ex.KEY_UNICODE)
            ex.key(0, unit, ex.KEY_UNICODE | ex.KEY_UP)
        time.sleep(0.008)


def act(a: dict, said: str) -> str:
    """Do one action; returns the name of what was really under the pointer."""
    kind = a["kind"]
    w, h = ex.screen.size()
    under = ""
    if "x" in a:
        x, y = min(int(a["x"] * w), w - 1), min(int(a["y"] * h), h - 1)
        hit = uia.element_at(x, y)
        under = hit.name[:60] if hit else ""
        if kind != "move":
            _guard_window(hit.window if hit else None)
        if kind in MIDDLE:
            verdict = policy.check(Action("click", x=1, y=1), policy.PolicyContext(
                said_text=said, hit=hit, foreground=_front(), point=(x, y), point_window=hit.window if hit else None))
            if verdict.kind != "allow":
                raise Blocked(f"riskli öğe: {verdict.reason}")
        glide(x, y)
        time.sleep(0.08)
    if kind in MIDDLE:
        down, up = (ex.RIGHT_DOWN, ex.RIGHT_UP) if kind == "right_click" else (ex.LEFT_DOWN, ex.LEFT_UP)
        for _ in range(MIDDLE[kind]):
            ex.mouse(0, 0, down)
            ex.mouse(0, 0, up)
            time.sleep(0.06)
    elif kind == "drag":
        ex.mouse(0, 0, ex.LEFT_DOWN)
        time.sleep(0.15)
        glide(int(a["x2"] * (w - 1)), int(a["y2"] * (h - 1)))
        time.sleep(0.25)
        ex.mouse(0, 0, ex.LEFT_UP)
    elif kind == "scroll":
        ex.mouse(0, 0, ex.WHEEL, 120 * max(-15, min(15, a["amount"])))
    elif kind == "type":
        front = _front()
        _guard_window(front)
        if front and "searchhost" in front.process.casefold() and SHELLS.search(a["text"]):
            raise Blocked("terminal açmak yasak")
        _type(a["text"])
    elif kind == "keys":
        _guard_window(_front() if "win" not in a["keys"] else None)
        _keys(a["keys"])
    elif kind == "wait":
        time.sleep(1.5)
    return under
