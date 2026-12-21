"""Run live regressions with confirmation requests declined.
The Notepad task uses the shared document-scoped runner. Other tasks use the running service.
Usage:
    .venv\\Scripts\\python.exe bench\\run_regression_live.py [--only ID]
"""
import argparse, asyncio, json, time
import sys
from datetime import datetime
from pathlib import Path

import websockets

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from localdive.regression import TASKS, check, _observe, run_notepad_task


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
            if task["id"] == "notepad_text":
                result = await asyncio.to_thread(run_notepad_task, task)
                rows.append({"id": task["id"], "ok": result["ok"], "skipped": result["skipped"],
                             "steps": result["steps"], "s": round(result["total_s"], 1), "note": result["reason"]})
                continue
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
        status = "Atlandı" if r.get("skipped") else "Geçti" if r["ok"] else "Başarısız"
        print(f"{r['id']:<19} {status:<10} {r['steps']:>4} {r['s']:>6}  {r['note']}")
    out = ROOT / "regression" / "results"; out.mkdir(parents=True, exist_ok=True)
    (out / f"live_{datetime.now():%Y%m%d_%H%M%S}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--only"); a = ap.parse_args()
    asyncio.run(main(a.only))
