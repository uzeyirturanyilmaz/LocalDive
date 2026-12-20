"""One-off LocalDive voice test session.

Listens to the default microphone, cuts out each utterance with a simple energy VAD, transcribes it
with Whisper large-v3-turbo on the GPU (Turkish + English), checks for the wake word "LocalDive",
and - only after you confirm with 'e' - runs the guarded desktop agent with what you said.

Usage: .venv\\Scripts\\python.exe agent\\voice_session.py [--model gui-owl-1.5-4b]
"""
import argparse, difflib, os, queue, re, subprocess, sys, time, wave
from pathlib import Path

import numpy as np
import sounddevice as sd

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / ".venv" / "Lib" / "site-packages" / "nvidia").glob("*/bin"):
    os.add_dll_directory(str(p)); os.environ["PATH"] = str(p) + os.pathsep + os.environ["PATH"]
from faster_whisper import WhisperModel

SR = 16000
WAKE = ["localdive", "lokaldayv", "lokaldiv", "lokaldaiv", "localdiv"]


def wake_split(text):
    """Return (wake_found, command) - fuzzy match of 'hey LocalDive' in the first words."""
    words = text.split()
    for start in range(0, min(3, len(words))):
        for n in range(min(4, len(words) - start), 0, -1):
            chunk = re.sub(r"[^a-zçğıöşü]", "", "".join(words[start:start + n]).casefold())
            chunk = chunk.removeprefix("hey").removeprefix("hay")
            if chunk and max(difflib.SequenceMatcher(None, chunk, w).ratio() for w in WAKE) >= 0.72:
                rest = " ".join(words[start + n:]).lstrip(" ,.!")
                return True, rest
    return False, text


def record_utterance(stream_q, noise):
    """Block until speech starts, return audio until ~0.8 s of silence (max 15 s)."""
    thr = max(noise * 3.0, 0.012)
    buf, started, silent, t0 = [], False, 0.0, None
    while True:
        block = stream_q.get()
        rms = float(np.sqrt(np.mean(block ** 2)))
        if not started:
            buf = (buf + [block])[-6:]  # keep ~0.2 s of pre-roll
            if rms > thr:
                started, t0 = True, time.time(); print("  ● konuşma algılandı...", flush=True)
            continue
        buf.append(block)
        silent = silent + len(block) / SR if rms < thr else 0.0
        if silent > 0.8 or time.time() - t0 > 15:
            return np.concatenate(buf).flatten()


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--model", default="qwen3-vl-8b"); a = ap.parse_args()
    print("Whisper yükleniyor (GPU)...", flush=True)
    whisper = WhisperModel(str(ROOT / "models" / "whisper-large-v3-turbo"), device="cuda", compute_type="float16")
    whisper.transcribe(np.zeros(SR, dtype=np.float32), language="tr")  # warm-up
    dev = sd.query_devices(kind="input")
    print(f"Mikrofon: {dev['name']}")
    q = queue.Queue()
    stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=512,
                            callback=lambda d, f, t, s: q.put(d.copy()))
    stream.start()
    print("Ortam gürültüsü ölçülüyor, 1 saniye sessiz kal...", flush=True)
    noise_blocks = [q.get() for _ in range(int(SR / 512))]
    noise = float(np.sqrt(np.mean(np.concatenate(noise_blocks) ** 2)))
    out_dir = ROOT / "agent" / "voice"; out_dir.mkdir(exist_ok=True)
    print(f"Hazır. (gürültü seviyesi {noise:.4f})\n"
          "Konuş: örn. \"Hey LocalDive, YouTube'u aç ve the last of us gameplay arat, en üstteki videoya tıkla\".\n"
          "Çıkmak için Ctrl+C.\n", flush=True)
    n = 0
    try:
        while True:
            audio = record_utterance(q, noise)
            stream.stop()
            n += 1
            path = out_dir / f"utt_{time.strftime('%H%M%S')}_{n}.wav"
            with wave.open(str(path), "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
                w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
            t = time.perf_counter()
            segs, info = whisper.transcribe(audio, language=None, beam_size=5, vad_filter=True,
                                            initial_prompt="Hey LocalDive. YouTube, Gmail, Chrome, Google.")
            text = " ".join(s.text.strip() for s in segs).strip()
            ms = (time.perf_counter() - t) * 1000
            woke, cmd = wake_split(text)
            print(f"  ✎ \"{text}\"  ({info.language}, {len(audio)/SR:.1f} sn ses, {ms:.0f} ms)")
            print(f"  {'✓ uyandırma kelimesi algılandı' if woke else '✗ uyandırma kelimesi yok'} → komut: \"{cmd}\"")
            if cmd.strip():
                ans = input("  Bu komutu bilgisayarda çalıştırayım mı? [e = evet / h = hayır] ").strip().casefold()
                if ans.startswith("e"):
                    print("  Ajan şu anki ekrandan başlayacak (5 sn geri sayım). Esc Esc ile durdurabilirsin.\n", flush=True)

                    subprocess.run([sys.executable, str(ROOT / "agent" / "mini_agent.py"), "--model-name", a.model,
                                    "--task", "custom", "--task-text", cmd, "--max-steps", "25"])
            print("\nTekrar konuşabilirsin (Ctrl+C ile çık).", flush=True)
            while not q.empty(): q.get_nowait()
            stream.start()
    except KeyboardInterrupt:
        print("\nOturum kapandı. Kayıtlar: agent\\voice\\")
    finally:
        stream.close()


if __name__ == "__main__":
    main()
