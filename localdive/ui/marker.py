"""Full-screen click-through layer that shows where the agent is acting."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QGuiApplication, QLinearGradient, QPainter, QPainterPath,
                           QPen, QPolygonF)
from PySide6.QtWidgets import QWidget

from . import winapi
from .. import protocol as P

HOLD_S = 1.5       # ring stays fully visible
FADE_S = 0.4       # then fades out
APPEAR_S = 0.35
RING_R = 32
CURSOR_FADE_S = 0.22


def _ease(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


def _glide(start, target, progress):
    """Quintic minimum-jerk motion with a small perpendicular arc."""
    t = min(1.0, max(0.0, progress))
    if t == 1:
        return QPointF(target)
    delta = target - start
    distance = math.hypot(delta.x(), delta.y())
    travel = t ** 3 * (10 + t * (-15 + 6 * t))
    bend = (t * (1 - t) * 4) ** 3 * min(0.055, 12 / max(1, distance))
    return start + delta * travel + QPointF(-delta.y(), delta.x()) * bend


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
        self._target = QPointF()
        self._phase = "rest"
        self._certain = False
        self._persistent = False
        self._move_at = self._move_s = 0.0
        self._opacity = 0.0
        self._last_tick = 0.0
        self._ring = None
        self._label = ""
        self._ring_at = 0.0
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self._hold = QTimer(self)
        self._hold.setSingleShot(True)
        self._hold.timeout.connect(self._animate)

    # -- protocol -------------------------------------------------------
    def on_message(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == P.GAZE:
            if msg["phase"] == "rest":
                self.rest()
            else:
                self._persistent = True
                self._aim(self._point(msg["x"], msg["y"]), msg["phase"], msg["certain"])
        elif (kind == P.CONFIRM or
              kind == P.STATE and msg.get("state") in {P.BOSTA, P.DINLIYOR, P.DURAKLATILDI, P.ONAY, P.GIZLI}):
            self.rest()
        elif kind == P.RING:
            self._show_ring(self._point(msg["x"], msg["y"]), msg.get("label", ""))
        elif kind == P.STEP:
            target = msg.get("target")
            if target and "x" in target and "y" in target:
                if msg.get("ring", True):
                    self.mark(target["x"], target["y"], msg.get("label", ""))
                else:
                    self._persistent = True
                    self._aim(self._point(target["x"], target["y"]), "act", True)
            elif self._persistent or not msg.get("ring", True):
                self._persistent = True
                self._aim(self._target, "act", True)

    def _point(self, x_px, y_px):
        screen = QGuiApplication.primaryScreen()
        self._dpr = screen.devicePixelRatio()
        if self.geometry() != screen.geometry():
            self.setGeometry(screen.geometry())
        return QPointF(x_px / self._dpr, y_px / self._dpr)

    def mark(self, x_px: float, y_px: float, label: str = "") -> None:
        """x_px / y_px are physical screen pixels (the model's screenshot space)."""
        point = self._point(x_px, y_px)
        self._aim(point, "act", True)
        self._show_ring(point, label)

    def _aim(self, point, phase, certain):
        if (self._phase, self._certain, self._target) == (phase, certain, point):
            return
        if not self.isVisible():
            self._pos = QPointF(point)
            self.show()
            self._prepare()
        self._from = QPointF(self._pos)
        self._target = QPointF(point)
        self._phase, self._certain = phase, certain
        distance = math.hypot((point - self._pos).x(), (point - self._pos).y())
        self._move_at = time.monotonic()
        self._move_s = (0.12 if certain else min(0.85, 0.38 + distance / 900)) if distance else 0.0
        self._animate()

    def _show_ring(self, point, label):
        if self._ring is not None:
            self.update(self._ring_region())
        self._ring = point
        self._label = label
        self._ring_at = time.monotonic()
        self.update(self._ring_region())
        self._animate()

    def rest(self):
        self._phase = "rest"
        self._persistent = False
        self._move_s = 0.0
        if self.isVisible():
            self._animate()

    def _animate(self):
        self._hold.stop()
        if not self._timer.isActive():
            self._last_tick = time.monotonic()
            self._timer.start()

    def _prepare(self) -> None:
        if QGuiApplication.platformName() == "offscreen":
            return
        hwnd = int(self.winId())
        winapi.set_click_through(hwnd, True)
        if self._exclude:
            winapi.exclude_from_capture(hwnd)

    # -- animation --------------------------------------------------------
    def _ring_region(self):
        return QRectF(self._ring.x() - 196, self._ring.y() - 42, 392, 126).toAlignedRect()

    @staticmethod
    def _cursor_region(point):
        return QRectF(point.x() - 3, point.y() - 3, 39, 42).toAlignedRect()

    def _tick(self) -> None:
        now = time.monotonic()
        dt = now - self._last_tick
        self._last_tick = now
        old_pos, old_alpha = self._pos, self._opacity
        elapsed = now - self._move_at
        moving = elapsed < self._move_s
        drifting = self._phase == "think" and not self._certain
        if self._phase != "rest":
            self._pos = _glide(self._from, self._target, elapsed / self._move_s if moving else 1.0)
            if drifting:
                blend = _ease(max(0, elapsed - self._move_s) / 0.75)
                self._pos += QPointF(2.4 * math.sin(elapsed * 2.1), 1.7 * math.sin(elapsed * 1.6)) * blend
        active = self._phase != "rest"
        self._opacity = min(1.0, max(0.0, self._opacity + (1 if active else -1) * dt / CURSOR_FADE_S))
        if self._opacity != old_alpha or self._pos != old_pos:
            self.update(self._cursor_region(old_pos))
            self.update(self._cursor_region(self._pos))
        ring_animating = False
        if self._ring is not None:
            ring_age = now - self._ring_at
            ring_animating = ring_age < APPEAR_S or ring_age >= HOLD_S or not active
            if ring_animating:
                self.update(self._ring_region())
            if ring_age >= HOLD_S + FADE_S or not (active or self._opacity):
                self._ring = None
                if not self._persistent:
                    self._phase = "rest"
        if self._phase == "rest" and not self._opacity:
            self._timer.stop()
            self._hold.stop()
            self.hide()
        elif not (moving or drifting or ring_animating or self._opacity < 1 or self._phase == "rest"):
            self._timer.stop()
            if self._ring is not None:
                # Wake for the fade without repainting throughout the hold.
                self._hold.start(max(1, math.ceil((HOLD_S - ring_age) * 1000)))

    def paintEvent(self, _event) -> None:
        if self._opacity <= 0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        if self._ring is not None:
            e = time.monotonic() - self._ring_at
            opacity = min(_ease(e / APPEAR_S), max(0, 1 - (e - HOLD_S) / FADE_S))
            p.setOpacity(min(self._opacity, opacity))
            self._paint_ring(p, e)
        p.setOpacity(self._opacity)
        self._cursor(p, self._pos)
        p.end()

    def _paint_ring(self, p, e):
        scale = 0.85 + 0.15 * _ease(e / APPEAR_S)
        c = self._ring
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
        if self._label:
            self._tag(p, QPointF(c.x(), c.y() + r + 24), self._label)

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

