"""Whisper (faster-whisper large-v3-turbo) test: Turkish/English commands, speed and GPU memory.
Usage: python bench/asr_test.py [--device cuda|cpu]
"""
import argparse, os, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Make the NVIDIA cuBLAS/cuDNN DLLs from the venv visible to CTranslate2 on Windows.
for p in (ROOT / ".venv" / "Lib" / "site-packages" / "nvidia").glob("*/bin"):
    os.add_dll_directory(str(p)); os.environ["PATH"] = str(p) + os.pathsep + os.environ["PATH"]
from faster_whisper import WhisperModel


def vram():
    out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True).stdout
    return int(out.strip().splitlines()[0])


ap = argparse.ArgumentParser(); ap.add_argument("--device", default="cuda"); a = ap.parse_args()
before = vram()
t = time.perf_counter()
model = WhisperModel(str(ROOT / "models" / "whisper-large-v3-turbo"), device=a.device,
                     compute_type="float16" if a.device == "cuda" else "int8")
print(f"load {time.perf_counter()-t:.1f}s, VRAM +{vram()-before} MB")
for wav in sorted((ROOT / "bench" / "audio").glob("*.wav")):
    for lang in (None, "tr"):
        t = time.perf_counter()
        segs, info = model.transcribe(str(wav), language=lang, beam_size=1, vad_filter=True,
                                      initial_prompt="LocalDive, YouTube, Gmail, Chrome")
        text = " ".join(s.text.strip() for s in segs)
        print(f"{wav.name:14} lang={lang or 'auto'}({info.language}) {(time.perf_counter()-t)*1000:5.0f} ms | {text}")
print(f"VRAM peak (now) +{vram()-before} MB")
