import json
import threading
import time
import wave
from types import SimpleNamespace

import numpy as np
import pytest

import localdive.speech as speech_module


@pytest.fixture(autouse=True)
def utterances_in_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(speech_module, "UTTERANCE_DIR", tmp_path / "utterances")
from localdive.config import ROOT, load_settings
from localdive.speech import SR, BLOCK, Speech, UtteranceDetector, _Partial, _looks_complete, wake_split


def test_wake_split():
    assert wake_split("Hey LocalDive, YouTube'u aç")[0] is True
    assert wake_split("Hey lo Jal Dive, YouTube'u aç") == (True, "YouTube'u aç")
    assert wake_split("Hey Local Dive") == (True, "")
    assert wake_split("YouTube'u aç")[0] is False
    ok, cmd = wake_split("Hey Local Dive, Spotify'dan Billie Eilish için arama yap")
    assert ok and cmd.startswith("Spotify")


def _run(det, audio):
    out = []
    for i in range(0, len(audio) - BLOCK + 1, BLOCK):
        u = det.feed(audio[i:i + BLOCK])
        if u is not None:
            out.append(u)
    return out


def _noise(sec, rng, level=0.002):
    return (rng.standard_normal(int(sec * SR)) * level).astype(np.float32)


def test_vad_cuts_utterance():
    rng = np.random.default_rng(0)
    t = np.arange(int(1.5 * SR)) / SR
    tone = (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    audio = np.concatenate([_noise(1, rng), tone + _noise(1.5, rng), _noise(1.5, rng)])
    det = UtteranceDetector(noise=0.002)
    out = _run(det, audio)
    assert len(out) == 1
    assert 1.3 <= len(out[0]) / SR <= 2.3


def test_vad_ignores_short_click():
    rng = np.random.default_rng(1)
    click = np.zeros(int(0.3 * SR), np.float32)
    t = np.arange(len(click)) / SR
    click[:] = 0.3 * np.sin(2 * np.pi * 1000 * t) * np.exp(-t * 8)
    audio = np.concatenate([_noise(1, rng), click + _noise(0.3, rng), _noise(2, rng)])
    assert _run(UtteranceDetector(noise=0.002), audio) == []


def test_vad_ignores_weak_long_noise():
    # above the 0.012 absolute floor but not far above a loud noise floor
    rng = np.random.default_rng(2)
    audio = np.concatenate([_noise(1, rng, 0.01), _noise(1.0, rng, 0.02), _noise(2, rng, 0.01)])
    assert _run(UtteranceDetector(noise=0.01), audio) == []


@pytest.mark.parametrize(("text", "language", "silence_frames"), [
    ("YouTube'u açıyor", "tr", 22),
    ("Beni duyar mısın", "tr", 22),
    ("Can you hear me", "en", 22),
    ("Open Chrome", "en", 22),
    ("Open Chrome.", "en", 22),
    ("Open the", "en", 41),
    ("Open the.", "en", 41),
    ("YouTube'da bir", "tr", 41),
    ("ChatGPT ara, web sitesine gir ve.", "tr", 41),
])
def test_adaptive_endpoint(text, language, silence_frames):
    detector = UtteranceDetector(is_voice=lambda block: bool(block[0]))
    silence = np.zeros(BLOCK, np.float32)
    voice = np.ones(BLOCK, np.float32)
    for _ in range(12):
        assert detector.feed(silence) is None
    for _ in range(20):
        assert detector.feed(voice) is None
    complete = _looks_complete(text, language)
    for _ in range(silence_frames - 1):
        assert detector.feed(silence, complete) is None
    audio = detector.feed(silence, complete)
    assert audio is not None
    assert np.flatnonzero(audio)[0] == int(0.3 * SR)
    assert np.count_nonzero(audio) == 20 * BLOCK


def test_streaming_vad_rejects_short_voice_and_caps_continuous_voice():
    detector = UtteranceDetector(is_voice=lambda block: bool(block[0]))
    silence = np.zeros(26 * BLOCK, np.float32)
    click = np.ones(18 * BLOCK, np.float32)  # 576 ms
    assert _run(detector, np.concatenate((silence, click, silence))) == []
    continuous = np.ones(470 * BLOCK, np.float32)
    (audio,) = _run(detector, continuous)
    assert len(audio) == int(15.3 * SR)


def test_stable_prefix_survives_a_revision_and_rolling_window():
    partial = _Partial(0)
    assert partial.update("YouTube'da kedi videosu", "tr", 0) == "YouTube'da kedi videosu"
    assert partial.stable == []
    assert partial.update("YouTube'da kedi ara", "tr", 0) == "YouTube'da kedi ara"
    assert partial.stable == ["YouTube'da", "kedi"]
    assert partial.update("kedi ara lütfen", "tr", BLOCK) == "YouTube'da kedi ara lütfen"
    assert partial.stable == ["YouTube'da", "kedi", "ara"]
    assert partial.update("ara şimdi", "tr", 2 * BLOCK) == "YouTube'da kedi ara şimdi"
    assert partial.stable == ["YouTube'da", "kedi", "ara"]


def test_capture_continues_during_slow_asr(monkeypatch):
    class Microphone:
        def __init__(self, *, callback, **kwargs):
            self.callback = callback

        def start(self):
            pass

        def stop(self):
            pass

        def close(self):
            pass

        def feed(self, value, frames):
            for _ in range(frames):
                block = np.full((BLOCK, 1), value, np.float32)
                self.callback(block, BLOCK, None, None)
                block.fill(-1)  # PortAudio can reuse the callback's input buffer.

    class FakeVAD:
        def reset(self):
            pass

        def __call__(self, block):
            return bool(block[0])

    partial_started = threading.Event()
    finish_partial = threading.Event()
    final_started = threading.Event()
    finish_final = threading.Event()
    endpoint_ready = threading.Event()
    rolling_ready = threading.Event()
    partial_emitted = threading.Event()
    done = threading.Event()
    calls, finals, starts, partials = [], [], [], []

    class FakeASR:
        def transcribe(self, audio, *, beam_size, vad_filter, **kwargs):
            calls.append((beam_size, vad_filter, audio))
            if len(calls) == 1:
                partial_started.set()
                assert finish_partial.wait(5)
            if len(calls) == 2:
                final_started.set()
                assert finish_final.wait(5)
            return [SimpleNamespace(text=f"söz {audio.max():g}")], SimpleNamespace(language="tr")

    def on_final(text, duration):
        finals.append((text, duration))
        if len(finals) == 2:
            done.set()

    def on_level(level):
        if level == 0.125:  # marker after endpoint processing of the previous frames
            endpoint_ready.set()
        if level == 0.875:
            rolling_ready.set()

    def on_partial(text):
        partials.append(text)
        partial_emitted.set()

    monkeypatch.setattr(speech_module, "_SileroVAD", FakeVAD)
    monkeypatch.setattr("sounddevice.InputStream", Microphone)
    from localdive.config import Settings

    s = Speech(Settings(), on_partial, on_final, on_level,
               on_speech_start=lambda: starts.append(len(finals)))
    s._model = FakeASR()
    s.start()
    try:
        mic = s._stream
        mic.feed(0, 12)
        mic.feed(0.25, 13)
        assert partial_started.wait(3)
        mic.feed(0.25, 27)
        mic.feed(0, 42)
        mic.feed(0.125, 1)
        assert endpoint_ready.wait(3)
        finish_partial.set()
        assert final_started.wait(3)

        # End the marker blip, then capture the second utterance during final ASR.
        endpoint_ready.clear()
        mic.feed(0, 42)
        mic.feed(0.5, 30)
        mic.feed(0, 42)
        mic.feed(0.125, 1)
        assert endpoint_ready.wait(3)
        assert starts == [0, 0, 0, 0]
        # The active third segment replaces its partial slot several times.
        # Its latest snapshot contains 6 seconds up to the 6.4 s sampling point.
        mic.feed(0.625, 150)
        mic.feed(0.75, 60)
        mic.feed(0.875, 1)
        assert rolling_ready.wait(3)
        finish_final.set()
        assert done.wait(3)
        assert partial_emitted.wait(3)
        assert partials == ["söz 0.75"]
        # Every final is decoded twice: beam 5, then greedy to catch an omitted part.
        assert [(beam, vad) for beam, vad, _ in calls] == [
            (1, False), (5, True), (1, True), (5, True), (1, True), (1, False)]
        latest = calls[-1][2]
        assert len(latest) == 6 * SR
        assert np.count_nonzero(latest == 0.75) == 49 * BLOCK
        for (_, _, audio), (text, duration), value, frames in zip((calls[1], calls[3]), finals,
                                                                  (0.25, 0.5), (40, 30)):
            np.testing.assert_array_equal(audio[:4800], 0)
            np.testing.assert_array_equal(audio[4800:4800 + frames * BLOCK], value)
            np.testing.assert_array_equal(audio[4800 + frames * BLOCK:], 0)
            assert text == f"söz {value:g}"
            assert duration == (4800 + frames * BLOCK + 3200) / SR
    finally:
        finish_partial.set()
        finish_final.set()
        s.stop()


def _wav(path):
    with wave.open(str(path), "rb") as w:
        assert w.getframerate() == SR
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768


@pytest.fixture(scope="module")
def speech():
    s = Speech(load_settings(), lambda t: None, lambda t, d: None, lambda l: None)
    s.load()
    return s


@pytest.mark.gpu
def test_transcribe_keeps_wake_word_in_real_recordings(speech):
    # With the old initial prompt Whisper dropped "Hey Local Dive" from these real recordings.
    from localdive.speech import wake_split
    for name, word in (("utt_151501_2.wav", "gizli"), ("utt_151623_1.wav", "")):
        text, lang = speech.transcribe(_wav(ROOT / "agent" / "voice" / name))
        assert lang in ("tr", "en")
        assert wake_split(text)[0], text
        assert word in text.casefold()


@pytest.mark.gpu
def test_lang_restricted(speech):
    audio = _wav(ROOT / "agent" / "voice" / "utt_150559_2.wav")  # "Merhaba."
    text, lang = speech.transcribe(audio)
    assert lang in ("tr", "en")
    assert lang != "ur"


@pytest.mark.gpu
def test_real_recordings(speech):
    idx = json.loads((ROOT / "agent" / "voice" / "_index.json").read_text(encoding="utf-8"))
    for d in idx:
        p = ROOT / "agent" / "voice" / d["file"]
        if not (p.exists() and d["good"]):
            continue
        audio = _wav(p)
        # real speech must survive the VAD
        noise = float(np.sqrt(np.mean(audio[:int(0.2 * SR)] ** 2))) if len(audio) > SR // 5 else 0.003
        det = UtteranceDetector(noise=min(noise, 0.004))
        padded = np.concatenate([audio, np.zeros(SR, np.float32)])
        assert len(_run(det, padded)) >= 1, d["file"]
        t = time.perf_counter()
        text, lang = speech.transcribe(audio)
        print(f"\n{d['file']} {len(audio)/SR:.1f}s -> {(time.perf_counter()-t)*1000:.0f} ms [{lang}] {text}")
        assert text and lang in ("tr", "en")


@pytest.mark.parametrize(("text", "expected"), [
    ("Sous-titres par Jérémy Diaz", True), ("Google, Google, Google, Google.", True),
    ("Altyazı M.K.", True), ("", True), ("Thank you.", True), ("Not Defteri'ni aç", False), ("hey LocalDive, YouTube aç", False),
])
def test_is_hallucination(text, expected):
    from localdive.speech import is_hallucination
    assert is_hallucination(text) is expected


def test_save_utterance_keeps_only_the_newest(tmp_path):
    from localdive.speech import save_utterance
    for i in range(4):
        save_utterance(np.zeros(1600, np.float32), f"söz {i}", tmp_path, keep=2)
        time.sleep(0.002)
    assert len(list(tmp_path.glob("*.wav"))) == 2 and len(list(tmp_path.glob("*.json"))) == 2


@pytest.mark.parametrize(("text", "expected"), [
    ("Üçüncü şarkısını çal. Hey Local Die.", (True, "Üçüncü şarkısını çal")),
    ("Sesi biraz kıs lütfen LocalDive", (True, "Sesi biraz kıs lütfen")),
    ("Hey lokal dayv aç", (True, "aç")),
    ("Bugün local bir dükkana gittik", (False, "Bugün local bir dükkana gittik")),
    ("Spotify aç", (False, "Spotify aç")),
])
def test_wake_phrase_anywhere_but_not_the_word_local(text, expected):
    assert wake_split(text) == expected


FULL = "Hey lo caldivell, youtube watch ve the last of us gameplay arat, en üstteki videoya tıkla."


@pytest.mark.parametrize("short,full,omitted", [
    ("En üstteki videoya tıkla.", FULL, True),
    (FULL, FULL, False),
    ("", FULL, False),
    ("Spotify'ı aç.", "Bugün hava çok güzel olacak galiba", False),
    ("Gizli sekme aç.", "Şey, ya gizli sekme aç.", False),
    ("videoyu aç", "videoyu aç videoyu aç videoyu aç videoyu aç", False),
])
def test_omits(short, full, omitted):
    from localdive.speech import _omits
    assert _omits(short, full) is omitted


def test_final_decode_keeps_the_start_of_the_sentence(monkeypatch):
    from localdive.speech import WhisperEngine
    engine = WhisperEngine()
    monkeypatch.setattr(engine, "load", lambda: None)
    monkeypatch.setattr(engine, "_language_probs", lambda audio: {"tr": 0.99})
    monkeypatch.setattr(engine, "_run", lambda audio, lang, beam, vad: (
        FULL if beam == 1 else "En üstteki videoya tıkla.", lang))
    assert engine.transcribe(np.zeros(SR, np.float32), ("tr", "en")) == (FULL, "tr")


@pytest.mark.gpu
def test_bench_clip_is_transcribed_whole(speech):
    text = speech.transcribe(_wav(ROOT / "bench" / "audio" / "cmd_tr_en.wav"))[0].casefold()
    assert "last of us" in text and "en üstteki" in text
