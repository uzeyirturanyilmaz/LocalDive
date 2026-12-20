import json
import wave
from pathlib import Path

import numpy as np

from bench.asr_eval import read_wav, wer_cer
from bench.record_voice import load_labels, save_labels, write_wav

ROOT = Path(__file__).resolve().parents[1]


def test_sentence_set():
    rows = json.loads((ROOT / "bench" / "voice_sentences.json").read_text(encoding="utf-8"))
    assert len(rows) == 160
    assert len({row["id"] for row in rows}) == 160
    assert len({row["text"].casefold() for row in rows}) == 160
    assert all(row["lang"] in {"tr", "en", "mix"} and row["text"].strip() for row in rows)
    assert "?" not in "".join(row["text"] for row in rows if row["lang"] == "tr")  # encoding damage
    assert any("ş" in row["text"] or "ğ" in row["text"] for row in rows)


def test_wer_cer():
    assert wer_cer("merhaba dünya", "merhaba dünya") == (0, 0)
    assert wer_cer("Merhaba, dünya!", "merhaba dünya")[0] == 0
    assert wer_cer("a b", "a c")[0] == 0.5
    assert wer_cer("Billie Eilish araması yap", "Billie Eilish aroması yap")[0] == 0.25


def test_wav_and_labels_round_trip(tmp_path):
    audio = (np.sin(np.arange(16000) / 10) * 0.3).astype(np.float32)
    path = tmp_path / "x.wav"
    write_wav(path, audio)
    with wave.open(str(path)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
    assert np.allclose(read_wav(path), audio, atol=1e-4)
    labels = {"tr_001": {"id": "tr_001", "text": "Spotify'ı aç"}}
    save_labels(tmp_path / "l.jsonl", labels)
    assert load_labels(tmp_path / "l.jsonl") == labels
