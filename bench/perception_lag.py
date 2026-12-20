"""Measures how old the agent's view of the screen is.

A: a small test window cycles colours every 150 ms; we compare World.snapshot().frame (what the model
   gets) and a direct mss capture against the colour log -> age in ms.
B: the executor clicks the test window, which turns white on click; time until World shows it.
Results -> bench/results/perception_<ts>.json and printed. Touches only its own window.
"""
import ctypes, json, statistics, sys, threading, time, tkinter as tk
from datetime import datetime
from pathlib import Path

ctypes.windll.shcore.SetProcessDpiAwareness(2)
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from localdive.agent import screen  # noqa: E402
from localdive.agent.world import World  # noqa: E402
from localdive.agent.types import Action  # noqa: E402
from localdive.agent import executor  # noqa: E402

COLORS = ["#ff0000", "#00ff00", "#0000ff", "#ffff00", "#ff00ff", "#00ffff", "#ff8000", "#8000ff"]
X, Y, S = 1500, 300, 260
log = []           # (t, colour index)
clicked_at = [None]
state = {"cycle": True, "i": 0}

root = tk.Tk(); root.overrideredirect(True); root.attributes("-topmost", True)
root.geometry(f"{S}x{S}+{X}+{Y}")
cv = tk.Canvas(root, width=S, height=S, highlightthickness=0); cv.pack()


def tick():
    if state["cycle"]:
        state["i"] = (state["i"] + 1) % len(COLORS)
        cv.configure(bg=COLORS[state["i"]]); root.update_idletasks()
        log.append((time.time(), state["i"]))
    root.after(150, tick)


def on_click(_):
    state["cycle"] = False
    cv.configure(bg="#ffffff"); root.update_idletasks(); clicked_at[0] = time.time()


cv.bind("<Button-1>", on_click)


def colour_index(img):
    px = img.getpixel((X + S // 2, Y + S // 2))[:3]
    best = min(range(len(COLORS)), key=lambda k: sum((px[c] - int(COLORS[k][1 + 2 * c:3 + 2 * c], 16)) ** 2 for c in range(3)))
    err = sum((px[c] - int(COLORS[best][1 + 2 * c:3 + 2 * c], 16)) ** 2 for c in range(3))
    return best if err < 3000 else None, px


def age_of(idx, t_sample):
    # newest log entry with this colour at or before t_sample
    for t, i in reversed(log):
        if t <= t_sample and i == idx:
            return (t_sample - t) * 1000
    return None


def worker():
    time.sleep(2.0)
    world = World().start(); time.sleep(1.5)
    out = {"backend": getattr(world, "capture_backend", "?"), "world": [], "mss": []}
    for _ in range(40):
        time.sleep(0.137)
        snap = world.snapshot(); t = time.time()
        idx, px = colour_index(snap.frame)
        a = age_of(idx, t) if idx is not None else None
        out["world"].append(a if a is not None else -1)
        img = screen.capture(); t2 = time.time()
        idx2, _ = colour_index(img)
        a2 = age_of(idx2, t2) if idx2 is not None else None
        out["mss"].append(a2 if a2 is not None else -1)
    # B: click -> perceived
    executor.do(Action(kind="click", x=None, y=None, target="test window"), (X + S // 2, Y + S // 2))
    t_click = time.time(); seen = None
    while time.time() - t_click < 5:
        px = world.snapshot().frame.getpixel((X + S // 2, Y + S // 2))[:3]
        if min(px) > 235:
            seen = (time.time() - t_click) * 1000; break
        time.sleep(0.01)
    out["click_to_world_ms"] = seen
    out["click_to_window_ms"] = (clicked_at[0] - t_click) * 1000 if clicked_at[0] else None
    world.stop()
    ok = [v for v in out["world"] if v >= 0]; okm = [v for v in out["mss"] if v >= 0]
    out["summary"] = {
        "world_age_median_ms": statistics.median(ok) if ok else None, "world_age_max_ms": max(ok) if ok else None,
        "world_unmatched": out["world"].count(-1),
        "mss_age_median_ms": statistics.median(okm) if okm else None, "mss_unmatched": out["mss"].count(-1)}
    p = ROOT / "bench" / "results"; p.mkdir(parents=True, exist_ok=True)
    (p / f"perception_{datetime.now():%H%M%S}.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("backend", "summary", "click_to_world_ms", "click_to_window_ms")}, indent=1))
    root.after(0, root.destroy)


tick(); threading.Thread(target=worker, daemon=True).start(); root.mainloop()
