"""Small Win32 helpers (capture exclusion, click-through, autostart)."""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from pathlib import Path

WDA_NONE = 0x0
WDA_EXCLUDEFROMCAPTURE = 0x11
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "LocalDive"

_ok = sys.platform == "win32"
if _ok:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    _user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    _user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    _dwmapi = ctypes.WinDLL("dwmapi")
    _dwmapi.DwmFlush.restype = ctypes.c_long


def exclude_from_capture(hwnd: int) -> bool:
    """Hide the window from screen capture (mss, DXGI, PrintWindow of the desktop)."""
    if not _ok or not hwnd:
        return False
    return bool(_user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))


def can_wait_for_frame() -> bool:
    return _ok


def wait_for_frame() -> bool:
    """Blocks until the desktop has been composed once, which happens at the screen's own refresh rate."""
    return _ok and _dwmapi.DwmFlush() == 0


def include_in_capture(hwnd: int) -> bool:
    if not _ok or not hwnd:
        return False
    return bool(_user32.SetWindowDisplayAffinity(hwnd, WDA_NONE))


def set_click_through(hwnd: int, enabled: bool) -> None:
    """Mouse events fall through the window (WS_EX_TRANSPARENT) when enabled."""
    if not _ok or not hwnd:
        return
    style = _user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    new = (style | WS_EX_LAYERED | WS_EX_TRANSPARENT) if enabled else (style & ~WS_EX_TRANSPARENT)
    if new != style:
        _user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, new)


def startup_command(root: Path) -> str:
    return f'"{root / "LocalDive.exe"}"'


def startup_enabled() -> bool:
    if not _ok:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_NAME)
            return True
    except OSError:
        return False


def set_startup(enabled: bool, root: Path) -> bool:
    if not _ok:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if enabled:
                winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, startup_command(root))
            else:
                try:
                    winreg.DeleteValue(k, RUN_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False
