"""Feeds every protocol message to the overlay page (headless) and checks the DOM."""
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QEventLoop, QPoint, QTimer, QUrl  # noqa: E402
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
    _apply(page, {"type": "gaze", "phase": "think"})
    assert _js(page, "LD.debug().status") == "Bakıyor"
    _apply(page, {"type": "gaze", "phase": "act"})
    assert _js(page, "LD.debug().status") == "Karar veriyor"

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
    assert _js(page, "LD.debug().collapsed") is False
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
    _apply(page, {"type": "state", "state": "uyguluyor"})
    assert _js(page, "LD.debug().collapsed") is True
    _apply(page, {"type": "confirm", "id": "c2", "kind": "text", "label": "Bu metni yazayım mı?",
                  "text": "Merhaba Ayşe", "timeout_s": 8})
    assert _js(page, "document.getElementById('ask').hidden") is False
    assert _js(page, "LD.debug().collapsed") is False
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
    assert _js(page, "LD.debug().collapsed") is True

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


def test_reply_and_intent_in_mini_and_expanded_bar():
    page = _load(OVERLAY)
    _apply(page, {"type": "state", "state": "dusunuyor"})
    _apply(page, {"type": "intent", "intent": "question", "label": "Soru"})
    reply = "Seni duyuyorum.\n" * 20
    _apply(page, {"type": "reply", "text": reply, "lang": "tr"})
    assert _js(page, "$('intent').textContent") == "Soru"
    assert _js(page, "$('intent').hidden") is False
    assert _js(page, "LD.debug().status") == reply
    assert _js(page, "getComputedStyle($('status')).whiteSpace") == "nowrap"
    assert _js(page, "getComputedStyle($('status')).textOverflow") == "ellipsis"

    _apply(page, {"type": "state", "state": "dinliyor"})
    assert _js(page, "$('level').classList.contains('live')") is True
    assert _js(page, "$('level').children.length") == 5
    _apply(page, {"type": "reply", "text": reply, "lang": "tr"})
    assert _js(page, "LD.debug().collapsed") is True
    _js(page, "$('status').click(); 0")
    assert _js(page, "LD.debug().collapsed") is False
    assert _js(page, "$('reply').textContent") == reply
    assert _js(page, "getComputedStyle($('reply')).overflowY") == "auto"
    assert _js(page, "$('reply').scrollHeight > $('reply').clientHeight") is True

    _apply(page, {"type": "state", "state": "bosta"})
    assert _js(page, "$('level').classList.contains('live')") is False
    assert _js(page, "$('reply').hidden") is False
    _apply(page, {"type": "intent", "intent": "task", "label": "Görev: Not Defteri’ni aç"})
    assert _js(page, "$('reply').hidden") is True
    assert _js(page, "$('intent').textContent") == "Görev"
    assert _js(page, "intent.title") == "Görev: Not Defteri’ni aç"
    _apply(page, {"type": "state", "state": "dinliyor"})
    assert _js(page, "$('intent').hidden && $('reply').hidden") is True
    assert _js(page, "LD.debug().status") == "Dinliyor"


def test_mini_and_idle_timers_follow_user_interaction():
    page = _load(OVERLAY)
    assert _js(page, "LD.debug().collapsed") is True
    _apply(page, {"type": "state", "state": "dinliyor"})
    # Drive the overlay's timeouts without sleeping or depending on Qt timer precision.
    assert _js(page, """(() => {
        let now = 0;
        const timers = new Map();
        window.setTimeout = (fn, ms) => {
            const id = Symbol();
            timers.set(id, {fn, due: now + ms});
            return id;
        };
        window.clearTimeout = id => timers.delete(id);
        window.advance = ms => {
            now += ms;
            for (const [id, timer] of timers) {
                if (timer.due <= now) {
                    timers.delete(id);
                    timer.fn();
                }
            }
        };
        return true;
    })()""") is True
    for state in ("dinliyor", "dusunuyor", "uyguluyor"):
        _apply(page, {"type": "state", "state": state})
        _js(page, "$('island').dispatchEvent(new Event('pointerenter')); 0")
        assert _js(page, "$('island').classList.contains('mini')") is True
        assert _js(page, "$('head').getBoundingClientRect().height") == 46

    _js(page, "$('status').click(); advance(3900); 0")
    _apply(page, {"type": "state", "state": "dusunuyor"})
    assert _js(page, "LD.debug().collapsed") is False
    _js(page, "advance(100); 0")
    assert _js(page, "LD.debug().collapsed") is True

    _js(page, """$('status').dispatchEvent(new KeyboardEvent('keydown', {
        key: 'a', bubbles: true, cancelable: true
    })); 0""")
    assert _js(page, "LD.debug().collapsed") is False
    assert _js(page, "$('input').value") == "a"
    _js(page, "advance(3900); $('input').dispatchEvent(new Event('input')); advance(100); 0")
    assert _js(page, "LD.debug().collapsed") is False
    _js(page, "advance(3900); 0")
    assert _js(page, "LD.debug().collapsed") is True

    _apply(page, {"type": "confirm", "id": "c1", "kind": "text", "label": "Bu metni yazayım mı?",
                  "text": "Merhaba Ayşe", "timeout_s": 8})
    _js(page, "advance(4000); 0")
    assert _js(page, "!LD.debug().collapsed && LD.debug().askVisible") is True

    _apply(page, {"type": "state", "state": "bosta"})
    _js(page, "advance(9999); 0")
    assert _js(page, "LD.debug().asleep") is False
    _js(page, "advance(1); 0")
    assert _js(page, "LD.debug().asleep") is True

    # hovering brings the hidden island back and keeps it until the pointer leaves
    _apply(page, {"type": "ui_hover", "on": True})
    _js(page, "advance(60000); 0")
    assert _js(page, "LD.debug().asleep") is False
    _apply(page, {"type": "ui_hover", "on": False})
    _js(page, "advance(9999); 0")
    assert _js(page, "LD.debug().asleep") is False
    _js(page, "advance(1); 0")
    assert _js(page, "LD.debug().asleep") is True

    _apply(page, {"type": "state", "state": "dinliyor"})
    assert _js(page, "!LD.debug().asleep && LD.debug().collapsed") is True


