"""Resolve Windows Start entries and work with their top-level windows."""
from __future__ import annotations

import base64
import ctypes
import json
import os
import subprocess
import unicodedata
import winreg
from functools import lru_cache
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.casefold().replace("ı", "i"))
    return " ".join("".join(c for c in value if not unicodedata.combining(c)).split())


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
            os.startfile(self.target)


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


def focus(window) -> bool:
    user32 = ctypes.windll.user32
    hwnd = wintypes.HWND(window.hwnd)
    if window.minimized:
        user32.ShowWindowAsync(hwnd, 9)  # SW_RESTORE
    if not window.focused or window.minimized:
        user32.SetForegroundWindow(hwnd)
    if user32.GetForegroundWindow() == window.hwnd:
        return True
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            control = auto.ControlFromHandle(window.hwnd)
            if control is not None:
                control.SetFocus()
                return True  # The caller verifies foreground state.
    except Exception:
        pass
    return False


def browser_name(prog_id: str) -> str | None:
    if prog_id == "ChromeHTML": return "Google Chrome"
    if prog_id == "BraveHTML": return "Brave"
    if prog_id == "MSEdgeHTM": return "Microsoft Edge"
    if prog_id.startswith("FirefoxURL"): return "Firefox"
    if prog_id == "OperaStable": return "Opera"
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
