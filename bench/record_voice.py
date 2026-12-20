"""Read sentences aloud to build a labelled speech set (data/voice_set/), for measuring and tuning ASR.

Run: .venv\\Scripts\\python.exe -m bench.record_voice [--start N] [--only-missing]
Each sentence: Enter = start recording, Enter = stop. Then Enter = keep, r = record again, s = skip, q = quit.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import wave
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SENTENCES = Path(__file__).with_name("voice_sentences.json")
OUT = ROOT / "data" / "voice_set"
SR = 16000


def load_labels(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    rows = (json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
    return {row["id"]: row for row in rows}


def save_labels(path: Path, labels: dict[str, dict]) -> None:
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in labels.values()), encoding="utf-8")


def write_wav(path: Path, audio: np.ndarray) -> None:
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def level_bar(peak: float, width: int = 30) -> str:
    n = int(min(1.0, peak * 3) * width)  # speech peaks are usually 0.1-0.3
    return "[" + "#" * n + " " * (width - n) + "]"


def record() -> np.ndarray:
    import sounddevice as sd

    chunks: list[np.ndarray] = []
    stop = threading.Event()

    def callback(indata, frames, t, status):
        chunks.append(indata[:, 0].copy())
        if not stop.is_set():
            print("\r  Kaydediliyor " + level_bar(float(np.abs(indata).max())) + "  (bitirmek için Enter)",
                  end="", flush=True)

    with sd.InputStream(samplerate=SR, channels=1, dtype="float32", callback=callback):
        input()
        stop.set()
    print()
    return np.concatenate(chunks) if chunks else np.zeros(0, np.float32)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="LocalDive ses seti kaydedici")
    ap.add_argument("--start", type=int, default=1, help="kaçıncı cümleden başlansın (1'den)")
    ap.add_argument("--only-missing", action="store_true", help="yalnızca kaydı olmayan cümleler")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    rows = json.loads(SENTENCES.read_text(encoding="utf-8"))
    OUT.mkdir(parents=True, exist_ok=True)
    labels_path = OUT / "labels.jsonl"
    labels = load_labels(labels_path)
    print(f"{len(labels)}/{len(rows)} cümle kayıtlı. Doğal konuş; normal hızında, odadaki sesler olduğu gibi kalsın.")
    i = max(0, args.start - 1)
    while i < len(rows):
        item = rows[i]
        if args.only_missing and item["id"] in labels:
            i += 1
            continue
        print(f"\n─── {i + 1}/{len(rows)}  ({item['lang']}) ───\n\n    {item['text']}\n")
        choice = input("Enter: kayda başla | s: atla | q: çık > ").strip().lower()
        if choice == "q":
            break
        if choice == "s":
            i += 1
            continue
        while True:
            audio = record()
            peak = float(np.abs(audio).max()) if audio.size else 0.0
            secs = audio.size / SR
            note = " — ses çok düşük, mikrofona yakın konuş" if peak < 0.02 else (
                " — ses patlıyor, biraz uzak dur" if peak > 0.98 else "")
            print(f"  {secs:.1f} sn, tepe {peak:.2f}{note}")
            again = input("Enter: kaydet | r: tekrar kaydet | s: atla > ").strip().lower()
            if again == "r":
                continue
            if again != "s" and secs >= 0.5:
                dest = OUT / f"{item['id']}.wav"
                write_wav(dest, audio)
                labels[item["id"]] = {"id": item["id"], "lang": item["lang"], "text": item["text"],
                                      "file": dest.relative_to(ROOT).as_posix(), "seconds": round(secs, 2),
                                      "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
                save_labels(labels_path, labels)
            break
        i += 1
    print(f"\nBitti: {len(labels)}/{len(rows)} cümle kayıtlı ({labels_path.relative_to(ROOT)}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
