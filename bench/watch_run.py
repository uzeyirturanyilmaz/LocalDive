"""Sends one command to the running service and records events + the real screen every 0.5 s.
Usage: python -m bench.watch_run "Not Defteri'ni aç ve merhaba yaz"
"""
import asyncio, json, sys, threading, time
from pathlib import Path

import mss, websockets
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "logs" / "myview"; OUT.mkdir(parents=True, exist_ok=True)
stop = threading.Event()


def shooter():
    with mss.mss() as s:
        while not stop.is_set():
            g = s.grab(s.monitors[1]); t = time.strftime("%H%M%S") + f"{int(time.time()*10)%10}"
            Image.frombytes("RGB", g.size, g.rgb).resize((960, 540)).save(OUT / f"{t}.jpg", quality=70)
            time.sleep(0.5)


async def main(cmd):
    threading.Thread(target=shooter, daemon=True).start()
    async with websockets.connect("ws://127.0.0.1:8765", max_size=None) as ws:
        await ws.send(json.dumps({"type": "command", "text": cmd}))
        t0, started = time.time(), False
        while time.time() - t0 < 180:
            try:
                m = json.loads(await asyncio.wait_for(ws.recv(), 5))
            except asyncio.TimeoutError:
                continue
            if m["type"] == "status":
                continue
            print(f"{time.strftime('%H:%M:%S')} {json.dumps(m, ensure_ascii=False)[:160]}", flush=True)
            if m["type"] == "confirm":
                await ws.send(json.dumps({"type": "confirm_answer", "id": m["id"], "ok": False}))
            if m["type"] == "state":
                if m["state"] in ("uyguluyor", "dusunuyor"):
                    started = True
                elif started and m["state"] in ("bosta", "gizli"):
                    break
    time.sleep(1); stop.set()


asyncio.run(main(sys.argv[1]))
