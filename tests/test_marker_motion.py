import math
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QPointF

from localdive.motion import travel_s
from localdive.ui import marker
from tests.test_ui_bridge import _app

FRAME = 1 / 165


@pytest.fixture
def layer(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = _app()
    assert app.platformName() == "offscreen"
    now = [1.0]
    monkeypatch.setattr(marker, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=lambda s: None))
    value = marker.MarkerLayer()
    yield value, now
    value.close()


def gaze(layer, x, y, phase="think", certain=False):
    layer.on_message({"type": "gaze", "x": x, "y": y, "phase": phase, "certain": certain})


def advance(layer, now, seconds):
    path = []
    for _ in range(round(seconds / FRAME)):
        now[0] += FRAME
        layer._tick()
        path.append((layer._pos.x(), layer._pos.y()))
    return path


def speeds(path):
    return [math.dist(a, b) / FRAME for a, b in zip(path, path[1:])]


def test_long_certain_move_is_a_glide_and_arrives_on_time(layer):
    widget, now = layer
    gaze(widget, 100, 300)
    advance(widget, now, 1)
    start = (widget._pos.x(), widget._pos.y())
    gaze(widget, 700, 300, "act", True)
    seconds = travel_s(600, True)
    path = [start, *advance(widget, now, seconds + 0.02)]
    assert 0.4 < seconds < 0.75
    assert math.dist(path[len(path) // 8], start) < 60  # leaves gently
    assert max(math.dist(a, b) for a, b in zip(path, path[1:])) < 25  # never jumps
    assert path[-1] == (700, 300)


def test_new_target_midway_keeps_speed(layer):
    widget, now = layer
    gaze(widget, 100, 100)
    gaze(widget, 700, 100)
    before = advance(widget, now, 0.4)
    gaze(widget, 500, 500, "act", True)
    after = advance(widget, now, 0.7)
    v = speeds(before[-6:] + after)
    assert v[2] > 300
    assert max(abs(a - b) for a, b in zip(v, v[1:])) < 160  # no stop-and-go
    assert after[-1] == (500, 500)


def test_returns_from_where_it_was_left(layer):
    widget, now = layer
    gaze(widget, 100, 100)
    gaze(widget, 300, 300, "act", True)
    advance(widget, now, 1)
    widget.on_message({"type": "confirm"})
    advance(widget, now, 0.5)
    assert not widget.isVisible() and not widget._timer.isActive()
    widget.on_message({"type": "step", "label": "Tıkla", "target": {"x": 600, "y": 300}, "ring": False})
    path = advance(widget, now, 0.05)
    assert math.dist(path[0], (300, 300)) < 5
    assert advance(widget, now, 1)[-1] == (600, 300)


def test_idles_without_repainting(layer):
    widget, now = layer
    assert not widget.isVisible() and not widget._timer.isActive()
    gaze(widget, 120, 120)
    advance(widget, now, 2)
    assert widget._timer.isActive()  # looking around: alive
    assert 0 < math.dist((widget._pos.x(), widget._pos.y()), (120, 120)) < 5
    gaze(widget, 200, 120, "act", True)
    advance(widget, now, 3)
    assert widget.isVisible() and not widget._timer.isActive()


def test_captions(layer):
    widget, now = layer
    gaze(widget, 120, 120)
    assert widget._caption == ("Bakıyor", "")
    gaze(widget, 200, 120, "act", True)
    assert widget._caption == ("Karar veriyor", "")
    widget.on_message({"type": "step", "label": "Tıkla · Chrome", "caption": "Tıklıyor", "detail": "Google\n Chrome",
                       "target": {"x": 200, "y": 120}, "ring": False})
    assert widget._caption == ("Tıklıyor", "Google Chrome")
    advance(widget, now, 2)
    assert abs(widget._pill_w[0] - widget._caption_width(widget._caption)) < 0.5
    widget.on_message({"type": "step", "label": "Tıkla · Chrome", "target": None})
    assert widget._caption == ("Tıkla", "Chrome")


def test_caption_stays_on_screen_at_the_edges(layer):
    widget, now = layer
    w, h = widget.width(), widget.height()
    gaze(widget, w - 5, h - 5)
    advance(widget, now, 1)
    rect = widget._pill_rect()
    assert rect.right() < w and rect.bottom() < h
    gaze(widget, 5, 5)
    advance(widget, now, 3)
    rect = widget._pill_rect()
    assert rect.left() > 0 and rect.top() > 0 and rect.left() > widget._pos.x()


@pytest.mark.parametrize("ending", [{"type": "gaze", "phase": "rest"},
                                    {"type": "state", "state": "duraklatildi"},
                                    {"type": "confirm"}])
def test_fades_out_and_paints_every_phase(layer, ending):
    widget, now = layer
    gaze(widget, 120, 120)
    advance(widget, now, 0.4)
    widget.on_message({"type": "ring", "x": 120, "y": 120, "label": "Tıkla"})
    assert widget._ripple == QPointF(120, 120)
    advance(widget, now, 0.1)
    assert not widget.grab().isNull()
    widget.on_message(ending)
    advance(widget, now, 0.1)
    assert 0 < widget._opacity < 1 and widget.isVisible()
    advance(widget, now, 0.5)
    assert not widget.isVisible() and not widget._timer.isActive()