def test_hidden_island_reveals_after_pointer_rests(monkeypatch):
    _app()
    from localdive.ui import app as ui
    window = ui.OverlayWindow(exclude=False)
    posted, clock, cursor = [], [0.0], [QPoint(280, 0)]
    monkeypatch.setattr(window, "post", posted.append)
    monkeypatch.setattr(ui.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ui.QCursor, "pos", lambda: window.mapToGlobal(cursor[0]))

    def at(t, x, y):
        clock[0], cursor[0] = t, QPoint(x, y)
        window._hit_test()

    window.set_island_rect(180, 10, 200, 46, False)
    window.set_island_rect(180, -92, 200, 46, True)
    at(0.0, 280, 0)
    at(0.5, 280, 20)
    at(0.55, 280, 300)  # only passing by
    at(0.6, 280, 20)
    at(1.1, 280, 20)
    assert posted == []
    assert window._through is True
    at(1.25, 280, 20)
    assert posted == [{"type": "ui_hover", "on": True}]
    for y in (-92, -40, -5):  # sliding in: the pointer is still resting on the island's place
        window.set_island_rect(180, y, 200, 46, False)
        at(1.26, 280, 20)
    assert posted == [{"type": "ui_hover", "on": True}]
    window.set_island_rect(180, 10, 200, 46, False)
    at(1.3, 280, 20)
    assert window._through is False
    at(1.4, 280, 300)
    assert posted[1:] == [{"type": "ui_hover", "on": False}]


def test_overlay_stop_button():
    page = _load(OVERLAY)
    width = "$('stop').getBoundingClientRect().width"
    assert _js(page, width) == 0
    assert _js(page, "$('stop').getAttribute('aria-label')") == "Durdur"
    assert _js(page, "$('stop').title") == "Durdur (Esc Esc)"

    active = ("dinliyor", "dusunuyor", "uyguluyor", "onay", "duraklatildi")
    for state in active:
        _apply(page, {"type": "state", "state": state})
        assert _js(page, width) == 34
        if state == "onay":
            _apply(page, {"type": "confirm", "id": "c1", "label": "Gönderilsin mi?"})
        else:
            assert _js(page, "LD.debug().collapsed") is True
            _js(page, "$('stop').click(); 0")
            assert _js(page, "LD.debug().collapsed") is True
            _js(page, "$('status').click(); 0")
        assert _js(page, "LD.debug().collapsed") is False
        assert _js(page, width) == 34
        _js(page, "$('stop').click(); 0")
        assert _js(page, "LD.debug().collapsed") is False
        if state != "onay":
            _js(page, "$('fold').click(); 0")

    for state in ("bosta", "gizli"):
        _apply(page, {"type": "state", "state": state})
        assert _js(page, width) == 0
        _js(page, "$('stop').click(); 0")
    out = json.loads(_js(page, "JSON.stringify(LD.outbox.filter(m=>m.type==='stop'))"))
    assert out == [{"type": "stop"}] * (2 * len(active) - 1)


def test_tray_page_maps_messages():
    page = _load(TRAY)
    _apply(page, {"type": "state", "state": "dusunuyor"})
    _apply(page, {"type": "gaze", "phase": "think"})
    assert _js(page, "$('current').textContent") == "Bakıyor"
    _apply(page, {"type": "gaze", "phase": "act"})
    assert _js(page, "$('current').textContent") == "Karar veriyor"
    _apply(page, {"type": "state", "state": "uyguluyor"})
    _apply(page, {"type": "plan", "steps": ["a", "b"], "current": 1})
    _apply(page, {"type": "status", "model": "Qwen3-VL 8B", "latency_ms": 800, "gpu_used_mb": 9626, "gpu_total_mb": 12288})
    assert _js(page, "document.getElementById('current').textContent") == "Uyguluyor"
    assert "2 / 2" in _js(page, "document.getElementById('step').textContent")
    assert "GPU 9,4 / 12 GB" in _js(page, "document.getElementById('meta').textContent")
    assert _js(page, "document.querySelector('.model[data-model=\"qwen3-vl-8b\"]').getAttribute('aria-pressed')") == "true"
    _js(page, "document.querySelector('.model[data-model=\"ui-venus-2-9b\"]').click(); 0")
    sent = json.loads(_js(page, "JSON.stringify(LD.outbox)"))
    assert {"type": "set_model", "name": "ui-venus-2-9b"} in sent
    assert _js(page, "document.querySelector('.model[aria-pressed=true]').dataset.model") == "ui-venus-2-9b"
    _js(page, "document.getElementById('stop').click(); 0")
    assert {"type": "stop"} in json.loads(_js(page, "JSON.stringify(LD.outbox)"))
    _apply(page, {"type": "state", "state": "duraklatildi"})
    assert "Devam" in _js(page, "document.getElementById('pause').textContent")
    _js(page, "document.getElementById('pause').click(); 0")
    assert {"type": "resume"} in json.loads(_js(page, "JSON.stringify(LD.outbox)"))
    _apply(page, {"type": "state", "state": "dinliyor"})
    assert _js(page, "document.getElementById('current').textContent") == "Dinliyor"
