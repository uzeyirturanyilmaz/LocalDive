"""Feeds every protocol message to the overlay page (headless) and checks the DOM."""
import json
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QEventLoop, QTimer, QUrl  # noqa: E402
from PySide6.QtWebEngineCore import QWebEnginePage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

OVERLAY = Path(__file__).resolve().parents[1] / "localdive" / "ui" / "overlay" / "index.html"
TRAY = OVERLAY.parents[1] / "tray" / "index.html"


def _app():
    app = QApplication.instance()
    if app is None:
        from PySide6.QtCore import Qt
        QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
        app = QApplication(sys.argv[:1])
    return app


def _wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _js(page, code):
    box = {}
    loop = QEventLoop()

    def done(v):
        box["v"] = v
        loop.quit()
    page.runJavaScript(code, done)
    QTimer.singleShot(5000, loop.quit)
    loop.exec()
    return box.get("v")


def _load(path):
    _app()
    page = QWebEnginePage()
    loop = QEventLoop()
    page.loadFinished.connect(lambda ok: loop.quit())
    page.load(QUrl.fromLocalFile(str(path)))
    QTimer.singleShot(15000, loop.quit)
    loop.exec()
    _wait(200)
    return page


def _apply(page, msg):
    _js(page, "LD.apply(%s); 0" % json.dumps(msg))


def _dbg(page):
    return _js(page, "JSON.stringify(LD.debug())") and json.loads(_js(page, "JSON.stringify(LD.debug())"))


def test_bridge_maps_messages():
    page = _load(OVERLAY)
    assert _js(page, "typeof LD.apply") == "function"

    # every state message sets data-state and the status label
    expected = {"bosta": (0, "Boşta"), "dinliyor": (1, "Dinliyor"), "dusunuyor": (2, "Düşünüyor"),
                "uyguluyor": (3, "Uyguluyor"), "onay": (4, "Onay bekliyor"), "duraklatildi": (5, "Duraklatıldı")}
    for name, (idx, label) in expected.items():
        _apply(page, {"type": "state", "state": name})
        assert _js(page, "document.getElementById('island').dataset.state") == str(idx)
        assert _js(page, "document.getElementById('status').textContent") == label
        assert _js(page, "document.getElementById('resume').hidden") == (idx != 5)
    _apply(page, {"type": "state", "state": "bosta"})

    # live transcript replaces the "Dinliyor" label
    _apply(page, {"type": "state", "state": "dinliyor"})
    _apply(page, {"type": "transcript", "text": "Spotify'dan Billie", "final": False})
    assert _js(page, "document.getElementById('status').textContent") == "Spotify'dan Billie"
    _apply(page, {"type": "transcript", "text": "Spotify'dan Billie Eilish ara", "final": True})
    assert "Eilish ara" in _js(page, "document.getElementById('status').textContent")

    # command shown in the quote once thinking
    _apply(page, {"type": "state", "state": "dusunuyor"})
    assert "Billie Eilish ara" in _js(page, "document.getElementById('quote').textContent")

    # plan + step
    steps = ["Spotify'ı aç", "Ara", "Sanatçıyı seç", "Çal"]
    _apply(page, {"type": "plan", "steps": steps, "current": 1})
    _apply(page, {"type": "state", "state": "uyguluyor"})
    assert _js(page, "document.getElementById('plan').hidden") is False
    assert _js(page, "document.getElementById('count').textContent") == "2 / 4"
    assert _js(page, "document.querySelectorAll('#steps li').length") == 4
    assert _js(page, "document.querySelector('#steps li[aria-current]').textContent") == "Ara"
    _apply(page, {"type": "step", "index": 2, "label": "Billie Eilish'e tıkla", "target": {"x": 10, "y": 20}})
    assert _js(page, "document.getElementById('action').textContent") == "Billie Eilish'e tıkla"
    assert _js(page, "document.getElementById('count').textContent") == "3 / 4"

    # action confirmation card
    _apply(page, {"type": "confirm", "id": "c1", "kind": "action", "label": "Gönder'e tıklayayım mı?",
                  "text": None, "timeout_s": 8})
    assert _js(page, "document.getElementById('ask').hidden") is False
    assert _js(page, "document.getElementById('island').dataset.state") == "4"
    assert _js(page, "document.getElementById('askLabel').textContent") == "Gönder'e tıklayayım mı?"
    assert _js(page, "document.getElementById('yes').textContent") == "Onayla"
    assert _js(page, "document.getElementById('no').textContent") == "İptal"
    assert _js(page, "document.getElementById('askText').hidden") is True
    assert "8 sn" in _js(page, "document.getElementById('time').textContent")
    _js(page, "document.getElementById('yes').click(); 0")
    assert _js(page, "document.getElementById('ask').hidden") is True
    out = _js(page, "JSON.stringify(LD.outbox.filter(m=>m.type==='confirm_answer'))")
    assert json.loads(out) == [{"type": "confirm_answer", "id": "c1", "ok": True}]

    # text confirmation card
    _apply(page, {"type": "confirm", "id": "c2", "kind": "text", "label": "Bu metni yazayım mı?",
                  "text": "Merhaba Ayşe", "timeout_s": 8})
    assert _js(page, "document.getElementById('ask').hidden") is False
    assert _js(page, "document.getElementById('yes').textContent") == "Yaz"
    assert _js(page, "document.getElementById('askText').hidden") is False
    assert _js(page, "document.getElementById('askText').textContent") == "Merhaba Ayşe"
    _js(page, "document.getElementById('no').click(); 0")
    out = json.loads(_js(page, "JSON.stringify(LD.outbox.filter(m=>m.type==='confirm_answer'))"))
    assert out[-1] == {"type": "confirm_answer", "id": "c2", "ok": False}

    # leaving the confirm state removes the card
    _apply(page, {"type": "confirm", "id": "c3", "kind": "action", "label": "x", "text": None, "timeout_s": 8})
    _apply(page, {"type": "state", "state": "uyguluyor"})
    assert _js(page, "document.getElementById('ask').hidden") is True

    # error, queued, status (no crash, text visible)
    _apply(page, {"type": "error", "message": "Model yeniden başlatılıyor"})
    assert "Model yeniden başlatılıyor" in _js(page, "document.getElementById('quote').textContent")
    _apply(page, {"type": "queued", "text": "bir şey"})
    assert "bir şey" in _js(page, "document.getElementById('quote').textContent")
    _apply(page, {"type": "status", "model": "qwen3-vl-8b", "latency_ms": 800, "gpu_used_mb": 9000, "gpu_total_mb": 12288})

    # typed command goes out as a command message
    _apply(page, {"type": "state", "state": "bosta"})
    _js(page, "document.getElementById('input').value='Notepad aç'; document.getElementById('command').requestSubmit(); 0")
    out = json.loads(_js(page, "JSON.stringify(LD.outbox.filter(m=>m.type==='command'))"))
    assert out == [{"type": "command", "text": "Notepad aç"}]

    # gizli puts the island away; the island box is reported to the native side
    _apply(page, {"type": "state", "state": "gizli"})
    assert _js(page, "LD.debug().asleep") is True
    _js(page, "report(); 0")
    rects = json.loads(_js(page, "JSON.stringify(LD.outbox.filter(m=>m.type==='ui_rect'))"))
    assert rects and rects[-1]["asleep"] is True


