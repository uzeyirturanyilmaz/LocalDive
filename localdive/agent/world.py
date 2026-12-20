"""Continuous perception: the latest frames, windows and focused-window elements, kept fresh by background
threads so the agent never reads a stale capture and window size/position does not matter."""
from __future__ import annotations

import ctypes
import threading
import time
from collections import deque
from ctypes import wintypes
from dataclasses import dataclass, field, replace

import numpy as np
from PIL import Image

from . import screen, uia
from .uia import Element

screen.dpi_aware()
_u = ctypes.windll.user32
_dwm = ctypes.windll.dwmapi
_u.GetForegroundWindow.restype = wintypes.HWND
_u.WindowFromPoint.argtypes = (wintypes.POINT,)
_u.WindowFromPoint.restype = wintypes.HWND
_u.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
_u.GetAncestor.restype = wintypes.HWND


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    process: str
    rect: tuple[int, int, int, int]  # left, top, right, bottom (visible frame, screen pixels)
    z: int  # 0 = top-most
    minimized: bool
    maximized: bool
    focused: bool = False


@dataclass
class Snapshot:
    frame: Image.Image | None
    prev_frames: list[Image.Image] = field(default_factory=list)
    windows: list[WindowInfo] = field(default_factory=list)
    elements: list[Element] = field(default_factory=list)
    ts: float = 0.0
    frame_ts: float = 0.0

    @property
    def foreground(self) -> WindowInfo | None:
        return next((w for w in self.windows if w.focused), None)

    def window_at(self, x: int, y: int) -> WindowInfo | None:
        for w in sorted(self.windows, key=lambda w: w.z):
            l, t, r, b = w.rect
            if not w.minimized and l <= x < r and t <= y < b:
                return w
        return None


def _title(h: int) -> str:
    n = _u.GetWindowTextLengthW(h)
    if n <= 0:
        return ""
    b = ctypes.create_unicode_buffer(n + 1)
    _u.GetWindowTextW(h, b, n + 1)
    return b.value


