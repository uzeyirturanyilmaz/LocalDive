"""Streaming Silero endpointing and faster-whisper (GPU, fp16, tr/en)."""
from __future__ import annotations

import difflib
import gc
import os
import queue
import re
import threading
import time
from collections import Counter, deque
from functools import lru_cache
from importlib.metadata import distribution
from pathlib import Path
from typing import Callable
from urllib.parse import urlencode

import numpy as np

from .config import ROOT, Settings
from .remote import GatewayConnection, gateway_url

SR = 16000
BLOCK = 512
WAKE = ["localdive", "lokaldayv", "lokaldiv", "lokaldaiv", "localdiv"]
# No initial prompt: Whisper repeats a prompt verbatim on silence or noise ("YouTube, Gmail, Chrome,
# Google."), which turned background sound into commands.
NO_SPEECH_MAX = 0.6
LOGPROB_MIN = -1.0
# Phrases Whisper is known to invent on silence, music or noise (normalized, substring match).
HALLUCINATIONS = (
    "sous titres", "sous titrage", "amara org", "subtitles by", "subtitles made by", "thanks for watching",
    "thank you for watching", "altyazi", "izlediginiz icin tesekkur", "abone olmayi unutmayin",
    "bir sonraki videoda gorusmek uzere", "please subscribe", "like and subscribe",
)

# Whole-utterance outputs Whisper produces on silence (measured: "Thank you." on silence, hiss and hum).
# Turkish mode: above this Whisper's Turkish probability, transcribe as Turkish directly.
TR_SURE = 0.5
# English must beat Turkish's mean log-probability by this much to win an ambiguous short utterance.
TR_BONUS = 0.15
UTTERANCE_DIR = ROOT / "logs" / "utterances"
UTTERANCE_KEEP = 200


