import sys
import time

import pytest

pytestmark = pytest.mark.desktop

mss = pytest.importorskip("mss")
pytest.importorskip("PySide6")
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from localdive.ui import winapi  # noqa: E402


def _red_pixels(exclude: bool) -> int:
    app = QApplication.instance()
    if app is None:
        QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
        app = QApplication(sys.argv[:1])
    if app.platformName() == "offscreen":
        pytest.skip("needs the real desktop")
    w = QWidget()
    w.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
    w.setStyleSheet("background:#ff0000")
    w.setGeometry(300, 300, 300, 80)
    w.show()
    if exclude:
        assert winapi.exclude_from_capture(int(w.winId()))
    end = time.time() + 0.8
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)
    dpr = w.devicePixelRatio()
    region = {"left": int(300 * dpr) + 10, "top": int(300 * dpr) + 10,
              "width": int(280 * dpr), "height": int(60 * dpr)}
    with mss.mss() as sct:
        shot = sct.grab(region)
    w.close()
    app.processEvents()
    px = shot.rgb
    return sum(1 for i in range(0, len(px), 3) if px[i] > 200 and px[i + 1] < 50 and px[i + 2] < 50)


def test_capture_exclusion():
    # control: without exclusion the red window is visible to the capture
    assert _red_pixels(exclude=False) > 1000
    assert _red_pixels(exclude=True) == 0
