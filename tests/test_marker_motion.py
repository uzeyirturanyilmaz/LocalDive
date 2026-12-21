from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QPointF

from localdive.ui import marker
from tests.test_ui_bridge import _app


@pytest.fixture
def layer(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = _app()
    assert app.platformName() == "offscreen"
    now = [1.0]
    monkeypatch.setattr(marker, "time", SimpleNamespace(monotonic=lambda: now[0]))
    value = marker.MarkerLayer()
    yield value, now
    value.close()


def gaze(layer, x, y, phase="think", certain=False):
    layer.on_message({"type": "gaze", "x": x, "y": y, "phase": phase, "certain": certain})


def advance(layer, now, frames):
    positions = []
    for _ in range(frames):
        now[0] += 1 / 60
        layer._tick()
        positions.append(QPointF(layer._pos))
    return positions


def test_cursor_drifts_then_converges_without_overshoot_and_idles(layer):
    widget, now = layer
    assert not widget.isVisible() and not widget._timer.isActive()
    gaze(widget, 20, 40)
    gaze(widget, 450, 40)
    path = advance(widget, now, 120)
    assert path[12].y() != 40
    assert min(p.x() for p in path) >= 20
    assert max(p.x() for p in path) <= 452.5
    assert 0 < (path[-1] - QPointF(450, 40)).manhattanLength() < 5
    assert widget._timer.isActive()
    gaze(widget, 500, 40, "act", True)
    path = advance(widget, now, 20)
    assert max(p.x() for p in path) <= 502
    assert path[-1] == QPointF(500, 40)
    assert widget.isVisible() and not widget._timer.isActive() and not widget._hold.isActive()
    assert advance(widget, now, 120)[-1] == QPointF(500, 40)


@pytest.mark.parametrize("ending", [{"type": "gaze", "phase": "rest"},
                                    {"type": "state", "state": "duraklatildi"},
                                    {"type": "confirm"}])
def test_cursor_fades_and_cancels_animations_when_hidden(layer, ending):
    widget, now = layer
    gaze(widget, 120, 120)
    advance(widget, now, 20)
    assert widget._ring is None
    widget.on_message({"type": "ring", "x": 120, "y": 120, "label": "Tıkla"})
    assert widget._ring == QPointF(120, 120)
    widget.on_message(ending)
    advance(widget, now, 4)
    assert 0 < widget._opacity < 1 and widget.isVisible()
    advance(widget, now, 20)
    assert not widget.isVisible() and not widget._timer.isActive() and not widget._hold.isActive()
