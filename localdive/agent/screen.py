"""Primary-monitor capture (DPI-aware) and screen-change detection."""
from __future__ import annotations

import ctypes

import mss
import numpy as np
from PIL import Image

_dpi_done = False


def dpi_aware() -> None:
    global _dpi_done
    if _dpi_done:
        return
    _dpi_done = True
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            pass


dpi_aware()


def size() -> tuple[int, int]:
    dpi_aware()
    u = ctypes.windll.user32
    return u.GetSystemMetrics(0), u.GetSystemMetrics(1)


def capture() -> Image.Image:
    dpi_aware()
    with getattr(mss, "MSS", None) and mss.MSS() or mss.mss() as sct:
        shot = sct.grab(sct.monitors[1])
        return Image.frombytes("RGB", shot.size, shot.rgb)


def _thumb(img: Image.Image) -> Image.Image:
    return img.convert("L").resize((96, 54))


def diff(a: Image.Image, b: Image.Image) -> float:
    ta, tb = _thumb(a), _thumb(b)
    return float(np.abs(np.asarray(ta, dtype=np.int16) - np.asarray(tb, dtype=np.int16)).mean())


def touched(a: Image.Image, b: Image.Image, pixels: int = 12) -> bool:
    """True when anything visible changed, however small (a renamed file, a ticked box). `changed` averages the
    whole screen and misses those; a blinking caret stays under the limit."""
    if a is b:
        return False
    ga, gb = (np.asarray(i.convert("L").resize((960, 540), Image.Resampling.BOX), dtype=np.int16) for i in (a, b))
    return int((np.abs(ga - gb) > 24).sum()) >= pixels


def changed(a: Image.Image, b: Image.Image, threshold: float = 2.0) -> bool:
    return diff(a, b) > threshold
