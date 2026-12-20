"""`python -m localdive.ui --demo`: plays a scripted conversation without the service."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QApplication

SENTENCE = "Masaüstündeki Raporlar klasörünü aç, son PDF’yi Ayşe’ye e-postayla gönder.".split()
PLAN = ["Raporlar klasörünü aç", "PDF’leri tarihe göre sırala", "En son PDF’yi seç",
        "Dosyayı Ayşe’ye yazılan e-postaya ekle", "E-postayı gönder"]


def timeline():
    """Yield delayed service messages, screenshot cues and simulated UI interactions."""
    st = lambda s: {"type": "state", "state": s}
    yield 300, {"type": "status", "model": "Qwen3-VL 8B", "latency_ms": 820, "gpu_used_mb": 9626, "gpu_total_mb": 12288}
    yield 200, st("bosta")
    yield 900, ("shot", "01-bosta")
    yield 900, st("dinliyor")
    yield 300, {"type": "transcript", "text": "", "final": False}
    for i in range(1, len(SENTENCE) + 1):
        yield 420, {"type": "transcript", "text": " ".join(SENTENCE[:i]), "final": i == len(SENTENCE)}
        if i == 5:
            yield 100, ("shot", "02-dinliyor")
    yield 700, ("shot", "02b-dinliyor-tam")
    yield 300, st("dusunuyor")
    yield 200, {"type": "intent", "intent": "task", "label": "Görev: Raporu gönder"}
    yield 900, ("shot", "03-dusunuyor")
    yield 300, {"type": "plan", "steps": PLAN, "current": 0}
    yield 200, st("uyguluyor")
    yield 200, {"type": "step", "index": 2, "label": "Kasım 2026 Raporu.pdf dosyasına tıkla",
                "target": {"x": 1130, "y": 610}}
    yield 100, {"type": "plan", "steps": PLAN, "current": 2}
    yield 100, ("click",)
    yield 600, ("shot", "04-uyguluyor-genis")
    yield 600, ("shot", "05-marker")
    yield 4600, ("shot", "06-uyguluyor-mini")
    yield 300, st("onay")
    yield 100, {"type": "confirm", "id": "c1", "kind": "action", "label": "“Gönder” düğmesine tıklayayım mı?",
                "text": None, "timeout_s": 8}
    yield 900, ("shot", "07-onay")
    yield 5000, {"type": "step", "index": 4, "label": "“Gönder” düğmesine tıkla", "target": {"x": 900, "y": 500}}
    yield 100, st("uyguluyor")
    yield 500, st("onay")
    yield 100, {"type": "confirm", "id": "c2", "kind": "text", "label": "Bu metni yazayım mı?",
                "text": "Merhaba Ayşe,\nKasım ayı raporunu ekte bulabilirsin.", "timeout_s": 8}
    yield 900, ("shot", "08-onay-metin")
    yield 800, st("duraklatildi")
    yield 900, ("shot", "09-duraklatildi")
    yield 600, st("uyguluyor")
    yield 300, {"type": "queued", "text": "Spotify’da Billie Eilish ara"}
    yield 900, ("shot", "10-sirada")
    yield 500, {"type": "error", "message": "Model yeniden başlatılıyor"}
    yield 700, st("bosta")
    yield 700, ("shot", "11-hata")
    yield 800, ("tray", True)
    yield 900, ("shot", "12-tepsi")
    yield 700, ("tray", False)
    yield 300, st("gizli")
    yield 900, ("shot", "13-gizli")
    yield 500, st("dinliyor")
    yield 150, ("shot", "14-uyanma-ara")
    yield 900, {"type": "transcript", "text": "Beni duyuyor musun?", "final": True}
    yield 800, ("shot", "15-uyanma")
    yield 300, st("dusunuyor")
    yield 200, {"type": "intent", "intent": "chat", "label": "Sohbet"}
    yield 500, {"type": "reply", "text": "Evet, seni duyuyorum. Bir soru sorabilir ya da birlikte yapacağımız bir işi söyleyebilirsin.", "lang": "tr"}
    yield 900, ("shot", "16-yanit-yazisi")
    yield 300, ("click",)
    yield 900, ("shot", "17-yanit")
    yield 2400, st("bosta")


class Demo(QObject):
    def __init__(self, hub, shots: Path | None = None):
        super().__init__(hub)
        self.hub = hub
        self.shots = shots
        self._it = None

    def start(self) -> None:
        if self.shots:
            self.shots.mkdir(parents=True, exist_ok=True)
        self._it = timeline()
        self._next()

    def _next(self) -> None:
        try:
            wait, action = next(self._it)
        except StopIteration:
            if self.shots:
                self.hub.quit()
                return
            self._it = timeline()  # loop forever in interactive mode
            wait, action = next(self._it)
        QTimer.singleShot(wait, lambda a=action: self._run(a))

    def _run(self, action) -> None:
        if isinstance(action, dict):
            self.hub.from_service(action)
        elif action[0] == "click":
            self.hub.overlay.run_js("document.getElementById('status').click()")
        elif action[0] == "shot":
            if self.shots:
                self._shot(action[1])
        elif action[0] == "tray":
            if action[1]:
                self.hub.flyout.show_flyout()
            else:
                self.hub.flyout.hide()
        self._next()

    def _shot(self, name: str) -> None:
        import mss
        from PIL import Image
        with mss.mss() as sct:
            mon = sct.monitors[1]
            raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        w, h = img.size
        if name.startswith("12"):
            img.crop((w - 760, h - 760, w, h)).save(self.shots / f"{name}.png")
        elif name.startswith("05"):
            img.save(self.shots / f"{name}.png")
        else:
            img.crop((w // 2 - 330, 0, w // 2 + 330, 520)).save(self.shots / f"{name}.png")
