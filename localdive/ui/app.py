"""LocalDive UI process: overlay island, marker layer, tray icon + flyout."""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtNetwork import QAbstractSocket
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineWidgets import QWebEngineView  # must be imported before QApplication
from PySide6.QtWebSockets import QWebSocket
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import winapi
from .marker import MarkerLayer
from .. import protocol as P

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]

STATES = ["bosta", "dinliyor", "dusunuyor", "uyguluyor", "onay", "duraklatildi", "gizli"]
NAMES = ["Boşta", "Dinliyor", "Düşünüyor", "Uyguluyor", "Onay bekliyor", "Duraklatıldı", "Boşta", "Konuşuyor"]
TONES = ["#8e8e93", "#0a84ff", "#0a84ff", "#0a84ff", "#ff9f0a", "#ff9f0a", "#8e8e93", "#0a84ff"]

OVERLAY_W, OVERLAY_H = 560, 760
FLY_W, FLY_H = 424, 720
HOVER_REVEAL_S = 0.6  # rest the pointer this long on the hidden island's place to bring it back


def make_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        QGuiApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
        app = QApplication(sys.argv[:1])
    return app


# --------------------------------------------------------------------------- web panels

class Bridge(QObject):
    """Exposed to the page as `bridge`; the page calls bridge.send(jsonString)."""
    received = Signal(str)

    @Slot(str)
    def send(self, text: str) -> None:
        self.received.emit(text)


class WebPanel(QWebEngineView):
    """Transparent web view that talks JSON with its page (LD.apply / LD.send)."""
    message = Signal(dict)

    def __init__(self, html: Path):
        super().__init__()
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet("background:transparent")
        self.page().setBackgroundColor(QColor(0, 0, 0, 0))
        self._bridge = Bridge(self)
        self._channel = QWebChannel(self.page())
        self._channel.registerObject("bridge", self._bridge)
        self.page().setWebChannel(self._channel)
        self._bridge.received.connect(self._raw)
        self._ready = False
        self._queue: list[str] = []
        self.loadFinished.connect(self._loaded)
        self.load(QUrl.fromLocalFile(str(html)))

    def _raw(self, text: str) -> None:
        try:
            msg = json.loads(text)
        except ValueError:
            return
        if isinstance(msg, dict):
            self.message.emit(msg)

    def _loaded(self, ok: bool) -> None:
        self._ready = ok
        queue, self._queue = self._queue, []
        for js in queue:
            self.page().runJavaScript(js)

    def run_js(self, js: str) -> None:
        if self._ready:
            self.page().runJavaScript(js)
        else:
            self._queue.append(js)

    def post(self, msg: dict) -> None:
        self.run_js("LD.apply(%s)" % json.dumps(msg))


