"""SendInput executor. All real input goes through `mouse()` / `key()` so tests can fake them."""
from __future__ import annotations

import ctypes
import re
import time
from contextlib import contextmanager

from . import screen
from .actions import POINTER
from .types import Action

screen.dpi_aware()

MOVE_ABS = 0x8001
LEFT_DOWN, LEFT_UP, RIGHT_DOWN, RIGHT_UP, WHEEL = 0x0002, 0x0004, 0x0008, 0x0010, 0x0800
KEY_UP, KEY_UNICODE = 0x0002, 0x0004

VK = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "enter": 0x0D, "return": 0x0D,
      "tab": 9, "esc": 0x1B, "escape": 0x1B, "space": 0x20, "backspace": 8, "delete": 0x2E, "home": 0x24,
      "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
      **{f"f{i}": 0x6F + i for i in range(1, 13)}}


class _MI(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_void_p)]


class _KI(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_void_p)]


class _U(ctypes.Union):
    _fields_ = [("mi", _MI), ("ki", _KI)]


class _IN(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("u", _U)]


def mouse(x: int, y: int, flags: int, data: int = 0) -> None:
    ctypes.windll.user32.SendInput(1, ctypes.byref(_IN(0, _U(mi=_MI(x, y, data & 0xFFFFFFFF, flags, 0, None)))),
                                   ctypes.sizeof(_IN))


def key(vk: int = 0, scan: int = 0, flags: int = 0) -> None:
    ctypes.windll.user32.SendInput(1, ctypes.byref(_IN(1, _U(ki=_KI(vk, scan, flags, 0, None)))), ctypes.sizeof(_IN))


sleep = time.sleep  # replaced in tests
injecting_until = 0.0  # monotonic deadline read by the Esc watcher

_URLISH = re.compile(r"(?:https?://[^\s]+|(?:[a-z0-9-]+\.)+(?:com|org|net|google|tr)(?:[/:?#][^\s]*)?)", re.I)
_SEARCHISH = re.compile(r"search|ara\b|arama|address|adres|url", re.I)


def _move(x: int, y: int) -> None:
    w, h = screen.size()
    for i in range(1, 9):
        mouse(round(x * i / 8 * 65535 / max(w - 1, 1)), round(y * i / 8 * 65535 / max(h - 1, 1)), MOVE_ABS)
        sleep(0.018)


def _click(x: int, y: int, kind: str) -> None:
    _move(x, y)
    down, up = (RIGHT_DOWN, RIGHT_UP) if kind == "right_click" else (LEFT_DOWN, LEFT_UP)
    mouse(0, 0, down)
    mouse(0, 0, up)
    if kind == "double_click":
        mouse(0, 0, down)
        mouse(0, 0, up)


def _replaces_field(action: Action) -> bool:
    return bool(_SEARCHISH.search(action.target) or _URLISH.fullmatch(action.text.strip()))


def should_press_enter(action: Action) -> bool:
    """Auto-Enter rules ported from mini_agent: explicit trailing newline, search/address targets, URLs."""
    if action.text.endswith(("\n", "\r")):
        return True
    return _replaces_field(action)


def _chord(codes: list[int]) -> None:
    for code in codes:
        key(code)
    for code in reversed(codes):
        key(code, flags=KEY_UP)


@contextmanager
def marking_injected_keys():
    global injecting_until
    injecting_until = float("inf")
    try:
        yield
    finally:
        injecting_until = time.monotonic() + 0.3


def tap_virtual_key(vk: int) -> None:
    send_input = ctypes.windll.user32.SendInput
    send_input.argtypes = (ctypes.c_uint, ctypes.POINTER(_IN), ctypes.c_int)
    send_input.restype = ctypes.c_uint
    inputs = (_IN * 2)(*(_IN(1, _U(ki=_KI(vk, 0, flags, 0, None))) for flags in (0, KEY_UP)))
    with marking_injected_keys():
        sent = send_input(len(inputs), inputs, ctypes.sizeof(_IN))
        if sent == 1:
            key(vk, flags=KEY_UP)


def _send_keys(action: Action) -> None:
    with marking_injected_keys():
        if action.kind == "hotkey":
            codes = [VK.get(k) or (ord(k.upper()) if len(k) == 1 and k.isalnum() else None) for k in action.keys]
            _chord([code for code in codes if code])
        else:
            if action.text.strip() and _replaces_field(action):
                _chord([VK["ctrl"], ord("A")])
            for c in action.text.rstrip("\r\n"):
                key(scan=ord(c), flags=KEY_UNICODE)
                key(scan=ord(c), flags=KEY_UNICODE | KEY_UP)
                sleep(0.012)
            if action.text.strip() and should_press_enter(action):
                _chord([VK["enter"]])


def do(action: Action, screen_xy: tuple[int, int] | None) -> None:
    kind = action.kind
    if kind in POINTER:
        if screen_xy is None:
            raise ValueError("pointer action needs screen coordinates")
        _click(screen_xy[0], screen_xy[1], kind)
    elif kind in ("type", "hotkey"):
        if kind == "type" and screen_xy is not None:
            _click(screen_xy[0], screen_xy[1], "click")
            sleep(0.35)
        _send_keys(action)
    elif kind == "scroll":
        mouse(0, 0, WHEEL, 120 if action.direction == "up" else -120)
    # wait / done / fail: nothing to send
