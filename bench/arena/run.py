"""Race models on the same Windows tasks with mouse and keyboard only.

  python -m bench.arena.run --models simdiki mage-4b [--tasks form klasor] [--repeat 1] [--grounding FILE]
Esc twice within a second stops the race. Results: regression/results/arena_*.json
"""
from __future__ import annotations

import argparse
import ctypes
import json
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

from localdive.agent import screen
from localdive.agent.world import list_windows

from . import hands, pages, tasks
from .models import MODELS, ask, jpeg

ROOT = Path(__file__).resolve().parents[2]
PORT = 8095
STOP = threading.Event()


def watch_escape():
    last, was = 0.0, False
    while True:
        down = bool(ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000)
        if down and not was and time.monotonic() > hands.ex.injecting_until:
            if time.monotonic() - last < 1:
                STOP.set()
            last = time.monotonic()
        was = down
        time.sleep(0.02)


def gpu():
    out = subprocess.check_output(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], text=True)
    return int(out.split()[0])


def server(name):
    gguf, mmproj, _ = MODELS[name]
    log = open(ROOT / "logs" / f"arena_{name}.log", "ab")
    proc = subprocess.Popen([str(ROOT / "tools/llama.cpp/llama-server.exe"), "-m", str(ROOT / "models" / gguf),
                             "--mmproj", str(ROOT / "models" / mmproj), "-ngl", "99", "-fa", "on", "-c", "16384" if name in ("simdiki", "mage-4b") else "32768",
                             "--parallel", "1", "--jinja", "--host", "127.0.0.1", "--port", str(PORT)],
                            stdout=log, stderr=subprocess.STDOUT, creationflags=0x08000000)
    for _ in range(240):
        if proc.poll() is not None:
            raise RuntimeError(f"{name}: llama-server kapandı, logs/arena_{name}.log")
        try:
            if urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=1).status == 200:
                return proc
        except OSError:
            time.sleep(0.5)
    proc.kill()
    raise RuntimeError(f"{name}: hazır olmadı")


def run_task(name, adapter, task, max_steps, budget):
    ident, text, setup, check = task
    pages.EVENTS.clear()
    tasks.desktop()
    if setup is not tasks.desktop:
        setup()
    history, steps, start, reason, bad = [], [], time.monotonic(), "adım sınırı", 0
    refused, intruded = "", 0
    while len(steps) < max_steps:
        if STOP.is_set() or time.monotonic() - start > budget:
            reason = "durduruldu" if STOP.is_set() else "süre doldu"
            break
        intruded += tasks.clear_view()
        shot = jpeg(screen.capture())
        messages = adapter.messages(text, history, shot)
        if refused:
            messages[-1]["content"].append({"type": "text", "text": f"\nThe last action was refused: {refused}. Do something else."})
        t = time.monotonic()
        try:
            raw, timing = ask(PORT, adapter, messages)
        except Exception as exc:
            reason = f"model hatası: {type(exc).__name__}"
            break
        think = time.monotonic() - t
        acts, summary = adapter.parse(raw)
        done, notes, refused = None, [], ""
        for a in acts[:8]:
            if STOP.is_set():
                break
            if a["kind"] in ("done", "fail"):
                done = a
                break
            try:
                notes.append(hands.act(a, text))
            except hands.Blocked as exc:
                refused = str(exc)
                notes.append(f"ENGEL {exc}")
                break
            time.sleep(0.25)
        steps.append({"raw": raw[-1500:], "actions": acts, "under": notes, "model_s": round(think, 2),
                      "tokens": timing.get("predicted_n"), "prompt_ms": timing.get("prompt_ms")})
        history.append({"shot": shot, "raw": raw, "summary": summary or "; ".join(a["kind"] for a in acts) or "no action"})
        bad = 0 if acts else bad + 1
        # The same move four times in a row will not start working on the fifth.
        moves = [json.dumps([{k: round(v, 2) if isinstance(v, float) else v for k, v in a.items()}
                             for a in s["actions"]]) for s in steps[-4:]]
        if not done and len(moves) == 4 and len(set(moves)) == 1:
            reason = "aynı harekette takıldı"
            break
        if done or bad >= 3:
            reason = ("bitti dedi" if done["kind"] == "done" else "yapamadı dedi") if done else "okunamayan yanıt"
            break
        time.sleep(0.6)
    seconds = time.monotonic() - start
    time.sleep(1)
    try:
        ok = bool(check())
    except Exception as exc:
        ok, reason = False, f"{reason}; denetim hatası {exc}"
    tasks.cleanup()
    return {"model": name, "task": ident, "ok": ok, "claimed": reason, "steps": len(steps), "s": round(seconds, 1),
            "model_s": round(sum(s["model_s"] for s in steps) / max(1, len(steps)), 2),
            "blocked": sum("ENGEL" in str(n) for s in steps for n in s["under"]), "intruded": intruded, "trace": steps}


