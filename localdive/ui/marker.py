"""Full-screen click-through layer with the agent's own cursor and a caption that says what it is doing."""
from __future__ import annotations

import math
import threading
import time

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from . import winapi
from .. import protocol as P
from ..motion import travel_s

FADE_S = 0.28
RIPPLE_S = 0.62
PRESS_S = 0.34
SWAP_S = 0.26          # old caption out, new caption in
PILL_H = 32.0
PILL_GAP = QPointF(20, 25)
PILL_MAX = 380.0
MARGIN = 26            # room for shadows and tilt in the repaint box
BLUE = QColor(0x0A, 0x84, 0xFF)
FONT = "Segoe UI Variable Text"
LOOKING, DECIDING = "Bakıyor", "Karar veriyor"


def _ease(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


def _spring(value, velocity, target, dt, response, damping=1.0):
    """One damped spring step (Apple's response/damping terms); small substeps keep it stable at any frame rate."""
    k = (2 * math.pi / response) ** 2
    c = 4 * math.pi * damping / response
    steps = max(1, math.ceil(dt * 480))
    h = dt / steps
    for _ in range(steps):
        velocity += (k * (target - value) - c * velocity) * h
        value += velocity * h
    return value, velocity


class Glide:
    """Moves to a target in a set time. A new target keeps the present speed and acceleration, so nothing jumps."""

    def __init__(self):
        self.jump(0.0, 0.0, 0.0)

    def jump(self, x, y, now):
        self.start, self.seconds = now, 0.0
        self.target = (x, y)
        self._axes = ((x,), (y,))
        self._bend = (0.0, 0.0)

    def to(self, x, y, now, seconds):
        state = self._state(now)
        px, py = state[0][0], state[1][0]
        t = max(1e-3, seconds)
        self._axes = tuple(self._quintic(*axis, end, t) for axis, end in zip(state, (x, y)))
        dx, dy = x - px, y - py
        distance = math.hypot(dx, dy)
        amount = min(0.06, 26 / max(1.0, distance)) if distance > 60 else 0.0
        self._bend = (-dy * amount, dx * amount)  # a hand does not move along a ruler
        self.start, self.seconds, self.target = now, t, (x, y)

    @staticmethod
    def _quintic(p, v, a, end, t):
        d = end - p
        return (p, v, a / 2,
                (20 * d - 12 * v * t - 3 * a * t * t) / (2 * t ** 3),
                (-30 * d + 16 * v * t + 3 * a * t * t) / (2 * t ** 4),
                (12 * d - 6 * v * t - a * t * t) / (2 * t ** 5))

    def moving(self, now):
        return now - self.start < self.seconds

    def at(self, now):
        e = now - self.start
        if e >= self.seconds:
            return self.target
        e = max(0.0, e)
        u = e / self.seconds
        arc = (4 * u * (1 - u)) ** 3
        return tuple(sum(c * e ** i for i, c in enumerate(axis)) + bend * arc
                     for axis, bend in zip(self._axes, self._bend))

    def _state(self, now):
        """(position, speed, acceleration) for both axes."""
        if not self.moving(now):
            return tuple((p, 0.0, 0.0) for p in self.target)
        h = 1e-3
        before, here, after = self.at(now - h), self.at(now), self.at(now + h)
        if now - self.start < h:
            before = tuple(2 * p - q for p, q in zip(here, after))
        return tuple((p, (n - b) / (2 * h), (n - 2 * p + b) / (h * h)) for b, p, n in zip(before, here, after))


class FrameClock(QObject):
    """Ticks once per screen refresh (60, 120, 165 Hz ...) while something moves; silent otherwise."""
    timeout = Signal()
    _beat = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._active = False
        self._waiting = False
        self._wake = threading.Event()
        self._closed = False
        self._thread = None
        self._timer = None
        if QGuiApplication.platformName() == "offscreen" or not winapi.can_wait_for_frame():
            self._timer = QTimer(self)
            self._timer.setTimerType(Qt.PreciseTimer)
            self._timer.setInterval(8)
            self._timer.timeout.connect(self.timeout)
        else:
            self._beat.connect(self._on_beat, Qt.QueuedConnection)

    def isActive(self):
        return self._active

    def start(self):
        self._active = True
        if self._timer is not None:
            self._timer.start()
            return
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name="frame-clock")
            self._thread.start()
        self._wake.set()

    def stop(self):
        self._active = False
        self._wake.clear()
        if self._timer is not None:
            self._timer.stop()

    def close(self):
        self.stop()
        self._closed = True
        self._wake.set()
        if self._thread is not None:
            self._thread.join(1)
            self._thread = None

    def _run(self):
        while True:
            self._wake.wait()
            if self._closed:
                return
            if not winapi.wait_for_frame():
                time.sleep(0.008)
            if not self._waiting and not self._closed:  # a busy UI skips frames instead of queueing them
                self._waiting = True
                self._beat.emit()

    def _on_beat(self):
        self._waiting = False
        if self._active:
            self.timeout.emit()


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
        self._glide = Glide()
        self._pos = QPointF()
        self._phase = "rest"
        self._opacity = 0.0
        self._last_tick = 0.0
        self._settled_at = 0.0
        self._tilt = [0.0, 0.0]
        self._pill = [[0.0, 0.0], [0.0, 0.0]]   # x, y: value and speed
        self._pill_w = [PILL_H, 0.0]
        self._side = [1.0, 0.0]                 # 1 right of the cursor, 0 left of it
        self._lift = [1.0, 0.0]                 # 1 below the cursor, 0 above it
        self._caption = ("", "")
        self._old_caption = ("", "")
        self._caption_at = -math.inf
        self._widths = {}
        self._press_at = -math.inf
        self._ripple = None
        self._sprite = None
        self._title_font = QFont(FONT)
        self._title_font.setPixelSize(13)
        self._title_font.setWeight(QFont.DemiBold)
        self._detail_font = QFont(FONT)
        self._detail_font.setPixelSize(13)
        self._timer = FrameClock(self)
        self._timer.timeout.connect(self._tick)

    # -- protocol -------------------------------------------------------
    def on_message(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == P.GAZE:
            if msg["phase"] == "rest":
                self.rest()
            else:
                thinking = msg["phase"] == "think"
                self._say(msg.get("caption") or (LOOKING if thinking else DECIDING), msg.get("detail", ""))
                self._aim(self._point(msg["x"], msg["y"]), msg["phase"], msg["certain"])
        elif (kind == P.CONFIRM or
              kind == P.STATE and msg.get("state") in {P.BOSTA, P.DINLIYOR, P.DURAKLATILDI, P.ONAY, P.GIZLI}):
            self.rest()
        elif kind == P.RING:
            self._click(self._point(msg["x"], msg["y"]))
        elif kind == P.STEP:
            target = msg.get("target")
            if msg.get("caption"):
                self._say(msg["caption"], msg.get("detail", ""))
            elif msg.get("label"):
                title, _, detail = msg["label"].partition(" · ")
                self._say(title, detail)
            if target and "x" in target and "y" in target:
                self._aim(self._point(target["x"], target["y"]), "act", True)
            elif self._phase != "rest":
                self._aim(QPointF(*self._glide.target), "act", True)

    def _point(self, x_px, y_px):
        """Physical screen pixels (the model's screenshot space) to this window's units."""
        screen = QGuiApplication.primaryScreen()
        if self._dpr != screen.devicePixelRatio():
            self._dpr, self._sprite = screen.devicePixelRatio(), None
        if self.geometry() != screen.geometry():
            self.setGeometry(screen.geometry())
        return QPointF(x_px / self._dpr, y_px / self._dpr)

    def _aim(self, point, phase, certain):
        now = time.monotonic()
        appearing = not self.isVisible()
        if appearing:
            if phase == "think" or self._pos.isNull():
                self._glide.jump(point.x(), point.y(), now)
                self._pos = QPointF(point)
            else:  # back after a question: start where it was left
                self._glide.jump(self._pos.x(), self._pos.y(), now)
            self.show()
            self._prepare()
            self._place_pill()
        x, y = self._pos.x(), self._pos.y()
        if self._phase == phase == "think" and self._glide.target == (point.x(), point.y()):
            return
        distance = math.hypot(point.x() - x, point.y() - y)
        self._phase = phase
        if self._glide.target != (point.x(), point.y()) or distance > 0.01:
            if not self._glide.moving(now):
                self._glide.jump(x, y, now)  # include the small idle drift
            self._glide.to(point.x(), point.y(), now, travel_s(distance * self._dpr, certain))
        self._settled_at = self._glide.start + self._glide.seconds
        self._animate()

    def _say(self, title, detail=""):
        caption = (title, " ".join(str(detail or "").split()))
        if caption == self._caption:
            return
        self._old_caption = self._caption if self.isVisible() else ("", "")
        self._caption, self._caption_at = caption, time.monotonic()
        if not self.isVisible():
            self._pill_w = [self._caption_width(caption), 0.0]
        self._animate()

    def _click(self, point):
        self._press_at = time.monotonic()
        self._ripple = QPointF(point)
        self._animate()

    def rest(self):
        self._phase = "rest"
        if self.isVisible():
            self._animate()

    def _animate(self):
        if self.isVisible() and not self._timer.isActive():
            self._last_tick = time.monotonic()
            self._timer.start()

    def _prepare(self) -> None:
        if QGuiApplication.platformName() == "offscreen":
            return
        hwnd = int(self.winId())
        winapi.set_click_through(hwnd, True)
        if self._exclude:
            winapi.exclude_from_capture(hwnd)

    def closeEvent(self, event):
        self._timer.close()
        super().closeEvent(event)

    # -- animation --------------------------------------------------------
    def _caption_width(self, caption):
        if caption in self._widths:
            return self._widths[caption]
        title, detail = caption
        width = QFontMetricsF(self._title_font).horizontalAdvance(title) + 26
        if title == LOOKING:
            width += 24  # breathing dots
        if detail:
            width += 7 + QFontMetricsF(self._detail_font).horizontalAdvance(detail)
        if len(self._widths) > 50:
            self._widths.clear()
        self._widths[caption] = min(PILL_MAX, math.ceil(width))
        return self._widths[caption]

    def _pill_goal(self):
        """Beside the cursor, on the side where there is room."""
        right = self._pos.x() + PILL_GAP.x() + self._caption_width(self._caption) + 14 <= self.width()
        below = self._pos.y() + PILL_GAP.y() + PILL_H + 14 <= self.height()
        return float(right), float(below)

    def _pill_anchor(self):
        side, lift = self._side[0], self._lift[0]
        w = self._pill_w[0]
        return (self._pos.x() + side * PILL_GAP.x() - (1 - side) * (w + 8),
                self._pos.y() + lift * PILL_GAP.y() - (1 - lift) * (PILL_H + 8))

    def _place_pill(self):
        side, lift = self._pill_goal()
        self._side, self._lift = [side, 0.0], [lift, 0.0]
        self._pill = [[v, 0.0] for v in self._pill_anchor()]

    def _pill_rect(self):
        return QRectF(self._pill[0][0], self._pill[1][0], self._pill_w[0], PILL_H)

    def _dirty(self):
        box = QRectF(self._pos.x(), self._pos.y(), 34, 36).united(self._pill_rect())
        box = box.adjusted(-MARGIN, -MARGIN, MARGIN, MARGIN)
        if self._ripple is not None:
            box = box.united(QRectF(self._ripple.x() - 50, self._ripple.y() - 50, 100, 100))
        return box.toAlignedRect()

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.05, max(0.0, now - self._last_tick))
        self._last_tick = now
        before, old_x = self._dirty(), self._pos.x()
        active = self._phase != "rest"
        gliding = self._glide.moving(now)
        x, y = self._glide.at(now)
        looking = self._phase == "think"
        if looking and not gliding:
            age = now - self._settled_at
            blend = _ease(age / 1.2)
            x += 2.6 * math.sin(age * 1.7) * blend
            y += 1.9 * math.sin(age * 1.25) * blend
        if active or gliding:
            self._pos = QPointF(x, y)
        self._opacity = min(1.0, max(0.0, self._opacity + (dt if active else -dt) / FADE_S))

        speed = (self._pos.x() - old_x) / dt if dt else 0.0
        self._tilt = list(_spring(*self._tilt, max(-9.0, min(9.0, speed / 190)), dt, 0.34))
        side, lift = self._pill_goal()
        self._side = list(_spring(*self._side, side, dt, 0.42))
        self._lift = list(_spring(*self._lift, lift, dt, 0.42))
        width = self._caption_width(self._caption)
        self._pill_w = list(_spring(*self._pill_w, width, dt, 0.36, 0.86))
        anchor = self._pill_anchor()
        self._pill = [list(_spring(*axis, goal, dt, 0.19)) for axis, goal in zip(self._pill, anchor)]

        if self._ripple is not None and now - self._press_at >= RIPPLE_S:
            self._ripple = None
        self.update(before)
        self.update(self._dirty())
        if not active and not self._opacity:
            self._timer.stop()
            self._ripple = None
            self.hide()
            return
        settled = (active and not gliding and not looking and self._opacity == 1 and self._ripple is None
                   and now - self._caption_at > SWAP_S
                   and abs(self._tilt[0]) < 0.05 and abs(self._pill_w[0] - width) < 0.2 and abs(self._pill_w[1]) < 1
                   and all(abs(v[0] - g) < 0.1 and abs(v[1]) < 1 for v, g in zip(self._pill, anchor)))
        if settled:
            self._timer.stop()

    # -- painting -----------------------------------------------------------
    def paintEvent(self, _event) -> None:
        if self._opacity <= 0:
            return
        now = time.monotonic()
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing | QPainter.SmoothPixmapTransform)
        shown = _ease(self._opacity)
        if self._ripple is not None:
            self._paint_ripple(p, self._ripple, (now - self._press_at) / RIPPLE_S, shown)
        self._paint_pill(p, now, shown)
        press = max(0.0, 1 - (now - self._press_at) / PRESS_S)
        scale = (0.6 + 0.4 * shown) * (1 - 0.2 * math.sin(math.pi * press ** 1.6))
        if self._sprite is None:
            self._sprite = self._draw_pointer(self._dpr)
        p.setOpacity(shown)
        p.translate(self._pos)
        p.rotate(self._tilt[0])
        p.scale(scale, scale)
        p.drawPixmap(QPointF(-16, -16), self._sprite)
        p.end()

    @staticmethod
    def _paint_ripple(p, point, t, shown):
        t = max(0.0, min(1.0, t))
        p.save()
        p.translate(point)
        r = 6 + 30 * _ease(t)
        fade = (1 - t) ** 1.6 * shown
        fill, edge = QColor(BLUE), QColor(BLUE)
        fill.setAlphaF(0.22 * fade)
        edge.setAlphaF(0.75 * fade)
        p.setBrush(fill)
        p.setPen(QPen(edge, 2.4 * (1 - t) + 0.6))
        p.drawEllipse(QPointF(), r, r)
        p.restore()

    @staticmethod
    def _draw_pointer(dpr) -> QPixmap:
        """The arrow with its soft shadow, tip at (16, 16)."""
        pm = QPixmap(math.ceil(64 * dpr), math.ceil(68 * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        arrow = QPainterPath(QPointF(3, 3))
        for x, y in ((24, 11.2), (14.6, 14.9), (10.9, 24.4)):
            arrow.lineTo(x, y)
        arrow.closeSubpath()
        def draw(colour, width, dx=0.0, dy=0.0):
            p.setPen(QPen(colour, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(colour)
            p.drawPath(arrow.translated(15 + dx, 15 + dy))
        for i in range(9):  # stacked faint layers read as one soft shadow
            draw(QColor(0, 0, 0, 9), 5 + i * 1.7, 0, 3)
        draw(QColor("white"), 6.4)
        draw(BLUE, 2.6)
        p.end()
        return pm

    def _paint_pill(self, p, now, shown):
        rect = self._pill_rect()
        if rect.width() < 2 or not self._caption[0]:
            return
        p.save()
        p.setOpacity(shown)
        p.translate(rect.center())
        p.scale(0.86 + 0.14 * shown, 0.86 + 0.14 * shown)
        p.translate(-rect.center())
        r = PILL_H / 2
        p.setPen(Qt.NoPen)
        for i in range(6):
            grow = i * 1.6
            p.setBrush(QColor(0, 0, 0, 10))
            p.drawRoundedRect(rect.adjusted(-grow, 3 - grow, grow, 3 + grow), r + grow, r + grow)
        p.setBrush(QColor(10, 10, 12, 240))
        p.drawRoundedRect(rect, r, r)
        p.setPen(QPen(QColor(255, 255, 255, 34), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(rect.adjusted(.5, .5, -.5, -.5), r - .5, r - .5)
        clip = QPainterPath()
        clip.addRoundedRect(rect.adjusted(6, 0, -6, 0), r - 6, r - 6)
        p.setClipPath(clip)
        t = (now - self._caption_at) / SWAP_S
        if t < 0.6 and self._old_caption[0]:
            gone = _ease(t / 0.6)
            self._paint_caption(p, rect, self._old_caption, shown * (1 - gone), -7 * gone, now)
        come = _ease((t - 0.25) / 0.75) if self._old_caption[0] else 1.0
        self._paint_caption(p, rect, self._caption, shown * come, 7 * (1 - come), now)
        p.restore()

    def _paint_caption(self, p, rect, caption, opacity, dy, now):
        if opacity <= 0:
            return
        title, detail = caption
        p.setOpacity(opacity)
        x, box = rect.left() + 13, rect.translated(0, dy - 0.5)
        metrics = QFontMetricsF(self._title_font)
        width = metrics.horizontalAdvance(title)
        p.setFont(self._title_font)
        p.setPen(QColor("white"))
        p.drawText(QRectF(x, box.top(), width + 4, box.height()), Qt.AlignVCenter | Qt.AlignLeft, title)
        x += width
        if title == LOOKING:
            p.setPen(Qt.NoPen)
            for i in range(3):
                wave = 0.5 + 0.5 * math.sin(now * 5.2 - i * 0.95)
                p.setBrush(QColor(255, 255, 255, round(70 + 185 * wave)))
                p.drawEllipse(QPointF(x + 9 + i * 7, box.center().y() + 1.5 - 1.6 * wave), 1.9, 1.9)
            x += 24
        if detail:
            room = max(0.0, PILL_MAX - 26 - (x + 7 - rect.left() - 13))
            text = QFontMetricsF(self._detail_font).elidedText(detail, Qt.ElideRight, room)
            p.setFont(self._detail_font)
            p.setPen(QColor(255, 255, 255, 160))
            p.drawText(QRectF(x + 7, box.top(), room + 4, box.height()), Qt.AlignVCenter | Qt.AlignLeft, text)
