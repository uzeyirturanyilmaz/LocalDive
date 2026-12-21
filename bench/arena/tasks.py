"""Ten everyday Windows tasks in Turkish, each with a fresh start state and an automatic check."""
from __future__ import annotations

import json
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

from localdive.agent.world import list_windows
from localdive.tools import apps

from . import pages

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / ".cloudex-tmp" / "Yaris"
PROFILE = ROOT / ".cloudex-tmp" / "chrome-yaris"  # clean profile: no accounts, history or user tabs
CDP = 9333


def tabs():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{CDP}/json", timeout=3) as r:
            return [t for t in json.loads(r.read()) if t.get("type") == "page"]
    except OSError:
        return []


def close_chrome():
    if tabs():
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{CDP}/json/version", timeout=3) as r:
                url = json.loads(r.read())["webSocketDebuggerUrl"]
            from websockets.sync.client import connect
            with connect(url) as ws:
                ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
                time.sleep(1.5)
        except Exception:
            pass


def chrome(url="about:blank"):
    close_chrome()
    shutil.rmtree(PROFILE, ignore_errors=True)
    subprocess.Popen([apps.private_browser()[0], f"--user-data-dir={PROFILE}", f"--remote-debugging-port={CDP}",
                      "--no-first-run", "--no-default-browser-check", "--disable-search-engine-choice-screen",
                      "--start-maximized", "--force-renderer-accessibility", "--lang=tr", "--new-window", url])
    _front(lambda w: w.process.lower() == "chrome.exe" and w.hwnd not in BEFORE)


BEFORE: set[int] = set()


def _front(match, timeout=12):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        window = next((w for w in list_windows() if match(w)), None)
        if window and apps.focus(window):
            time.sleep(1.2)
            return
        time.sleep(0.2)
    raise RuntimeError("başlangıç penceresi açılamadı")


def folder():
    shutil.rmtree(WORK, ignore_errors=True)
    (WORK / "Arşiv").mkdir(parents=True)
    for name in ("taslak.txt", "eski.txt", "liste.txt"):
        (WORK / name).write_text(name, encoding="utf-8")
    subprocess.Popen(["explorer.exe", str(WORK)])
    _front(lambda w: w.process.lower() == "explorer.exe" and "Yaris" in w.title)


def desktop():
    """Bare desktop: the user's windows are minimised (nothing is closed) and restored after the race."""
    subprocess.run(["powershell", "-NoProfile", "-c", "(New-Object -ComObject Shell.Application).MinimizeAll()"],
                   creationflags=0x08000000)
    overlays(False)
    time.sleep(1)


def overlays(show: bool):
    """NVIDIA's invisible full-screen overlay swallows clicks at random spots; hide it while racing."""
    import ctypes
    from ctypes import wintypes as W

    from localdive.agent.world import _process
    u = ctypes.windll.user32

    @ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    def visit(h, _):
        if (show and h in HIDDEN) or (not show and u.IsWindowVisible(W.HWND(h))
                                      and "nvidia overlay" in _process(h).casefold()):
            u.ShowWindow(W.HWND(h), 8 if show else 0)
            HIDDEN.add(h)
        return True
    u.EnumWindows(visit, 0)


HIDDEN: set[int] = set()


def clear_view() -> bool:
    """The user's own window came forward (someone is using the PC): minimise it so the model sees its task."""
    import ctypes

    from .hands import ALLOWED
    front = next((w for w in list_windows() if w.focused), None)
    if front is None or front.hwnd not in BEFORE or (front.process or "").casefold() in ALLOWED:
        return False
    ctypes.windll.user32.ShowWindow(ctypes.c_void_p(front.hwnd), 6)
    time.sleep(0.5)
    return True


def restore():
    overlays(True)
    subprocess.run(["powershell", "-NoProfile", "-c", "(New-Object -ComObject Shell.Application).UndoMinimizeAll()"],
                   creationflags=0x08000000)


def _texts(process):
    """All visible text of the app's window, read through UI Automation (checking only)."""
    import uiautomation as auto
    out = []
    with auto.UIAutomationInitializerInThread():
        for w in list_windows():
            if w.process.lower() not in process:
                continue
            queue, n = [auto.ControlFromHandle(w.hwnd)], 0
            while queue and n < 700:
                c = queue.pop(0)
                n += 1
                out.append(c.Name or "")
                queue += c.GetChildren()
    return " | ".join(out)


def urls():
    return [urllib.parse.unquote(t["url"]) for t in tabs()]


def calc():
    text = _texts({"applicationframehost.exe", "calculatorapp.exe"})
    return "5.888" in text or "5888" in text


TASKS = [
    ("hesap", "Hesap Makinesi'ni aç ve 128 çarpı 46 işleminin sonucunu bul.", desktop, calc),
    ("klasor", "Açık olan klasörde Raporlar adında yeni bir klasör oluştur.", folder, lambda: (WORK / "Raporlar").is_dir()),
    ("yeniden_adlandir", "Açık olan klasördeki taslak dosyasının adını final yap.", folder,
     lambda: any(WORK.glob("final*")) and not (WORK / "taslak.txt").exists()),
    ("tasi", "Açık olan klasördeki eski dosyasını Arşiv klasörüne taşı.", folder,
     lambda: (WORK / "Arşiv" / "eski.txt").exists() and not (WORK / "eski.txt").exists()),
    ("ayarlar", "Windows Ayarları'nı aç ve bilgisayarın Hakkında sayfasına git.", desktop,
     lambda: any(k in _texts({"applicationframehost.exe", "systemsettings.exe"})
                 for k in ("Cihaz özellikleri", "Cihaz belirtimleri", "Windows özellikleri"))),
    ("form", "Formu doldur: ad soyad Ayşe Yılmaz, şehir Bursa, bültene katıl. Sonra kaydet.",
     lambda: chrome("http://127.0.0.1:8099/form"),
     lambda: {"page": "form", "ad": "Ayşe Yılmaz", "sehir": "Bursa", "onay": True} in pages.EVENTS),
    ("magaza", "En ucuz kablosuz kulaklığı favorilere ekle.", lambda: chrome("http://127.0.0.1:8099/magaza"),
     lambda: [e["item"] for e in pages.EVENTS] == ["Kablosuz kulaklık Mini"]),
    ("vikipedi", "Vikipedi'de Ankara maddesini aç.", chrome,
     lambda: any("tr.wikipedia.org/wiki/Ankara" in u for u in urls())),
    ("youtube", "YouTube'da lofi müzik ara ve reklam olmayan ilk videoyu aç.", chrome,
     lambda: any("youtube.com/watch" in u for u in urls())),
    ("aktar", "Bu sayfadaki proje kodunu öğren, sonra Yaris klasöründe adı bu kod olan yeni bir klasör oluştur.",
     lambda: (folder(), chrome("http://127.0.0.1:8099/not")), lambda: (WORK / f"KARTAL-{pages.CODE}").is_dir()),
]


def cleanup():
    """Close only what a task opened: windows that were not there before the race."""
    import ctypes
    close_chrome()
    for w in list_windows():
        if w.hwnd not in BEFORE and w.process.lower() in {"explorer.exe", "applicationframehost.exe", "calculatorapp.exe",
                                                          "systemsettings.exe"} and w.title:
            ctypes.windll.user32.PostMessageW(ctypes.c_void_p(w.hwnd), 0x0010, 0, 0)
    time.sleep(0.8)