def save_utterance(audio: np.ndarray, text: str, folder: Path | None = None, keep: int = UTTERANCE_KEEP) -> None:
    """Keep the last `keep` finalized utterances (wav + transcript) on this PC only, so speech recognition
    can be measured and tuned on real usage without the user repeating anything."""
    import json
    import wave
    folder = folder or UTTERANCE_DIR
    try:
        folder.mkdir(parents=True, exist_ok=True)
        stem = time.strftime("%Y%m%d_%H%M%S") + f"_{int(time.time() * 1000) % 1000:03d}"
        pcm = (np.clip(np.asarray(audio, dtype=np.float32).flatten(), -1, 1) * 32767).astype("<i2")
        with wave.open(str(folder / f"{stem}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes(pcm.tobytes())
        (folder / f"{stem}.json").write_text(json.dumps({"text": text}, ensure_ascii=False), encoding="utf-8")
        wavs = sorted(folder.glob("*.wav"))
        for old in wavs[:-keep]:
            old.unlink(missing_ok=True)
            old.with_suffix(".json").unlink(missing_ok=True)
    except OSError:
        pass
HALLUCINATIONS_EXACT = {"thank you", "thanks", "thank you very much", "you", "bye", "bye bye", "tesekkurler"}


def _norm(text: str) -> str:
    import unicodedata
    text = unicodedata.normalize("NFKD", text.casefold().replace("ı", "i"))
    return " ".join(re.findall(r"[^\W_]+", "".join(c for c in text if not unicodedata.combining(c))))


def is_hallucination(text: str) -> bool:
    """True for transcripts that are almost certainly not the user talking to LocalDive."""
    norm = _norm(text)
    if not norm:
        return True
    if any(h in norm for h in HALLUCINATIONS) or norm in HALLUCINATIONS_EXACT:
        return True
    words = norm.split()
    # The same word over and over ("Google, Google, Google, Google.") is a decoding loop.
    return len(words) >= 3 and len(set(words)) == 1


def _omits(short: str, full: str) -> bool:
    """True when `short` is `full` with a part left out. Beam search scores a shorter hypothesis higher and
    sometimes returns only the end of the sentence; the greedy decode keeps all of it."""
    a, b = (re.findall(r"[^\W_]+", t.casefold()) for t in (short, full))
    if not a or len(b) < len(a) + 3 or is_hallucination(full):
        return False
    trigrams = Counter(zip(b, b[1:], b[2:]))
    if trigrams.most_common(1)[0][1] >= 3:
        return False  # a decoding loop, not a fuller transcript
    matched = start = 0
    for word in a:
        for i in range(start, len(b)):
            if difflib.SequenceMatcher(None, word, b[i]).ratio() >= 0.8:
                matched, start = matched + 1, i + 1
                break
    return matched >= 0.8 * len(a)


MIN_VOICED_S = 0.6      # less voiced audio than this is a noise blip, not an utterance
# A pause to breathe mid-command is often 0.5-1 s. Cutting at 0.3 s sent half sentences to the agent.
END_SILENCE_S = 1.3
COMPLETE_SILENCE_S = 0.7
MAX_UTT_S = 15.0
PREROLL_S = 0.3
PARTIAL_EVERY_S = 0.4
PARTIAL_WINDOW_S = 6


def wake_split(text: str) -> tuple[bool, str]:
    """Return (wake_found, command) - fuzzy match of 'hey LocalDive' in the first words."""
    words = text.split()
    best = None  # (ratio, -n, start, n): best similarity wins; on a tie the shorter chunk, so commands aren't swallowed
    for start in range(0, min(3, len(words))):
        for n in range(1, min(4, len(words) - start) + 1):
            chunk = re.sub(r"[^a-zçğıöşü]", "", "".join(words[start:start + n]).casefold())
            chunk = chunk.removeprefix("hey").removeprefix("hay")
            if len(chunk) < 7:  # "local" alone is an ordinary word, not the wake phrase
                continue
            r = max(difflib.SequenceMatcher(None, chunk, w).ratio() for w in WAKE)
            if r >= 0.78 and (best is None or (round(r, 2), -n) > (round(best[0], 2), -best[3])):
                best = (r, -n, start, n)
    if best:
        _, _, start, n = best
        return True, " ".join(words[start + n:]).lstrip(" ,.!")
    # Said later in the sentence ("Üçüncü şarkısını çal. Hey LocalDive."): stricter match, and the
    # command is the rest of the sentence without the wake phrase.
    late = None
    for start in range(3, len(words)):
        for n in range(1, min(4, len(words) - start) + 1):
            raw = "".join(words[start:start + n]).casefold()
            chunk = re.sub(r"[^a-zçğıöşü]", "", raw).removeprefix("hey").removeprefix("hay")
            if len(chunk) < 7:
                continue
            r = max(difflib.SequenceMatcher(None, chunk, w).ratio() for w in WAKE)
            if r >= 0.8 and (late is None or (round(r, 2), -n) > (round(late[0], 2), -late[2])):
                late = (r, start, n)
    if late:
        _, start, n = late
        if start and re.sub(r"[^a-zçğıöşü]", "", words[start - 1].casefold()) in ("hey", "hay"):
            start, n = start - 1, n + 1
        rest = words[:start] + words[start + n:]
        return True, " ".join(rest).strip(" ,.!")
    return False, text


@lru_cache(maxsize=1)
def _vad_session():
    # Load the packaged CPU model without importing faster-whisper/CTranslate2 on clients.
    import onnxruntime

    path = distribution("faster-whisper").locate_file("faster_whisper/assets/silero_vad_v6.onnx")
    options = onnxruntime.SessionOptions()
    options.inter_op_num_threads = options.intra_op_num_threads = 1
    options.enable_cpu_mem_arena = False
    options.log_severity_level = 4
    return onnxruntime.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])


class _SileroVAD:
    def __init__(self):
        self._session = _vad_session()
        self.reset()

    def reset(self) -> None:
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros_like(self._h)
        self._context = np.zeros(64, dtype=np.float32)

    def __call__(self, block: np.ndarray) -> bool:
        audio = np.concatenate((self._context, block))[None, :]
        score, self._h, self._c = self._session.run(
            None, {"input": audio, "h": self._h, "c": self._c}
        )
        self._context = block[-64:]
        return score.item() >= 0.5


