"""Runs the 6 regression tasks through the RUNNING LocalDive service (overlay visible, Esc-Esc works).
Every confirmation request is answered with "no" (nothing is ever sent). Usage:
    .venv\\Scripts\\python.exe bench\\run_regression_live.py [--only ID]
"""
import argparse, asyncio, json, time
from datetime import datetime
from pathlib import Path

import websockets

from localdive.regression import TASKS, check, _observe

ROOT = Path(__file__).resolve().parents[1]


async def run_task(ws, task, timeout=300):
    await ws.send(json.dumps({"type": "command", "text": task["command"]}))
    t0, started, steps, last = time.time(), False, 0, {}
    while time.time() - t0 < timeout:
        try:
            msg = json.loads(await asyncio.wait_for(ws.recv(), 5))
        except asyncio.TimeoutError:
            continue
        typ = msg.get("type")
        if typ == "confirm":
            print(f"   onay istendi -> HAYIR: {msg.get('label')}")
            await ws.send(json.dumps({"type": "confirm_answer", "id": msg["id"], "ok": False}))
        elif typ == "step":
            steps += 1; print(f"   adım {msg.get('index')}: {msg.get('label')}")
        elif typ == "plan" and not started:
            print("   plan: " + " | ".join(msg.get("steps", [])))
        elif typ == "error":
            print(f"   hata: {msg.get('message')}"); last = msg
        elif typ == "state":
            if msg["state"] in ("uyguluyor", "dusunuyor"):
                started = True
            elif started and msg["state"] in ("bosta", "gizli"):
                break
    return steps, time.time() - t0, last


async def main(only):
    rows = []
    async with websockets.connect("ws://127.0.0.1:8765", max_size=None) as ws:
        for task in TASKS:
            if only and task["id"] != only:
                continue
            print(f"\n=== {task['id']}: {task['command']}")
            steps, secs, err = await run_task(ws, task)
            await asyncio.sleep(1.5)
            try:
                ok = check(task, _observe())
            except Exception as e:
                ok = False; err = {"message": f"kontrol hatası: {e}"}
            rows.append({"id": task["id"], "ok": ok, "steps": steps, "s": round(secs, 1), "note": err.get("message", "")})
            print(f"   SONUÇ: {'GEÇTİ' if ok else 'BAŞARISIZ'} ({steps} adım, {secs:.0f} sn)")
            await asyncio.sleep(3)
    print("\nGörev               Sonuç      Adım   Süre")
    for r in rows:
        print(f"{r['id']:<19} {'Geçti' if r['ok'] else 'Başarısız':<10} {r['steps']:>4} {r['s']:>6}  {r['note']}")
    out = ROOT / "regression" / "results"; out.mkdir(parents=True, exist_ok=True)
    (out / f"live_{datetime.now():%Y%m%d_%H%M%S}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--only"); a = ap.parse_args()
    asyncio.run(main(a.only))
