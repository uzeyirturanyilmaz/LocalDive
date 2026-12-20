"""Speech: energy VAD + faster-whisper (GPU, fp16, tr/en) + wake-phrase splitting."""
from __future__ import annotations

import difflib
import os
import queue
import re
import threading
import time
from typing import Callable

import numpy as np

from .config import ROOT, Settings

SR = 16000
BLOCK = 512
WAKE = ["localdive", "lokaldayv", "lokaldiv", "lokaldaiv", "localdiv"]
PROMPT = "Hey LocalDive. YouTube, Gmail, Chrome, Google."
MIN_VOICED_S = 0.6      # less voiced audio than this is a noise blip, not an utterance
END_SILENCE_S = 0.8
MAX_UTT_S = 15.0
PREROLL_BLOCKS = 6
PARTIAL_EVERY_S = 0.7
LEVEL_FACTOR = 4.0      # mean voiced RMS must exceed noise floor * this


def wake_split(text: str) -> tuple[bool, str]:
    """Return (wake_found, command) - fuzzy match of 'hey LocalDive' in the first words."""
    words = text.split()
    best = None  # (ratio, -n, start, n): best similarity wins; on a tie the shorter chunk, so commands aren't swallowed
    for start in range(0, min(3, len(words))):
        for n in range(1, min(4, len(words) - start) + 1):
            chunk = re.sub(r"[^a-zçğıöşü]", "", "".join(words[start:start + n]).casefold())
            chunk = chunk.removeprefix("hey").removeprefix("hay")
            if not chunk:
                continue
            r = max(difflib.SequenceMatcher(None, chunk, w).ratio() for w in WAKE)
            if r >= 0.72 and (best is None or (round(r, 2), -n) > (round(best[0], 2), -best[3])):
                best = (r, -n, start, n)
    if best:
        _, _, start, n = best
        return True, " ".join(words[start + n:]).lstrip(" ,.!")
    return False, text


class UtteranceDetector:
    """Feed fixed-size float32 blocks; returns a finished utterance (np.ndarray) or None."""

    def __init__(self, noise: float, sr: int = SR):
        self.sr = sr
        self.noise = noise
        self.thr = max(noise * 3.0, 0.012)
        self.reset()

    def reset(self) -> None:
        self.buf: list[np.ndarray] = []
        self.pre: list[np.ndarray] = []
        self.started = False
        self.silent = 0.0
        self.voiced = 0.0
        self.voiced_rms_sum = 0.0
        self.voiced_blocks = 0
        self.length = 0.0

    @property
    def speaking(self) -> bool:
        return self.started

    def audio_so_far(self) -> np.ndarray:
        return np.concatenate(self.buf) if self.buf else np.zeros(0, np.float32)

    def feed(self, block: np.ndarray) -> np.ndarray | None:
        rms = float(np.sqrt(np.mean(block ** 2)))
        dur = len(block) / self.sr
        loud = rms > self.thr
        if not self.started:
            self.pre = (self.pre + [block])[-PREROLL_BLOCKS:]
            if loud:
                self.started = True
                self.buf = list(self.pre)
                self.length = sum(len(b) for b in self.buf) / self.sr
                self.voiced, self.voiced_rms_sum, self.voiced_blocks, self.silent = dur, rms, 1, 0.0
            return None
        self.buf.append(block)
        self.length += dur
        if loud:
            self.silent = 0.0
            self.voiced += dur
            self.voiced_rms_sum += rms
            self.voiced_blocks += 1
        else:
            self.silent += dur
        if self.silent > END_SILENCE_S or self.length > MAX_UTT_S:
            trim = int(max(self.silent - 0.2, 0) * self.sr)  # keep only ~0.2 s of trailing silence
            audio = np.concatenate(self.buf)
            audio = audio[:len(audio) - trim] if trim else audio
            mean_rms = self.voiced_rms_sum / max(self.voiced_blocks, 1)
            ok = self.voiced >= MIN_VOICED_S and mean_rms >= self.noise * LEVEL_FACTOR
            self.reset()
            return audio if ok else None
        return None