class UtteranceDetector:
    """Track an utterance against the sample clock and retain its pre-roll."""

    def __init__(self, noise: float | None = None, sr: int = SR, *,
                 is_voice: Callable[[np.ndarray], bool] | None = None):
        self.sr = sr
        self._noise = noise
        self._is_voice = is_voice
        if is_voice is None and noise is None:
            self._is_voice = _SileroVAD()
        self._pre_roll = int(PREROLL_S * sr)
        self._pre_blocks = (self._pre_roll + BLOCK - 1) // BLOCK
        capacity = self._pre_blocks + (int(MAX_UTT_S * sr) + BLOCK - 1) // BLOCK
        self._ring: deque[np.ndarray] = deque(maxlen=capacity)
        self.reset()

    def reset(self) -> None:
        self._ring.clear()
        if isinstance(self._is_voice, _SileroVAD):
            self._is_voice.reset()
        self._finish()

    def _finish(self) -> None:
        self.speaking = False
        self.length = self.silent = self.voiced = self._prefix = 0
        self._rms_sum = 0.0

    @property
    def samples(self) -> int:
        return self._prefix + self.length

    def audio_so_far(self, limit: int | None = None) -> np.ndarray:
        samples = self.samples
        if limit is not None:
            samples = min(samples, limit)
        if not samples:
            return np.empty(0, dtype=np.float32)
        count = (samples + BLOCK - 1) // BLOCK
        frames = list(self._ring)[-count:]
        return np.concatenate(frames)[-samples:]

    def feed(self, block: np.ndarray, complete: bool = False) -> np.ndarray | None:
        rms = 0.0
        if self._is_voice is None:
            # Preserve the explicit noise-floor mode used by recorded-audio checks.
            rms = float(np.sqrt(np.mean(block ** 2)))
            voiced = rms > max(self._noise * 3.0, 0.012)
        else:
            voiced = self._is_voice(block)

        if not self.speaking and voiced:
            self._prefix = min(self._pre_roll, len(self._ring) * BLOCK)
            self.speaking = True
        self._ring.append(block)
        if not self.speaking:
            return None

        self.length += len(block)
        if voiced:
            self.silent = 0
            self.voiced += len(block)
            self._rms_sum += rms
        else:
            self.silent += len(block)
        threshold = COMPLETE_SILENCE_S if complete else END_SILENCE_S
        if self.silent < threshold * self.sr and self.length < MAX_UTT_S * self.sr:
            return None

        audio = None
        if self.voiced >= MIN_VOICED_S * self.sr:
            if self._is_voice is not None or self._rms_sum * BLOCK >= self._noise * 4 * self.voiced:
                audio = self.audio_so_far()
                trim = max(0, self.silent - int(0.2 * self.sr))
                end = self._prefix + min(self.length - trim, int(MAX_UTT_S * self.sr))
                audio = audio[:end]
        self._finish()
        return audio


_TURKISH_END = re.compile(r"(?:ar|er|ır|ir|ur|ür|yor|dı|di|sın|sin|mı|mi|mu|mü|ın|in|un|ün)$")
_ENGLISH_END = re.compile(
    r"\b(?:please|thanks|now|today|tomorrow|yesterday|tonight|again|here|there|"
    r"yes|no|okay|me|you|him|her|us|them|it|done|enough)$"
)
_ENGLISH_COMMAND = re.compile(
    r"^(?:please\s+)?(?:open|close|show|find|search|play|pause|stop|start|go|turn|"
    r"tell|write|type|read|click|press|select|switch|set|move|scroll)\b"
)
_ENGLISH_CONTINUATION = re.compile(
    r"\b(?:a|an|the|my|your|this|that|and|or|then|with|for|of|to|in|on|at|"
    r"by|from|about|into|as|if|when|because)$"
)


def _looks_complete(text: str, lang: str) -> bool:
    # Whisper puts a full stop after almost every partial, so punctuation says nothing about whether the
    # user has finished; judge by the last word only.
    text = text.rstrip().rstrip("\"'”’»)]}.!?…,;: ").rstrip()
    if lang == "tr":
        words = text.translate(str.maketrans("Iİ", "ıi")).lower().split()
        return bool(words and words[-1] not in {"bir", "her"} and _TURKISH_END.search(words[-1]))
    text = text.lower()
    return lang == "en" and bool(
        _ENGLISH_END.search(text)
        or (_ENGLISH_COMMAND.match(text) and " " in text
            and not _ENGLISH_CONTINUATION.search(text) and text[-1].isalnum())
    )