class OverlayWindow(WebPanel):
    """Top-center island. Click-through everywhere except the island's box."""

    def __init__(self, exclude: bool = True):
        super().__init__(HERE / "overlay" / "index.html")
        self._exclude = exclude
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("LocalDive")
        self._island = QRectF()
        self._asleep = False
        self._through = None
        self._hover = False
        self._hover_since = None
        self.place()
        self._hit = QTimer(self)
        self._hit.setInterval(20)
        self._hit.timeout.connect(self._hit_test)

    def place(self) -> None:
        g = QGuiApplication.primaryScreen().geometry()
        w = min(OVERLAY_W, g.width())
        self.setGeometry(g.x() + (g.width() - w) // 2, g.y(), w, min(OVERLAY_H, g.height()))

    def show_overlay(self) -> None:
        self.show()
        hwnd = int(self.winId())
        if self._exclude:
            winapi.exclude_from_capture(hwnd)
        self._apply_through(True)
        self._hit.start()

    def set_island_rect(self, x: float, y: float, w: float, h: float, asleep: bool) -> None:
        # While hidden keep the last visible box: that is where hovering reveals it. The same goes for the
        # slide in and out (y < 0): following it took the box away from the resting pointer and flickered.
        if not asleep and y >= 0:
            self._island = QRectF(x, y, w, h)
        self._asleep = asleep

    def _apply_through(self, on: bool) -> None:
        if self._through != on:
            self._through = on
            winapi.set_click_through(int(self.winId()), on)

    def _track_hover(self, pos: QPointF) -> None:
        zone = QRectF(self._island)
        zone.setTop(0)  # include the gap up to the screen edge
        if self._island.isEmpty() or not zone.contains(pos):
            self._hover_since = None
            hover = False
        else:
            now = time.monotonic()
            if self._hover_since is None:
                self._hover_since = now
            hover = not self._asleep or now - self._hover_since >= HOVER_REVEAL_S
        if hover != self._hover:
            self._hover = hover
            self.post({"type": "ui_hover", "on": hover})

    def _hit_test(self) -> None:
        pos = QPointF(self.mapFromGlobal(QCursor.pos()))
        self._track_hover(pos)
        if self._asleep or self._island.isEmpty():
            self._apply_through(True)
            return
        inside = self._island.adjusted(-2, -2, 2, 2).contains(pos)
        if not inside and self._through is False and QGuiApplication.mouseButtons() != Qt.NoButton:
            return  # keep an ongoing press/drag inside the island
        self._apply_through(not inside)


class TrayFlyout(WebPanel):
    def __init__(self, exclude: bool = True):
        super().__init__(HERE / "tray" / "index.html")
        self._exclude = exclude
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setWindowTitle("LocalDive tepsi")
        self.resize(FLY_W, FLY_H)
        self._hidden_at = 0.0

    def toggle(self, anchor=None) -> None:
        if self.isVisible():
            self.hide()
            return
        if time.monotonic() - self._hidden_at < 0.25:
            return  # the click that closed it by focus loss must not reopen it
        self.show_flyout(anchor)

    def show_flyout(self, anchor=None) -> None:
        screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry()
        w, h = min(FLY_W, avail.width()), min(FLY_H, avail.height())
        x = avail.right() - w + 1
        if anchor is not None and not anchor.isEmpty():
            x = max(avail.left(), min(anchor.center().x() - w // 2, avail.right() - w + 1))
        self.setGeometry(x, avail.bottom() - h + 1, w, h)
        self.show()
        self.raise_()
        self.activateWindow()
        hwnd = int(self.winId())
        if self._exclude:
            winapi.exclude_from_capture(hwnd)
        self.run_js("LD.open && LD.open()")

    def event(self, e):
        if e.type() == e.Type.WindowDeactivate and self.isVisible():
            self.hide()
        return super().event(e)

    def hideEvent(self, e):
        self._hidden_at = time.monotonic()
        self.run_js("LD.close && LD.close()")
        super().hideEvent(e)


# --------------------------------------------------------------------------- tray icons

def draw_state_icon(state: int, size: int = 64, angle: float = 0.0) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 64, size / 64)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#000000"))
    p.drawRoundedRect(QRectF(2, 2, 60, 60), 17, 17)
    tone = QColor(TONES[state])
    pen = QPen(tone, 5.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    if state in (0, 6):          # idle: microphone
        p.drawRoundedRect(QRectF(25, 12, 14, 24), 7, 7)
        path = QPainterPath()
        path.moveTo(17, 31)
        path.arcTo(QRectF(17, 20, 30, 24), 180, 180)
        p.drawPath(path)
        p.drawLine(32, 44, 32, 52)
    elif state == 1:             # listening: level bars
        for i, h in enumerate((10, 22, 34, 20, 12)):
            x = 14 + i * 9
            p.drawLine(x, 32 - h / 2, x, 32 + h / 2)
    elif state == 2:             # thinking: reload arc
        p.drawArc(QRectF(15, 15, 34, 34), 40 * 16, 270 * 16)
        p.setBrush(tone)
        p.setPen(Qt.NoPen)
        p.drawPolygon([QPointF(44, 8), QPointF(52, 22), QPointF(37, 22)])
    elif state == 3:             # acting: dashed ring + centre dot (rotates)
        p.translate(32, 32)
        p.rotate(angle)
        p.drawArc(QRectF(-18, -18, 36, 36), 0, 235 * 16)
        p.drawArc(QRectF(-18, -18, 36, 36), 250 * 16, 70 * 16)
        p.setPen(Qt.NoPen)
        p.setBrush(tone)
        p.drawEllipse(QPointF(0, 0), 6, 6)
    elif state == 4:             # confirm: clock
        p.drawEllipse(QPointF(32, 32), 19, 19)
        p.drawLine(32, 20, 32, 32)
        p.drawLine(32, 32, 41, 37)
    elif state == 5:             # paused
        p.drawLine(23, 16, 23, 48)
        p.drawLine(41, 16, 41, 48)
    p.end()
    return pm


class TrayController(QObject):
    def __init__(self, hub: "Hub"):
        super().__init__(hub)
        self.hub = hub
        self.state = 0
        self.angle = 0.0
        self.icon = QSystemTrayIcon(self)
        self.menu = QMenu()
        self.menu.addAction("Çıkış", hub.quit)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self._activated)
        self._cache = {}
        self._spin = QTimer(self)
        self._spin.setInterval(80)
        self._spin.timeout.connect(self._rotate)
        self.set_state(0)
        self.icon.show()

    def _activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.hub.flyout.toggle(self.icon.geometry())

    def _rotate(self) -> None:
        self.angle = (self.angle + 14) % 360
        self.icon.setIcon(QIcon(draw_state_icon(3, 64, self.angle)))

    def icon_for(self, state: int) -> QIcon:
        if state not in self._cache:
            self._cache[state] = QIcon(draw_state_icon(state))
        return self._cache[state]

    def set_state(self, state: int) -> None:
        self.state = state
        if state == 3:
            self._spin.start()
            self._rotate()
        else:
            self._spin.stop()
            self.icon.setIcon(self.icon_for(state))
        self.icon.setToolTip("LocalDive · " + NAMES[state])

    def on_message(self, msg: dict) -> None:
        if msg.get("type") == "state" and msg.get("state") in STATES:
            self.set_state(STATES.index(msg["state"]))
        elif msg.get("type") == P.GAZE and self.state == 2:
            label = {"think": "Bakıyor", "act": "Karar veriyor"}.get(msg["phase"], NAMES[self.state])
            self.icon.setToolTip("LocalDive · " + label)
        elif msg.get("type") == P.STEP and self.state == 3:
            self.icon.setToolTip("LocalDive · " + (msg.get("label") or NAMES[self.state]))


# --------------------------------------------------------------------------- hub

class Hub(QObject):
    """Owns the windows and the WebSocket link; routes messages both ways."""

    def __init__(self, demo: bool = False, exclude: bool = True, port: int = 8765,
                 idle_hide_s: int = 10, auto_mini_s: int = 4):
        super().__init__()
        self.demo = demo
        self.url = f"ws://127.0.0.1:{port}"
        self.connected = True  # assumed until the first attempt fails
        self.sent: list[dict] = []
        self.overlay = OverlayWindow(exclude)
        self.flyout = TrayFlyout(exclude)
        self.marker = MarkerLayer(exclude)
        self._gaze_phase = None
        self.tray = TrayController(self)
        for panel in (self.overlay, self.flyout):
            panel.message.connect(self.on_panel)
        self.overlay.post({"type": "ui_config", "idle_hide_s": idle_hide_s, "auto_mini_s": auto_mini_s})
        self.sock = None
        if not demo:
            self.retry = QTimer(self)
            self.retry.setSingleShot(True)
            self.retry.setInterval(2000)
            self.retry.timeout.connect(self._try)
            self.sock = QWebSocket()
            self.sock.connected.connect(self._on_connected)
            self.sock.disconnected.connect(self._lost)
            self.sock.errorOccurred.connect(lambda *_: self._lost())
            self.sock.textMessageReceived.connect(self._on_text)
            self._try()
        else:
            self.from_service({"type": "ui_conn", "connected": True})
        self.overlay.show_overlay()

    # service -> UI
    def from_service(self, msg: dict) -> None:
        self.marker.on_message(msg)
        if msg.get("type") == P.RING:
            return
        if msg.get("type") == P.STATE:
            self._gaze_phase = None
        if msg.get("type") == P.GAZE:
            phase = msg["phase"]
            if phase == self._gaze_phase:
                return
            self._gaze_phase = phase
            msg = {"type": P.GAZE, "phase": phase}
        self.overlay.post(msg)
        self.flyout.post(msg)
        self.tray.on_message(msg)

    def _on_text(self, text: str) -> None:
        try:
            msg = json.loads(text)
        except ValueError:
            return
        if isinstance(msg, dict):
            self.from_service(msg)

    # UI -> service
    def to_service(self, msg: dict) -> None:
        self.sent.append(msg)
        if self.sock is not None and self.sock.state() == QAbstractSocket.ConnectedState:
            self.sock.sendTextMessage(json.dumps(msg, ensure_ascii=False))

    def on_panel(self, msg: dict) -> None:
        t = msg.get("type", "")
        if t == "ui_rect":
            self.overlay.set_island_rect(msg["x"], msg["y"], msg["w"], msg["h"], bool(msg.get("asleep")))
        elif t == "ui_startup_get":
            self.flyout.post({"type": "ui_startup", "enabled": winapi.startup_enabled()})
        elif t == "ui_startup_set":
            winapi.set_startup(bool(msg.get("enabled")), ROOT)
            self.flyout.post({"type": "ui_startup", "enabled": winapi.startup_enabled()})
        elif t == "ui_exit":
            self.quit()
        elif not t.startswith("ui_"):
            self.to_service(msg)

    # connection
    def _try(self) -> None:
        if self.sock.state() != QAbstractSocket.UnconnectedState:
            self.sock.abort()
        self.sock.open(QUrl(self.url))

    def _on_connected(self) -> None:
        self.connected = True
        self.from_service({"type": "ui_conn", "connected": True})

    def _lost(self) -> None:
        if self.connected:
            self.connected = False
            self.from_service({"type": "ui_conn", "connected": False})
            self.from_service({"type": "state", "state": "bosta"})
        if not self.retry.isActive():
            self.retry.start()

    def quit(self) -> None:
        self.tray.icon.hide()
        for w in (self.flyout, self.marker, self.overlay):
            w.close()
        QApplication.quit()


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m localdive.ui")
    ap.add_argument("--demo", action="store_true", help="cycle through all states without the service")
    ap.add_argument("--no-exclude", action="store_true", help="debug: keep windows visible to screen capture")
    ap.add_argument("--shots", metavar="DIR", help="demo: save review screenshots into DIR and exit")
    args = ap.parse_args(argv)
    app = make_app()
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("LocalDive")
    port, idle, mini = 8765, 10, 4
    try:
        from ..config import load_settings
        s = load_settings()
        port, idle, mini = s.ws_port, s.idle_hide_s, s.auto_mini_s
    except Exception:
        pass
    hub = Hub(demo=args.demo, exclude=not args.no_exclude, port=port, idle_hide_s=idle, auto_mini_s=mini)
    if args.demo:
        from .demo import Demo
        hub.demo_runner = Demo(hub, shots=Path(args.shots) if args.shots else None)
        hub.demo_runner.start()
    return app.exec()
