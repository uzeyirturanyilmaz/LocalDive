"""Watch a running LocalDive while the user uses it: one compact line per event on stdout.

- Service events over the WebSocket (final transcripts, intent, plan, steps, confirms, replies, done, errors).
- Interesting service.log lines (commands, ignored speech, interrupts, errors).
- A screenshot of the real screen at each step and at the end of a run, in logs/observe/.
Usage: python -m bench.observe
"""
import asyncio
import json
import threading
import time
from pathlib import Path

import mss
import websockets
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "logs" / "observe"
OUT.mkdir(parents=True, exist_ok=True)
LOG = ROOT / "logs" / "service.log"
KEYS = ("command:", "ignored", "interrupt", "CRITICAL", "ERROR", "Traceback", "exception", "stop requested")


def out(line: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {line}", flush=True)


def shot(tag: str) -> str:
    with mss.mss() as s:
        g = s.grab(s.monitors[1])
    name = f"{time.strftime('%H%M%S')}_{tag}.jpg"
    Image.frombytes("RGB", g.size, g.rgb).resize((1280, 720)).save(OUT / name, quality=75)
    return name


def tail_log() -> None:
    with LOG.open(encoding="utf-8", errors="replace") as f:
        f.seek(0, 2)
        while True:
            line = f.readline()
            if not line:
                time.sleep(0.3)
                continue
            if "faster_whisper" not in line and any(k in line for k in KEYS):
                out("LOG " + line.split(" ", 2)[-1].strip()[:200])


def describe(m: dict) -> str | None:
    t = m.get("type")
    if t in ("status", "level") or (t == "transcript" and not m.get("final")):
        return None
    if t == "step":
        return f"STEP {m.get('index')}: {m.get('label')}"
    if t == "plan":
        return f"PLAN {m.get('steps')} current={m.get('current')}"
    if t == "state":
        return f"STATE {m.get('state')}"
    if t == "done":
        return f"DONE ok={m.get('ok')} {str(m.get('reason'))[:160]}"
    return json.dumps(m, ensure_ascii=False)[:220]


async def watch() -> None:
    while True:
        try:
            async with websockets.connect("ws://127.0.0.1:8765", max_size=None) as ws:
                out("connected to service")
                async for raw in ws:
                    m = json.loads(raw)
                    line = describe(m)
                    if line is None:
                        continue
                    if m.get("type") in ("step", "done", "confirm"):
                        line += f"  [shot {shot(m['type'] + str(m.get('index', '')))}]"
                    out(line)
        except (OSError, websockets.ConnectionClosed):
            await asyncio.sleep(2)


if __name__ == "__main__":
    threading.Thread(target=tail_log, daemon=True).start()
    asyncio.run(watch())
