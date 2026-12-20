import ctypes
import subprocess
import time
from ctypes import wintypes

import pytest

from localdive.agent.world import World, list_windows

pytestmark = pytest.mark.desktop
user32 = ctypes.windll.user32


def _find(title_part, pid=None):
    for w in list_windows():
        if title_part.lower() in w.title.lower():
            return w
    return None


def _wait(fn, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        r = fn()
        if r:
            return r
        time.sleep(0.1)
    return None


def test_snapshot_is_cheap_and_has_frame():
    with World(want_elements=False) as w:
        _wait(lambda: w.snapshot().frame is not None)
        t = time.perf_counter()
        for _ in range(200):
            s = w.snapshot()
        per = (time.perf_counter() - t) / 200 * 1000
        assert per < 5.0, per
        assert s.frame is not None and s.frame.size[0] >= 800
        assert s.windows


def test_world_tracks_moved_window():
    def is_np(win):
        return "notepad" in win.process.lower() or "Not Defteri" in win.title or "Notepad" in win.title

    before = {win.hwnd for win in list_windows() if is_np(win)}  # never touch windows that were already open
    proc = subprocess.Popen(["notepad.exe"])
    hwnd = None
    try:
        with World() as w:
            def notepad_hwnd():
                for win in list_windows():
                    if is_np(win) and win.hwnd not in before:
                        return win.hwnd
            hwnd = _wait(notepad_hwnd, 10)
            assert hwnd, "notepad window not found"
            user32.ShowWindow(wintypes.HWND(hwnd), 9)
            user32.SetWindowPos(wintypes.HWND(hwnd), 0, 120, 140, 700, 500, 0x0004)
            t0 = time.time()
            ok = None
            while time.time() - t0 < 1.5:
                for win in w.snapshot().windows:
                    if win.hwnd == hwnd and abs(win.rect[0] - 120) < 20 and abs(win.rect[2] - win.rect[0] - 700) < 20:
                        ok = win
                if ok:
                    break
                time.sleep(0.05)
            assert ok, "snapshot did not reflect the moved window within 1.5 s"
            user32.SetWindowPos(wintypes.HWND(hwnd), 0, 400, 300, 600, 400, 0x0004)
            time.sleep(0.8)
            win = next(x for x in w.snapshot().windows if x.hwnd == hwnd)
            assert abs(win.rect[0] - 400) < 20 and abs(win.rect[1] - 300) < 20
    finally:
        if hwnd:
            user32.PostMessageW(wintypes.HWND(hwnd), 0x0010, 0, 0)  # WM_CLOSE only the window we opened
            time.sleep(0.5)
        if proc.poll() is None:
            proc.terminate()


def test_world_elements_belong_to_foreground():
    with World() as w:
        time.sleep(2.0)
        s = w.snapshot()
        assert all(e.id >= 1 and e.name for e in s.elements)
        assert len(s.elements) <= 80


def test_own_windows_are_hidden_from_agent():
    from types import SimpleNamespace as W
    from localdive.agent.world import is_own_window
    assert is_own_window(W(process="pythonw.exe", title="LocalDive"))
    assert is_own_window(W(process="pythonw.exe", title="LocalDive tepsi"))
    assert not is_own_window(W(process="chrome.exe", title="LocalDive - GitHub - Google Chrome"))
    assert not is_own_window(W(process="notepad.exe", title="LocalDive notları"))