def _word_key(word: str) -> str:
    return word.casefold().strip(".,!?…:;\"'“”‘’")


class _Partial:
    def __init__(self, generation: int):
        self.generation = generation
        self.complete = False
        self.stable: list[str] = []
        self.previous: list[str] = []
        self.offset = 0
        self.displayed = ""

    def update(self, text: str, lang: str, offset: int) -> str:
        words = text.split()
        self.complete = _looks_complete(text, lang)
        start = len(self.stable)
        if offset == self.offset:
            # The window still has the same origin.
            current = words[start:]
        else:
            # A rolling window can start inside the committed text.
            stable_keys = [_word_key(word) for word in self.stable]
            keys = [_word_key(word) for word in words]
            overlap = next((n for n in range(min(start, len(words)), 0, -1)
                            if stable_keys[-n:] == keys[:n]), 0)
            current = words[overlap:]
        for previous, word in zip(self.previous, current):
            if _word_key(previous) != _word_key(word):
                break
            self.stable.append(word)
        self.previous = current[len(self.stable) - start:]
        self.offset = offset
        return " ".join(self.stable + self.previous)


class _Stream:
    def __init__(self):
        self.audio = queue.SimpleQueue()
        self.ready = threading.Condition()
        self.active: _Partial | None = None
        self.partial: tuple[_Partial, np.ndarray, int] | None = None
        self.finals: deque[tuple[_Partial, np.ndarray]] = deque()
        self.closed = False


def _add_cuda_dlls() -> None:
    for p in (ROOT / ".venv" / "Lib" / "site-packages" / "nvidia").glob("*/bin"):
        try:
            os.add_dll_directory(str(p))
        except (OSError, AttributeError):
            pass
        os.environ["PATH"] = str(p) + os.pathsep + os.environ["PATH"]


class WhisperEngine:
    def __init__(self):
        self._model = None
        self._model_lock = threading.RLock()

    def unload(self) -> None:
        with self._model_lock:
            self._model = None
            gc.collect()

    # ---- model
    def load(self) -> None:
        with self._model_lock:
            if self._model is not None:
                return
            _add_cuda_dlls()
            from faster_whisper import WhisperModel
            m = WhisperModel(str(ROOT / "models" / "whisper-large-v3-turbo"), device="cuda", compute_type="float16")
            m.transcribe(np.zeros(SR, dtype=np.float32), language="tr")  # warm-up
            self._model = m

    def _run(self, audio: np.ndarray, language: str | None, beam: int, vad: bool):
        text, lang, _ = self._run_scored(audio, language, beam, vad)
        return text, lang

    def _run_scored(self, audio: np.ndarray, language: str | None, beam: int, vad: bool):
        """(text, language, mean log-probability of the kept segments; higher = the model is surer)."""
        segs, info = self._model.transcribe(audio, language=language, beam_size=beam, vad_filter=vad,
                                            condition_on_previous_text=False)
        kept = [s for s in segs
                if not (getattr(s, "no_speech_prob", 0.0) > NO_SPEECH_MAX
                        and getattr(s, "avg_logprob", 0.0) < LOGPROB_MIN)]
        score = (sum(getattr(s, "avg_logprob", 0.0) for s in kept) / len(kept)) if kept else -10.0
        return " ".join(s.text.strip() for s in kept).strip(), info.language, score

    def _language_probs(self, audio: np.ndarray) -> dict[str, float]:
        try:
            _, _, probs = self._model.detect_language(audio)
            return dict(probs)
        except Exception:
            return {}

    def _language(self, audio: np.ndarray, languages) -> str:
        """The most likely language among the allowed ones (Turkish mode: tr/en; English mode: en only).
        Never a third language: Whisper sometimes heard Turkish as Russian."""
        allowed = tuple(languages) or ("tr",)
        if len(allowed) == 1:
            return allowed[0]
        scores = self._language_probs(audio)
        if allowed[0] == "tr" and scores.get("tr", 0.0) >= TR_SURE:
            return "tr"
        return max(allowed, key=lambda lang: scores.get(lang, 0.0))

    def transcribe(self, audio: np.ndarray, languages) -> tuple[str, str]:
        audio = np.asarray(audio, dtype=np.float32).flatten()
        with self._model_lock:
            self.load()
            allowed = tuple(languages) or ("tr",)
            if allowed[0] != "tr" or len(allowed) == 1:
                lang = self._language(audio, languages)
                return self._best(audio, lang), lang
            # Turkish mode. Long Turkish sentences are detected as tr with ~1.0, but short ones with an
            # English name ("Spotify'ı aç", "dur") came out as English garbage ("Spotify Arch", "though").
            # Unless Turkish is clear, decode both and keep the one the model is surer of, favouring tr.
            probs = self._language_probs(audio)
            p_tr, p_en = probs.get("tr", 0.0), probs.get("en", 0.0)
            if not probs or (p_tr >= TR_SURE and p_tr >= 2 * p_en):
                return self._best(audio, "tr"), "tr"
            tr_text, _, tr_score = self._run_scored(audio, "tr", 5, True)
            en_text, _, en_score = self._run_scored(audio, "en", 5, True)
            if en_score > tr_score + TR_BONUS:
                return self._best(audio, "en", en_text), "en"
            return self._best(audio, "tr", tr_text), "tr"

    def _best(self, audio: np.ndarray, lang: str, beam_text: str | None = None) -> str:
        if beam_text is None:
            beam_text, _ = self._run(audio, lang, 5, True)
        if not beam_text:
            return beam_text
        greedy, _ = self._run(audio, lang, 1, True)
        return greedy if _omits(beam_text, greedy) else beam_text

    def quick(self, audio: np.ndarray, languages) -> tuple[str, str]:
        with self._model_lock:
            self.load()
            lang = self._language(audio, languages)
            text, _ = self._run(audio, lang, 1, False)
        return text, lang

