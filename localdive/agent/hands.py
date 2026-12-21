"""Interruptible Windows mouse and keyboard input for Pilot."""
from __future__ import annotations

import ctypes
import re
import threading
import time
from ctypes.wintypes import POINT

from . import executor as ex
from ..motion import min_jerk

ALIASES = {
    "return": "enter", "control": "ctrl", "super": "win", "meta": "win", "cmd": "win",
    "windows": "win", "page_down": "pagedown", "page_up": "pageup", "del": "delete",
    "escape": "esc", **{f"arrow{k}": k for k in ("left", "right", "up", "down")},
}
CLICKS = {
    "click": (ex.LEFT_DOWN, ex.LEFT_UP, 1),
    "double_click": (ex.LEFT_DOWN, ex.LEFT_UP, 2),
    "triple_click": (ex.LEFT_DOWN, ex.LEFT_UP, 3),
    "right_click": (ex.RIGHT_DOWN, ex.RIGHT_UP, 1),
    "middle_click": (0x20, 0x40, 1),
}


def key_name(key):
    key = re.sub(r"_[lr]$", "", key.strip().lower())
    return ALIASES.get(key, key)


def key_code(name):
    if len(name) == 1 and name.isascii() and name.isalnum():
        return ord(name.upper())
    if name in ex.VK:
        return ex.VK[name]
    if name == "insert":
        return 0x2D
    raise ValueError(f"Bilinmeyen tuş: {name}")


def cursor():
    point = POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


class Hands:
    def __init__(self, stopped):
        self.stopped = stopped
        self._lock = threading.Lock()
        self._keys = {}
        self._buttons = {}

    @property
    def held_keys(self):
        with self._lock:
            return set(self._keys)

    def _move(self, point, flags=0):
        w, h = ex.screen.size()
        x, y = point
        ex.mouse(round(x * 65535 / max(w - 1, 1)), round(y * 65535 / max(h - 1, 1)),
                 ex.MOVE_ABS | flags)

    def glide(self, point, duration=0.12):
        sx, sy = cursor()
        x, y = point
        started, t = time.monotonic(), 0.0
        while t < 1:
            if self.stopped.wait(0.006):
                return
            t = min(1.0, (time.monotonic() - started) / duration)
            with self._lock:
                if self.stopped.is_set():
                    return
                self._move((round(sx + (x - sx) * min_jerk(t)), round(sy + (y - sy) * min_jerk(t))))

    def _press(self, point, down, up):
        if self.stopped.is_set():
            return
        self._buttons[down] = up
        # Move and press in the same input event so a moving mouse cannot redirect the click.
        self._move(point, down)

    def _release_button(self, down):
        if down in self._buttons:
            ex.mouse(0, 0, self._buttons[down])
            del self._buttons[down]

    def execute(self, action, point=None, end=None, *, same_window=None, travel=0.12):
        """travel: seconds the mouse takes to the point, so that it arrives together with the cursor on screen."""
        kind = action.kind
        if point is not None and kind != "scroll":
            self.glide(point, travel)
        if same_window is not None and kind != "mouse_up" and not same_window():
            return False
        if kind in CLICKS:
            down, up, count = CLICKS[kind]
            for i in range(count):
                if i and self.stopped.wait(0.06):
                    break
                if i and same_window is not None and not same_window():
                    return False
                with self._lock:
                    self._press(point, down, up)
                    self._release_button(down)
        elif kind in {"drag", "mouse_down"}:
            with self._lock:
                self._press(point, ex.LEFT_DOWN, ex.LEFT_UP)
            if kind == "drag":
                try:
                    self.glide(end, duration=0.5)
                finally:
                    with self._lock:
                        self._release_button(ex.LEFT_DOWN)
        elif kind == "mouse_up":
            with self._lock:
                self._release_button(ex.LEFT_DOWN)
        elif kind == "scroll":
            with self._lock:
                if not self.stopped.is_set():
                    ex.mouse(0, 0, ex.WHEEL if action.direction == "vertical" else 0x1000,
                             120 * action.amount)
        elif kind in {"key_down", "key_up", "hotkey"}:
            self.keys(action.keys, kind, action.repeat)
        elif kind == "type":
            return self.type_text(action.text, same_window)
        return True

    def _key_up(self, name):
        if name in self._keys:
            ex.key(self._keys[name], flags=ex.KEY_UP)
            del self._keys[name]

    def keys(self, names, kind="hotkey", repeat=1):
        codes = {name: key_code(name) for name in names}
        for _ in range(repeat):
            with self._lock, ex.marking_injected_keys():
                if self.stopped.is_set():
                    return
                if kind == "key_up":
                    for name in names:
                        self._key_up(name)
                    return
                pressed = [name for name in codes if name not in self._keys]
                try:
                    for name in pressed:
                        self._keys[name] = codes[name]
                        ex.key(codes[name])
                finally:
                    if kind == "hotkey":
                        for name in reversed(pressed):
                            self._key_up(name)

    def type_text(self, text, same_window=None):
        for ch in text.replace("\r\n", "\n").replace("\r", "\n"):
            if same_window is not None and not same_window():
                return False
            if ch == "\n":
                self.keys(["enter"])
            else:
                units = ch.encode("utf-16-le")
                with self._lock, ex.marking_injected_keys():
                    if self.stopped.is_set():
                        return
                    for i in range(0, len(units), 2):
                        unit = int.from_bytes(units[i:i + 2], "little")
                        try:
                            ex.key(scan=unit, flags=ex.KEY_UNICODE)
                        finally:
                            ex.key(scan=unit, flags=ex.KEY_UNICODE | ex.KEY_UP)
            if self.stopped.wait(0.008):
                return
        return True

    def release(self):
        with self._lock, ex.marking_injected_keys():
            for name in reversed(tuple(self._keys)):
                self._key_up(name)
            for down in tuple(self._buttons):
                self._release_button(down)
