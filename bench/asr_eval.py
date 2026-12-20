"""Measure LocalDive's speech recognition on the recorded set (data/voice_set/labels.jsonl).

Run: .venv\\Scripts\\python.exe -m bench.asr_eval [--languages tr,en] [--limit N]
Uses the same Speech.transcribe the app uses (no LLM). Prints the errors and WER/CER per language group,
and writes bench/results/asr_eval_<time>.json.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]


def words(text: str) -> list[str]:
    from localdive.speech import _norm
    return _norm(text).split()


def distance(a: list, b: list) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(cur[-1] + 1, prev[j] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def wer_cer(ref: str, hyp: str) -> tuple[float, float]:
    r, h = words(ref), words(hyp)
    rc, hc = " ".join(r), " ".join(h)
    return distance(r, h) / max(1, len(r)), distance(list(rc), list(hc)) / max(1, len(rc))


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2, path
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="LocalDive konuşma tanıma ölçümü")
    ap.add_argument("--languages", help="ör. tr,en ya da en (varsayılan: ayarlardaki)")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    from localdive.config import load_settings
    from localdive.speech import Speech

    settings = load_settings()
    if args.languages:
        settings.languages = tuple(x.strip() for x in args.languages.split(",") if x.strip())
    labels = ROOT / "data" / "voice_set" / "labels.jsonl"
    rows = [json.loads(line) for line in labels.read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.limit:
        rows = rows[:args.limit]
    speech = Speech(settings, lambda *_: None, lambda *_: None, lambda *_: None)
    speech.load()
    results = []
    for row in rows:
        audio = read_wav(ROOT / row["file"])
        t = time.perf_counter()
        hyp, lang = speech.transcribe(audio)
        latency = time.perf_counter() - t
        w, c = wer_cer(row["text"], hyp)
        if w:
            print(f"{row['id']} [{lang}] WER {w:.2f}\n   söylenen: {row['text']}\n   duyulan : {hyp}")
        results.append({"id": row["id"], "group": row["lang"], "reference": row["text"], "hypothesis": hyp,
                        "language": lang, "wer": w, "cer": c, "latency_s": round(latency, 3)})
    summary = {}
    for group in ("tr", "mix", "en", "all"):
        part = [r for r in results if group == "all" or r["group"] == group]
        if part:
            summary[group] = {"n": len(part), "wer": round(sum(r["wer"] for r in part) / len(part), 4),
                              "cer": round(sum(r["cer"] for r in part) / len(part), 4),
                              "exact": sum(r["wer"] == 0 for r in part)}
    langs: dict[str, int] = {}
    for r in results:
        langs[r["language"]] = langs.get(r["language"], 0) + 1
    mean_latency = sum(r["latency_s"] for r in results) / max(1, len(results))
    print("\nÖzet:", json.dumps(summary, ensure_ascii=False))
    print("Algılanan diller:", langs, f"| ortalama süre {mean_latency:.2f} sn")
    out = ROOT / "bench" / "results"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"asr_eval_{datetime.now():%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps({"languages_setting": list(settings.languages), "summary": summary,
                                "detected": langs, "mean_latency_s": mean_latency, "results": results},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    print("Kaydedildi:", path.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
