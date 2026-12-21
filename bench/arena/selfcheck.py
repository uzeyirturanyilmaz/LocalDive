"""Check the race itself (no model): every start state opens, every check fails before and passes after the work is
done by hand. Also saves screens with real element positions for the click test (kept on this PC only)."""
import json
import re
import subprocess
import sys
import time
import urllib.request

from localdive.agent import screen, uia
from localdive.agent.world import list_windows

from . import hands, pages, tasks

OUT = tasks.ROOT / "regression" / "results" / "arena_screens"
SKIP = re.compile(r"küçült|büyüt|kapat|geri yükle|kaydır|satır|sayfa (yukarı|aşağı)|bellek kullanımı|@|sabitlenmiş|\(F5\)|oturum aç", re.I)


def post(event):
    urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8099/event", json.dumps(event).encode()), timeout=3)


def goto(url):
    from websockets.sync.client import connect
    with connect(tasks.tabs()[0]["webSocketDebuggerUrl"]) as ws:
        ws.send(json.dumps({"id": 1, "method": "Page.navigate", "params": {"url": url}}))
        ws.recv()
    time.sleep(4)


def start(target, process):
    subprocess.Popen(["explorer.exe", target])
    tasks._front(lambda w: w.process.lower() in process and w.hwnd not in tasks.BEFORE)
    time.sleep(1.5)


W = tasks.WORK
SOLVE = {
    "hesap": lambda: (start("calculator:", {"applicationframehost.exe", "calculatorapp.exe"}), hands._type("128*46=")),
    "klasor": lambda: (W / "Raporlar").mkdir(),
    "yeniden_adlandir": lambda: (W / "taslak.txt").rename(W / "final.txt"),
    "tasi": lambda: (W / "eski.txt").rename(W / "Arşiv" / "eski.txt"),
    "ayarlar": lambda: start("ms-settings:about", {"applicationframehost.exe", "systemsettings.exe"}),
    "form": lambda: post({"page": "form", "ad": "Ayşe Yılmaz", "sehir": "Bursa", "onay": True}),
    "magaza": lambda: post({"page": "shop", "item": "Kablosuz kulaklık Mini"}),
    "vikipedi": lambda: goto("https://tr.wikipedia.org/wiki/Ankara"),
    "youtube": lambda: goto("https://www.youtube.com/watch?v=jfKfPfyJRdk"),
    "aktar": lambda: (W / f"KARTAL-{pages.CODE}").mkdir(),
}


def collect(name, cases, per_screen=7):
    import uiautomation as auto
    time.sleep(1)
    front = next((w for w in list_windows() if w.focused), None)
    if front is None or front.process.lower() not in hands.ALLOWED:
        raise RuntimeError(f"araya giren pencere: {front and front.process}")
    img = screen.capture()
    seen = {c["ask"] for c in cases}
    with auto.UIAutomationInitializerInThread():
        found = uia.focused_elements(80, 2.5)
        names = [e.name for e in found]
        good = [e for e in found if names.count(e.name) == 1 and f"\"{e.name}\" öğesine tıkla." not in seen and 3 <= len(e.name) <= 45 and "\n" not in e.name
                and not e.ad and not SKIP.search(e.name) and e.rect[2] - e.rect[0] >= 14 and e.rect[3] - e.rect[1] >= 14
                and (e.rect[2] - e.rect[0]) * (e.rect[3] - e.rect[1]) < 120000]
        good = [e for e in good if (hit := uia.element_at(*e.center)) and (hit.name == e.name or not hit.name)]
    png = OUT / f"{name}.png"
    img.save(png)
    step = max(1, len(good) // per_screen)
    for e in good[::step][:per_screen]:
        cases.append({"png": png.relative_to(tasks.ROOT).as_posix(), "ask": f"\"{e.name}\" öğesine tıkla.", "rect": e.rect,
                      "type": e.control_type})


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    OUT.mkdir(parents=True, exist_ok=True)
    pages.serve()
    tasks.BEFORE.update(w.hwnd for w in list_windows())
    cases, bad = [], 0
    for ident, _, setup, check in tasks.TASKS:
        pages.EVENTS.clear()
        t = time.time()
        try:
            setup()
            before = bool(check())
            SOLVE[ident]()
            time.sleep(1.2)
            after = bool(check())
            if ident not in ("yeniden_adlandir", "tasi"):
                collect(ident, cases)
        except Exception as exc:
            before, after = None, repr(exc)[:160]
        ok = before is False and after is True
        bad += not ok
        print(f"{ident:<17} önce={before} sonra={after} {'TAMAM' if ok else 'BOZUK'} {time.time() - t:.0f} sn", flush=True)
        tasks.cleanup()
    (OUT / "cases.json").write_text(json.dumps(cases, ensure_ascii=False, indent=1), encoding="utf-8")
    print("tıklama örneği:", len(cases), "| bozuk görev:", bad)


if __name__ == "__main__":
    main()
