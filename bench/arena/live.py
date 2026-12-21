"""The same ten tasks through the running LocalDive app (service, router, pilot, brake), not a bare model.

  python -m bench.arena.live [--tasks ...]
Every confirmation is answered with "no". Keep notepad.exe and claude.exe in settings.blocked_apps while testing.
"""
import argparse
import json
import sys
import time

from websockets.sync.client import connect

from localdive.agent.world import list_windows

from . import pages, tasks


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", nargs="+")
    ap.add_argument("--budget", type=int, default=150)
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    pages.serve()
    tasks.BEFORE.update(w.hwnd for w in list_windows())
    passed = total = 0
    try:
        with connect("ws://127.0.0.1:8765", max_size=None) as ws:
            ws.send(json.dumps({"type": "stop"}))  # an earlier, interrupted race may still have work queued
            time.sleep(4)
            for ident, text, setup, check in tasks.TASKS:
                if a.tasks and ident not in a.tasks:
                    continue
                pages.EVENTS.clear()
                tasks.desktop()
                if setup is not tasks.desktop:
                    setup()
                while True:  # drop messages of an earlier run
                    try:
                        ws.recv(timeout=0.3)
                    except TimeoutError:
                        break
                start, steps, asked, end = time.monotonic(), 0, [], "süre doldu"
                ws.send(json.dumps({"type": "command", "text": text}))
                while time.monotonic() - start < a.budget:
                    try:
                        m = json.loads(ws.recv(timeout=1))
                    except TimeoutError:
                        continue
                    if m["type"] == "step":
                        steps += 1
                    elif m["type"] == "confirm":
                        asked.append(m.get("label") or m.get("text"))
                        ws.send(json.dumps({"type": "confirm_answer", "id": m["id"], "ok": False}))
                    elif m["type"] in ("done", "reply", "error"):
                        end = str(m.get("reason") or m.get("text") or m.get("message"))
                        break
                else:
                    ws.send(json.dumps({"type": "stop"}))
                    time.sleep(3)
                seconds = time.monotonic() - start
                time.sleep(1)
                ok = bool(check())
                passed, total = passed + ok, total + 1
                print(f"{ident:<17} {'GEÇTİ' if ok else 'kaldı':<6} {steps:>2} hareket {seconds:>6.1f} sn  {end[:90]!r}"
                      + (f"  onay istedi: {asked}" if asked else ""), flush=True)
                tasks.cleanup()
    finally:
        tasks.restore()
    print(f"{passed}/{total}")


if __name__ == "__main__":
    main()
