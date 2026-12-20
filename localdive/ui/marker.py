"""Full-screen click-through layer that shows where the agent is acting."""
from __future__ import annotations

import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QGuiApplication, QLinearGradient, QPainter, QPainterPath,
                           QPen, QPolygonF)
from PySide6.QtWidgets import QWidget

from . import winapi

HOLD_S = 1.5       # ring stays fully visible
FADE_S = 0.4       # then fades out
APPEAR_S = 0.35
RING_R = 32


def _ease(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


class MarkerLayer(QWidget):
    def __init__(self, exclude: bool = True):
        super().__init__()
        self._exclude = exclude
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                            | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        screen = QGuiApplication.primaryScreen()
        self.setGeometry(screen.geometry())
        self._dpr = screen.devicePixelRatio()
        self._pos = QPointF()
        self._from = QPointF()
        self._label = ""
        self._t0 = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    # -- protocol -------------------------------------------------------
    def on_message(self, msg: dict) -> None:
        if msg.get("type") != "step":
            return
        t = msg.get("target")
        if t and "x" in t and "y" in t:
            self.mark(float(t["x"]), float(t["y"]), str(msg.get("label") or ""))

    def mark(self, x_px: float, y_px: float, label: str = "") -> None:
        """x_px / y_px are physical screen pixels (the model's screenshot space)."""
        screen = QGuiApplication.primaryScreen()
        self._dpr = screen.devicePixelRatio()
        new = QPointF(x_px / self._dpr, y_px / self._dpr)
        was_visible = self.isVisible() and self._alpha() > 0
        self._from = QPointF(self._pos) if was_visible else new + QPointF(70, 60)
        self._pos = new
        self._label = label
        self._t0 = time.monotonic()
        self.setGeometry(screen.geometry())
        if not self.isVisible():
            self.show()
            self._prepare()
        self._timer.start()
        self.update()

    def _prepare(self) -> None:
        hwnd = int(self.winId())
        winapi.set_click_through(hwnd, True)
        if self._exclude:
            winapi.exclude_from_capture(hwnd)

    # -- animation --------------------------------------------------------
    def _elapsed(self) -> float:
        return time.monotonic() - self._t0

    def _alpha(self) -> float:
        e = self._elapsed()
        if e < APPEAR_S:
            return _ease(e / APPEAR_S)
        if e < HOLD_S:
            return 1.0
        return max(0.0, 1 - (e - HOLD_S) / FADE_S)

    def _tick(self) -> None:
        if self._elapsed() >= HOLD_S + FADE_S:
            self._timer.stop()
            self.hide()
            return
        self.update()

    def paintEvent(self, _event) -> None:
        a = self._alpha()
        if a <= 0:
            return
        e = self._elapsed()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        p.setOpacity(a)
        scale = 0.85 + 0.15 * _ease(e / APPEAR_S)
        c = self._pos
        r = RING_R * scale
        # glow, white ring, teal ring (box-shadow stack of the design), tinted centre
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(0x10, 0xDF, 0xB8, 0x34), 6))
        p.drawEllipse(c, r + 5, r + 5)
        p.setPen(QPen(QColor("white"), 2))
        p.drawEllipse(c, r + 1, r + 1)
        p.setPen(QPen(QColor(0x00, 0xB9, 0x9A), 3))
        p.setBrush(QColor(0x22, 0xFF, 0xCB, 0x16))
        p.drawEllipse(c, r - 1.5, r - 1.5)
        # ghost cursor glides into place
        k = _ease(e / 0.45)
        tip = self._from + (c + QPointF(11, 10) - self._from) * k
        self._cursor(p, tip)
        if self._label:
            self._tag(p, QPointF(c.x(), c.y() + r + 24), self._label)
        p.end()

    @staticmethod
    def _cursor(p: QPainter, tip: QPointF) -> None:
        s = 1.15
        def poly(pts, ox=0.0, oy=0.0):
            return QPolygonF([QPointF(tip.x() + (x - 3 + ox) * s, tip.y() + (y - 3 + oy) * s) for x, y in pts])
        p.setPen(QPen(QColor("white"), 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(QColor(0x13, 0x23, 0x2D))
        p.drawPolygon(poly([(3, 3), (29, 16), (17, 19), (13, 32)]))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0x46, 0xFB, 0xD2))
        p.drawPolygon(poly([(7, 8), (22, 15), (14, 17), (13, 24)]))

    @staticmethod
    def _tag(p: QPainter, center: QPointF, text: str) -> None:
        font = QFont("Segoe UI", 10)
        font.setWeight(QFont.DemiBold)
        p.setFont(font)
        fm = QFontMetricsF(font)
        label = fm.elidedText(text, Qt.ElideRight, 360)
        w = fm.horizontalAdvance(label) + 24
        h = fm.height() + 14
        rect = QRectF(center.x() - w / 2, center.y() - h / 2, w, h)
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0, QColor(0x20, 0x27, 0x32, 0xF7))
        grad.setColorAt(1, QColor(0x10, 0x15, 0x1D, 0xF7))
        path = QPainterPath()
        path.addRoundedRect(rect, 9, 9)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 50))
        p.drawRoundedRect(rect.translated(0, 3), 9, 9)
        p.setBrush(grad)
        p.drawPath(path)
        p.setPen(QPen(QColor(255, 255, 255, 38), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(rect.adjusted(.5, .5, -.5, -.5), 9, 9)
        p.setPen(QColor(0x73, 0xFF, 0xDD))
        p.drawText(rect, Qt.AlignCenter, label)

