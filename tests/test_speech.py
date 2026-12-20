import json
import time
import wave

import numpy as np
import pytest

from localdive.config import ROOT, load_settings
from localdive.speech import SR, BLOCK, Speech, UtteranceDetector, wake_split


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
def test_transcribe_bench_audio(speech):
    text, lang = speech.transcribe(_wav(ROOT / "bench" / "audio" / "cmd_tr_en.wav"))
    assert "last of us" in text.casefold()
    assert lang in ("tr", "en")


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
