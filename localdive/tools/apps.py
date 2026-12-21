"""Resolve Windows Start entries and work with their top-level windows."""
from __future__ import annotations

import base64
import ctypes
import json
import os
import subprocess
import sys
import time
import unicodedata
import winreg
from functools import lru_cache
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.casefold().replace("ı", "i"))
    return " ".join("".join(c for c in value if not unicodedata.combining(c)).split())


CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def start(target: str, arguments: str = "") -> None:
    """Open a file, app or URL that must outlive LocalDive. A plain os.startfile puts the new app in
    LocalDive's kill-on-close job, so closing LocalDive killed the user's Chrome ("Chrome doğru bir
    şekilde kapatılmadı"). A short helper outside the job opens it instead."""
    try:
        subprocess.Popen([sys.executable, "-I", "-S", "-c", "import os, sys; os.startfile(sys.argv[1], 'open', sys.argv[2])",
                          str(target), arguments],
                         creationflags=CREATE_BREAKAWAY_FROM_JOB | subprocess.CREATE_NO_WINDOW,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:  # an outer job that forbids breakaway
        os.startfile(target, "open", arguments)


@dataclass(frozen=True)
class App:
    names: tuple[str, ...]
    target: str
    processes: tuple[str, ...] = ()
    app_id: bool = False

    def matches(self, window) -> bool:
        title, process = normalize(window.title), normalize(window.process)
        if process and self.processes:
            # Frame-hosted Store apps share a process and need a title match.
            if process not in ("applicationframehost.exe", "wwahost.exe"):
                return process in self.processes
        return any(title == normalize(name) or title.endswith(" - " + normalize(name))
                   for name in self.names)

    def launch(self) -> None:
        if self.app_id:
            subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + self.target])
        else:
            start(self.target)


BUILTINS = (
    App(("Not Defteri", "Notepad"), "notepad.exe", ("notepad.exe",)),
    App(("Hesap Makinesi", "Calculator"), "calc.exe", ("calculatorapp.exe", "calculator.exe", "calc.exe")),
    App(("Dosya Gezgini", "File Explorer", "Explorer"), "explorer.exe", ("explorer.exe",)),
    App(("Ayarlar", "Settings", "ms-settings:"), "ms-settings:", ("systemsettings.exe",)),
)


def _start_entry(name: str, shortcuts: list[Path]) -> dict | None:
    # Shell.Application enumerates the same AppsFolder namespace as the Start menu.
    # Encode input as data, separate from the PowerShell source.
    payload = base64.b64encode(json.dumps({"name": name, "links": [str(p) for p in shortcuts]}).encode()).decode()
    script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$entryRequest = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('PAYLOAD')) | ConvertFrom-Json