def _add_cuda_dlls() -> None:
    for p in (ROOT / ".venv" / "Lib" / "site-packages" / "nvidia").glob("*/bin"):
        try:
            os.add_dll_directory(str(p))
        except (OSError, AttributeError):
            pass
        os.environ["PATH"] = str(p) + os.pathsep + os.environ["PATH"]


class Speech:
    def __init__(self, settings: Settings, on_partial: Callable[[str], None],
                 on_final: Callable[[str, float], None], on_level: Callable[[float], None]):
        self.settings = settings
        self.on_partial, self.on_final, self.on_level = on_partial, on_final, on_level
        self._model = None
        self._model_lock = threading.Lock()
        self._muted = False
        self._running = False
        self._q: queue.Queue = queue.Queue()
        self._stream = None
        self._thread: threading.Thread | None = None

    # ---- model
    def load(self) -> None:
        if self._model is not None:
            return
        _add_cuda_dlls()
        from faster_whisper import WhisperModel
        m = WhisperModel(str(ROOT / "models" / "whisper-large-v3-turbo"), device="cuda", compute_type="float16")
        m.transcribe(np.zeros(SR, dtype=np.float32), language="tr")  # warm-up
        self._model = m

    def _run(self, audio: np.ndarray, language: str | None, beam: int, vad: bool):
        segs, info = self._model.transcribe(audio, language=language, beam_size=beam, vad_filter=vad,
                                            initial_prompt=PROMPT)
        return " ".join(s.text.strip() for s in segs).strip(), info.language

    def transcribe(self, audio: np.ndarray) -> tuple[str, str]:
        self.load()
        audio = np.asarray(audio, dtype=np.float32).flatten()
        allowed = tuple(self.settings.languages)
        with self._model_lock:
            text, lang = self._run(audio, None, 5, True)
            if lang not in allowed:
                text, lang = self._run(audio, allowed[0], 5, True)
        return text, lang

    def _quick(self, audio: np.ndarray) -> str:
        with self._model_lock:
            return self._run(audio, self.settings.languages[0] if len(self.settings.languages) == 1 else None,
                             1, False)[0]

    # ---- mic loop
    def mute(self, flag: bool) -> None:
        self._muted = flag

    def start(self) -> None:
        if self._running:
            return
        import sounddevice as sd
        self.load()
        self._running = True
        self._stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=BLOCK,
                                      callback=lambda d, f, t, s: self._q.put(d[:, 0].copy()))
        self._stream.start()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="speech")
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._stream is not None:
            try:
                self._stream.stop(); self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _get(self):
        while self._running:
            try:
                return self._q.get(timeout=0.2)
            except queue.Empty:
                continue
        return None

    def _loop(self) -> None:
        blocks = []
        while self._running and len(blocks) < SR // BLOCK:  # ~1 s noise measurement
            b = self._get()
            if b is None:
                return
            blocks.append(b)
        noise = float(np.sqrt(np.mean(np.concatenate(blocks) ** 2)))
        det = UtteranceDetector(noise)
        last_partial, last_text = 0.0, ""
        while self._running:
            b = self._get()
            if b is None:
                break
            if self._muted:
                det.reset()
                continue
            try:
                self.on_level(float(np.sqrt(np.mean(b ** 2))))
            except Exception:
                pass
            was = det.speaking
            utt = det.feed(b)
            if det.speaking and not was:
                last_partial, last_text = time.time(), ""
            if det.speaking and time.time() - last_partial >= PARTIAL_EVERY_S:
                last_partial = time.time()
                try:
                    t = self._quick(det.audio_so_far())
                    if t and t != last_text:
                        last_text = t
                        self.on_partial(t)
                except Exception:
                    pass
            if utt is not None:
                try:
                    text, _lang = self.transcribe(utt)
                    if text:
                        self.on_final(text, len(utt) / SR)
                except Exception:
                    pass
                while not self._q.empty():
                    try: self._q.get_nowait()
                    except queue.Empty: break