class RemoteEngine:
    def __init__(self, settings: Settings):
        self._gateway = GatewayConnection(gateway_url(settings), local_token=settings.role == "host")
        self._lock = threading.Lock()

    def load(self) -> None:
        pass

    def unload(self) -> None:
        with self._lock:
            self._gateway.close()

    def _decode(self, audio, languages, mode, timeout):
        query = urlencode({"mode": mode, "languages": ",".join(languages or ("tr",))})
        pcm = (np.clip(np.asarray(audio).flatten(), -1, 1) * 32767).astype("<i2")
        with self._lock:
            result = self._gateway.request("/asr?" + query, body=pcm.tobytes(),
                                           content_type="application/octet-stream", timeout=timeout)
        return result["text"], result["lang"]

    def transcribe(self, audio, languages):
        return self._decode(audio, languages, "final", 20)

    def quick(self, audio, languages):
        return self._decode(audio, languages, "quick", 4)


class Speech:
    def __init__(self, settings: Settings, on_partial: Callable[[str], None],
                 on_final: Callable[[str, float], None], on_level: Callable[[float], None],
                 *, on_speech_start: Callable[[], None] | None = None):
        self.settings = settings
        self.on_partial, self.on_final, self.on_level = on_partial, on_final, on_level
        self.on_speech_start = on_speech_start
        self.engine = (WhisperEngine() if settings.role == "local" else RemoteEngine(settings))
        self._mute_state = (False, 0)
        self._stream = None
        self._pipeline: _Stream | None = None
        self._thread: threading.Thread | None = None
        self._worker: threading.Thread | None = None

    @property
    def _model(self):
        return self.engine._model

    @_model.setter
    def _model(self, model):
        self.engine._model = model

    def load(self) -> None:
        self.engine.load()

    def transcribe(self, audio: np.ndarray) -> tuple[str, str]:
        return self.engine.transcribe(audio, self.settings.languages)

    def _quick(self, audio: np.ndarray) -> tuple[str, str]:
        return self.engine.quick(audio, self.settings.languages)

    # ---- mic loop
    def mute(self, flag: bool) -> None:
        muted, generation = self._mute_state
        if flag != muted:
            self._mute_state = (flag, generation + 1)

    def start(self) -> None:
        if self._pipeline is not None:
            return
        import sounddevice as sd
        self.load()
        detector = UtteranceDetector()
        pipeline = _Stream()

        def capture(data, frames, timing, status):
            muted, generation = self._mute_state
            if not muted:
                pipeline.audio.put((generation, data[:, 0].copy()))

        self._stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=BLOCK,
                                      callback=capture)
        self._pipeline = pipeline
        try:
            self._stream.start()
            self._thread = threading.Thread(target=self._loop, args=(pipeline, detector),
                                            daemon=True, name="speech-endpoint")
            self._worker = threading.Thread(target=self._asr_loop, args=(pipeline,),
                                            daemon=True, name="speech-asr")
            self._worker.start()
            self._thread.start()
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        pipeline = self._pipeline
        if pipeline is not None:
            with pipeline.ready:
                pipeline.closed = True
                pipeline.active = pipeline.partial = None
                pipeline.finals.clear()
                pipeline.ready.notify()
            pipeline.audio.put(None)
        if self._stream is not None:
            try:
                self._stream.stop()
            except Exception:
                pass
            try:
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        for thread in (self._thread, self._worker):
            if thread is not None and thread is not threading.current_thread() and thread.ident is not None:
                thread.join(timeout=5)
        if isinstance(self.engine, RemoteEngine) and (self._worker is None or not self._worker.is_alive()):
            self.engine.unload()
        self._thread = self._worker = self._pipeline = None

    @staticmethod
    def _emit(callback, *args) -> None:
        if callback is not None:
            try:
                callback(*args)
            except Exception:
                pass

    def _loop(self, pipeline: _Stream, detector: UtteranceDetector) -> None:
        generation = -1
        active = None
        interval = int(PARTIAL_EVERY_S * SR)
        window = PARTIAL_WINDOW_S * SR
        next_partial = interval
        while not pipeline.closed:
            frame = pipeline.audio.get()
            if frame is None or pipeline.closed:
                return
            epoch, block = frame
            if self._mute_state != (False, epoch):
                continue
            if generation != epoch:
                generation = epoch
                detector.reset()
                active = None

            audio = detector.feed(block, active is not None and active.complete)
            started = detector.speaking and active is None
            with pipeline.ready:
                if pipeline.closed:
                    return
                if started:
                    active = _Partial(epoch)
                    next_partial = interval
                if not detector.speaking:
                    if audio is not None and active is not None:
                        pipeline.finals.append((active, audio))
                    active = None
                pipeline.active = active
                if pipeline.partial is not None and pipeline.partial[0] is not active:
                    pipeline.partial = None
                if active is not None and detector.length >= next_partial:
                    samples = detector.audio_so_far(window)
                    # Relative movement of the window from its first sample.
                    offset = max(0, detector.samples - window)
                    pipeline.partial = (active, samples, offset)
                    next_partial += interval
                if pipeline.finals or pipeline.partial is not None:
                    pipeline.ready.notify()
            if started:
                self._emit(self.on_speech_start)
            self._emit(self.on_level, float(np.sqrt(np.mean(block ** 2))))

    def _asr_loop(self, pipeline: _Stream) -> None:
        last_emit = float("-inf")
        while True:
            with pipeline.ready:
                pipeline.ready.wait_for(lambda: pipeline.closed or pipeline.finals or pipeline.partial)
                if pipeline.closed:
                    return
                final = bool(pipeline.finals)
                if final:
                    active, audio = pipeline.finals.popleft()
                else:
                    active, audio, offset = pipeline.partial
                    pipeline.partial = None

            if self._mute_state != (False, active.generation):
                continue
            try:
                if final:
                    text, _ = self.transcribe(audio)
                else:
                    text, lang = self._quick(audio)
            except Exception:
                continue
            if pipeline.closed or self._mute_state != (False, active.generation):
                continue
            if final:
                if text:
                    self._emit(self.on_final, text, len(audio) / SR)
                save_utterance(audio, text)
            else:
                with pipeline.ready:
                    if pipeline.closed or pipeline.active is not active or pipeline.finals:
                        continue
                    display = active.update(text, lang, offset)
                now = time.monotonic()
                if display and display != active.displayed and now - last_emit >= PARTIAL_EVERY_S:
                    active.displayed = display
                    last_emit = now
                    self._emit(self.on_partial, display)