if ($entryRequest.links.Count) {
    $shell = New-Object -ComObject WScript.Shell
    $link = $entryRequest.links[0]
    $target = $shell.CreateShortcut($link).TargetPath
    @{ target = $link; process = [IO.Path]::GetFileName($target) } | ConvertTo-Json -Compress
} else {
    $shell = New-Object -ComObject Shell.Application
    $entry = $shell.Namespace('shell:AppsFolder').Items() | Where-Object Name -EQ $entryRequest.name | Select-Object -First 1
    if ($entry) {
        $appId = $entry.ExtendedProperty('System.AppUserModel.ID')
        if (-not $appId) { $appId = $entry.Path }
        @{ target = $appId; app_id = $true } | ConvertTo-Json -Compress
    }
}
""".replace("PAYLOAD", payload)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode()
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True, encoding="utf-8-sig", errors="replace", timeout=5,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return json.loads(result.stdout) if result.returncode == 0 and result.stdout.strip() else None


def resolve_app(name: str) -> App | None:
    wanted = normalize(name)
    for app in BUILTINS:
        if wanted in map(normalize, app.names):
            return app
    shortcuts = []
    for var in ("APPDATA", "ProgramData"):
        if root := os.environ.get(var):
            programs = Path(root) / "Microsoft/Windows/Start Menu/Programs"
            shortcuts.extend(p for p in programs.rglob("*.lnk") if normalize(p.stem) == wanted)
    try:
        entry = _start_entry(name, shortcuts[:1])
    except (OSError, subprocess.TimeoutExpired):
        entry = None
    if entry and entry.get("target"):
        process = normalize(entry.get("process") or "")
        # Shared host executables do not uniquely identify the shortcut's app.
        processes = (process,) if process.endswith(".exe") and process not in (
            "explorer.exe", "cmd.exe", "powershell.exe", "rundll32.exe", "msedge_proxy.exe", "chrome_proxy.exe",
        ) else ()
        return App((name,), entry["target"], processes, entry.get("app_id", False))
    if shortcuts:
        return App((name,), str(shortcuts[0]))
    return None


def _focus_api():
    user32 = ctypes.windll.user32
    hwnd, flag, dword = wintypes.HWND, wintypes.BOOL, wintypes.DWORD
    signatures = {
        "GetForegroundWindow": ((), hwnd),
        "GetAncestor": ((hwnd, wintypes.UINT), hwnd),
        "IsIconic": ((hwnd,), flag),
        "IsWindow": ((hwnd,), flag),
        "ShowWindowAsync": ((hwnd, ctypes.c_int), flag),
        "SetForegroundWindow": ((hwnd,), flag),
        "BringWindowToTop": ((hwnd,), flag),
        "SwitchToThisWindow": ((hwnd, flag), None),
        "GetWindowThreadProcessId": ((hwnd, ctypes.POINTER(dword)), dword),
        "AttachThreadInput": ((dword, dword, flag), flag),
        "PeekMessageW": ((ctypes.POINTER(wintypes.MSG), hwnd, wintypes.UINT, wintypes.UINT, wintypes.UINT), flag),
    }
    for name, (args, result) in signatures.items():
        function = getattr(user32, name)
        function.argtypes, function.restype = args, result
    return user32


def _poll(predicate, timeout: float = 0.3) -> bool:
    deadline = time.monotonic() + timeout
    while not predicate():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.015, remaining))
    return True


def focus(window) -> bool:
    from localdive.agent import executor

    user32 = _focus_api()
    hwnd = window.hwnd
    if not hwnd or not user32.IsWindow(hwnd):
        return False

    def foreground():
        front = user32.GetForegroundWindow()
        return bool(front and (front == hwnd or user32.GetAncestor(front, 3) == hwnd))  # GA_ROOTOWNER

    if user32.IsIconic(hwnd):
        user32.ShowWindowAsync(hwnd, 9)  # SW_RESTORE
        if not _poll(lambda: not user32.IsIconic(hwnd)):
            return False
        if _poll(foreground):
            return True

    user32.SetForegroundWindow(hwnd)
    if _poll(foreground):
        return True

    executor.tap_virtual_key(0xE8)  # Unassigned virtual key.
    user32.PeekMessageW(ctypes.byref(wintypes.MSG()), None, 0, 0, 0)  # Ensure this thread has a queue.
    current_thread = ctypes.windll.kernel32.GetCurrentThreadId()
    front = user32.GetForegroundWindow()
    front_thread = user32.GetWindowThreadProcessId(front, None) if front else 0
    attached = (front_thread and front_thread != current_thread
                and user32.AttachThreadInput(current_thread, front_thread, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(current_thread, front_thread, False)
    if _poll(foreground):
        return True

    user32.SwitchToThisWindow(hwnd, True)
    if _poll(foreground):
        return True

    user32.ShowWindowAsync(hwnd, 6)  # SW_MINIMIZE
    _poll(lambda: user32.IsIconic(hwnd))
    user32.ShowWindowAsync(hwnd, 9)
    return _poll(lambda: not user32.IsIconic(hwnd) and foreground())


def browser_name(prog_id: str) -> str | None:
    if prog_id == "ChromeHTML": return "Google Chrome"
    if prog_id == "BraveHTML": return "Brave"
    if prog_id == "MSEdgeHTM": return "Microsoft Edge"
    if prog_id.startswith("FirefoxURL"): return "Firefox"
    if prog_id == "OperaStable": return "Opera"
    return None


PRIVATE_MODE = {"Google Chrome": ("chrome.exe", "--incognito"), "Brave": ("brave.exe", "--incognito"),
                "Microsoft Edge": ("msedge.exe", "--inprivate"), "Firefox": ("firefox.exe", "-private-window"),
                "Opera": ("opera.exe", "--private")}


def private_browser() -> tuple[str, str] | None:
    """(exe path, private-window switch) of the default browser, else of an installed one."""
    preferred = PRIVATE_MODE.get(default_browser() or "")
    for exe, flag in dict.fromkeys(filter(None, (preferred, *PRIVATE_MODE.values()))):
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                path = winreg.QueryValue(root, r"Software\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + exe)
            except OSError:
                continue
            path = path.strip('"')
            if Path(path).is_file():
                return path, flag
    return None


@lru_cache(maxsize=1)
def default_browser() -> str | None:
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice")
        try:
            prog_id, _ = winreg.QueryValueEx(key, "ProgId")
        finally:
            winreg.CloseKey(key)
        return browser_name(prog_id)
    except OSError:
        return None