def test_tray_page_maps_messages():
    page = _load(TRAY)
    _apply(page, {"type": "state", "state": "uyguluyor"})
    _apply(page, {"type": "plan", "steps": ["a", "b"], "current": 1})
    _apply(page, {"type": "status", "model": "Qwen3-VL 8B", "latency_ms": 800, "gpu_used_mb": 9626, "gpu_total_mb": 12288})
    assert _js(page, "document.getElementById('current').textContent") == "Uyguluyor"
    assert "2 / 2" in _js(page, "document.getElementById('step').textContent")
    assert "GPU 9,4 / 12 GB" in _js(page, "document.getElementById('meta').textContent")
    assert _js(page, "document.querySelector('.model[data-model=\"qwen3-vl-8b\"]').getAttribute('aria-pressed')") == "true"
    _js(page, "document.querySelector('.model[data-model=\"gui-owl-1.5-4b\"]').click(); 0")
    sent = json.loads(_js(page, "JSON.stringify(LD.outbox)"))
    assert {"type": "set_model", "name": "gui-owl-1.5-4b"} in sent
    _js(page, "document.getElementById('stop').click(); 0")
    assert {"type": "stop"} in json.loads(_js(page, "JSON.stringify(LD.outbox)"))
    _apply(page, {"type": "state", "state": "duraklatildi"})
    assert "Devam" in _js(page, "document.getElementById('pause').textContent")
    _js(page, "document.getElementById('pause').click(); 0")
    assert {"type": "resume"} in json.loads(_js(page, "JSON.stringify(LD.outbox)"))