def _rect(h: int) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    if _dwm.DwmGetWindowAttribute(wintypes.HWND(h), 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:  # EXTENDED_FRAME
        _u.GetWindowRect(wintypes.HWND(h), ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


_proc_cache: dict[int, str] = {}


def _process(h: int) -> str:
    pid = wintypes.DWORD()
    _u.GetWindowThreadProcessId(wintypes.HWND(h), ctypes.byref(pid))
    if pid.value not in _proc_cache:
        try:
            import psutil
            _proc_cache[pid.value] = psutil.Process(pid.value).name()
        except Exception:
            _proc_cache[pid.value] = ""
    return _proc_cache[pid.value]


def _window_info(h: int, z: int, focused: bool, title: str | None = None) -> WindowInfo:
    return WindowInfo(h, _title(h) if title is None else title, _process(h), _rect(h), z,
                      bool(_u.IsIconic(wintypes.HWND(h))), bool(_u.IsZoomed(wintypes.HWND(h))), focused)


def window_at_point(x: int, y: int) -> WindowInfo | None:
    h = _u.WindowFromPoint(wintypes.POINT(x, y))
    root = _u.GetAncestor(h, 2) if h else None  # GA_ROOT
    if root and uia._class_name(root) in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        return None
    return _window_info(root, 0, root == _u.GetForegroundWindow()) if root else None


OWN_TITLES = ("localdive",)


def is_own_window(window) -> bool:
    """LocalDive's own island, tray flyout and marker layer: never shown to the agent as a target."""
    process = (window.process or "").casefold()
    return process in ("python.exe", "pythonw.exe") and window.title.casefold().startswith(OWN_TITLES)


def list_windows(own_pid_ok: bool = True) -> list[WindowInfo]:
    """Visible, titled, non-cloaked top-level windows, top of z-order first."""
    found: list[WindowInfo] = []
    fg = _u.GetForegroundWindow()
    fg = int(fg) if fg else 0

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        try:
            h = int(h)
            if not _u.IsWindowVisible(wintypes.HWND(h)):
                return True
            title = _title(h)
            if not title:
                return True
            cloaked = ctypes.c_int(0)
            _dwm.DwmGetWindowAttribute(wintypes.HWND(h), 14, ctypes.byref(cloaked), 4)
            if cloaked.value:
                return True
            ex = _u.GetWindowLongW(wintypes.HWND(h), -20)
            if ex & 0x80 and not ex & 0x40000:  # tool window without app-window flag
                return True
            info = _window_info(h, len(found), h == fg, title)
            if not is_own_window(info):
                found.append(info)
        except Exception:
            pass
        return True

    _u.EnumWindows(cb, 0)
    return found


class World:
    def __init__(self, fps: int = 10, window_poll_s: float = 0.25, element_poll_s: float = 1.0,
                 want_elements: bool = True):
        self.fps, self.window_poll_s, self.element_poll_s = fps, window_poll_s, element_poll_s
        self.want_elements = want_elements
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._frame: Image.Image | None = None
        self._frame_ts = 0.0
        self._changed: deque[Image.Image] = deque(maxlen=3)
        self._windows: list[WindowInfo] = []
        self._elements: list[Element] = []
        self._elements_hwnd = 0
        self._windows_ts = 0.0
        self._kick = threading.Event()
        self._fg_key: tuple = ()
        self.capture_count = 0
        self.changed_count = 0
        self.capture_backend = ""
        self._t0 = 0.0

    # ----------------------------------------------------------------- lifecycle
    def start(self) -> "World":
        if self._threads:
            return self
        self._stop.clear()
        self._t0 = time.monotonic()
        self._windows = list_windows()  # first snapshot is valid immediately
        self._windows_ts = time.time()
        try:
            self._frame = screen.capture()
            self._frame_ts = time.time()
            self._changed.append(self._frame)
        except Exception:
            pass
        for fn in (self._capture_loop, self._window_loop) + ((self._element_loop,) if self.want_elements else ()):
            t = threading.Thread(target=fn, name=f"world-{fn.__name__}", daemon=True)
            t.start()
            self._threads.append(t)
        return self

    def stop(self) -> None:
        self._stop.set()
        self._kick.set()
        for t in self._threads:
            t.join(timeout=3)
        self._threads = []

    def __enter__(self):
        return self.start()

    def __exit__(self, *a):
        self.stop()

    @property
    def capture_fps(self) -> float:
        dt = time.monotonic() - self._t0
        return self.capture_count / dt if dt > 0 else 0.0

    # ----------------------------------------------------------------- public
    def window_at(self, x: int, y: int) -> WindowInfo | None:
        return window_at_point(x, y)

    def snapshot(self) -> Snapshot:
        with self._lock:
            frames = list(self._changed)
            fg = _u.GetForegroundWindow()
            wins = list(self._windows)
            if not any(w.hwnd == fg and w.focused for w in wins):
                wins = [replace(w, focused=False) if w.focused else w for w in wins if w.hwnd != fg]
                own = fg and is_own_window(_window_info(fg, 0, True))
                if fg and not own:
                    wins.insert(0, _window_info(fg, 0, True))
            els = list(self._elements) if self._elements_hwnd == fg else []  # never another window's elements
            return Snapshot(frame=self._frame, prev_frames=frames[:-1][-2:], windows=wins,
                            elements=els, ts=time.time(), frame_ts=self._frame_ts)

    # ----------------------------------------------------------------- threads
    def _capture_loop(self) -> None:
        cam = None
        try:
            import dxcam
            cam = dxcam.create(output_color="RGB", processor_backend="numpy")
            self.capture_backend = "dxcam"
        except Exception:
            self.capture_backend = "mss"
        period = 1.0 / self.fps
        last_thumb = None
        while not self._stop.is_set():
            t0 = time.perf_counter()
            arr = None
            try:
                if cam is not None:
                    arr = cam.grab()  # None while the screen is unchanged
                    img = Image.fromarray(arr) if arr is not None else None
                else:
                    img = screen.capture()
            except Exception:
                img = None
            now = time.time()
            if img is not None:
                th = np.asarray(img.convert("L").resize((96, 54)), dtype=np.int16)
                is_new = last_thumb is None or float(np.abs(th - last_thumb).mean()) > 0.3
                with self._lock:
                    self._frame, self._frame_ts = img, now
                    if is_new:
                        self._changed.append(img)
                if is_new:
                    last_thumb = th
                    self.changed_count += 1
                self.capture_count += 1
            else:
                with self._lock:
                    self._frame_ts = now if self._frame is not None else 0.0  # still valid: screen unchanged
                self.capture_count += 1
            self._stop.wait(max(0.0, period - 0.008 - (time.perf_counter() - t0)))  # timer granularity ~15 ms

    def _window_loop(self) -> None:
        while not self._stop.is_set():
            try:
                wins = list_windows()
                with self._lock:
                    self._windows, self._windows_ts = wins, time.time()
                fg = next((w for w in wins if w.focused), None)
                key = (fg.hwnd, fg.rect, fg.title) if fg else ()
                if key != self._fg_key:
                    self._fg_key = key
                    self._kick.set()
            except Exception:
                pass
            self._stop.wait(self.window_poll_s)

    def _element_loop(self) -> None:
        try:
            import uiautomation as auto
        except Exception:
            return
        with auto.UIAutomationInitializerInThread():
            while not self._stop.is_set():
                self._kick.wait(self.element_poll_s)
                self._kick.clear()
                if self._stop.is_set():
                    break
                try:
                    hwnd = self._fg_key[0] if self._fg_key else 0
                    els = uia.focused_elements(80)
                    with self._lock:
                        self._elements, self._elements_hwnd = els, hwnd
                except Exception:
                    pass