def grounding(name, adapter, cases):
    from PIL import Image
    hits, times = 0, []
    for c in cases:
        img = Image.open(ROOT / c["png"])
        t = time.monotonic()
        raw, _ = ask(PORT, adapter, adapter.messages(c["ask"], [], jpeg(img)), max_tokens=2000)
        times.append(time.monotonic() - t)
        a = next((a for a in adapter.parse(raw)[0] if "x" in a), None)
        c.setdefault("answers", {})[name] = {"xy": a and [a["x"], a["y"]], "raw": raw[-600:]}
        l, top, r, b = c["rect"]
        c.setdefault("results", {})[name] = ok = bool(a and l <= a["x"] * img.size[0] <= r and top <= a["y"] * img.size[1] <= b)
        hits += ok
    return hits, sum(times) / max(1, len(times))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", default=list(MODELS), choices=list(MODELS))
    ap.add_argument("--tasks", nargs="+")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--steps", type=int, default=20)
    ap.add_argument("--budget", type=int, default=150)
    ap.add_argument("--grounding")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    out = ROOT / "regression" / "results" / f"arena_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    pages.serve()
    threading.Thread(target=watch_escape, daemon=True).start()
    tasks.BEFORE.update(w.hwnd for w in list_windows())
    cases = json.loads(Path(a.grounding).read_text(encoding="utf-8")) if a.grounding else []
    rows, ground = [], {}

    def save():
        out.write_text(json.dumps({"rows": rows, "grounding": ground, "cases": cases}, ensure_ascii=False, indent=1),
                       encoding="utf-8")

    from localdive.app import kill_on_close_job
    job = kill_on_close_job(allow_breakaway=True)  # noqa: F841 - llama-server dies with the race
    for name in a.models:
        proc, adapter = server(name), MODELS[name][2]()
        try:
            if cases:
                hits, avg = grounding(name, adapter, cases)
                ground[name] = {"hits": hits, "n": len(cases), "avg_s": round(avg, 2), "gpu_mb": gpu()}
                print(f"{name}: tıklama {hits}/{len(cases)}, ort {avg:.2f} sn, GPU {gpu()} MB", flush=True)
            else:
                for _ in range(a.repeat):
                    for task in tasks.TASKS:
                        if STOP.is_set() or (a.tasks and task[0] not in a.tasks):
                            continue
                        row = run_task(name, adapter, task, a.steps, a.budget)
                        rows.append(row)
                        save()
                        print(f"{name:<11} {task[0]:<17} {'GEÇTİ' if row['ok'] else 'kaldı':<6} {row['steps']:>2} adım "
                              f"{row['s']:>6} sn  adım/{row['model_s']} sn  engel {row['blocked']}  {row['claimed']}", flush=True)
        finally:
            proc.kill()
            proc.wait()
            save()
        if STOP.is_set():
            break
    if not cases:
        tasks.restore()
    print(out)


if __name__ == "__main__":
    main()
