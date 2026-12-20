"""UI Automation helpers: numbered elements of the foreground window, dialog detection."""
from __future__ import annotations

import ctypes
import time
from collections import deque
from ctypes import wintypes
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import screen

if TYPE_CHECKING:
    from .world import WindowInfo

INTERACTIVE = {
    "ButtonControl", "EditControl", "HyperlinkControl", "MenuItemControl", "TabItemControl", "CheckBoxControl",
    "RadioButtonControl", "ComboBoxControl", "ListItemControl", "TreeItemControl", "SplitButtonControl",
    "ToolBarControl", "MenuBarControl", "DataItemControl",
}


@dataclass
class Element:
    id: int
    name: str
    control_type: str
    rect: tuple[int, int, int, int]  # left, top, right, bottom in screen pixels
    automation_id: str = ""
    window: WindowInfo | None = None

    @property
    def center(self) -> tuple[int, int]:
        return (self.rect[0] + self.rect[2]) // 2, (self.rect[1] + self.rect[3]) // 2


def element_at(x: int, y: int) -> Element | None:
    """Resolve a screen pixel with UI Automation's ElementFromPoint."""
    from .world import window_at_point

    try:
        import uiautomation as auto

        screen.dpi_aware()
        with auto.UIAutomationInitializerInThread():
            c = auto.ControlFromPoint(x, y)
            if c is None:
                return None
            r = c.BoundingRectangle
            return Element(0, (c.Name or "").strip(), c.ControlTypeName.removesuffix("Control"),
                           (r.left, r.top, r.right, r.bottom), c.AutomationId or "", window_at_point(x, y))
    except Exception:
        return None


def focused_elements(limit: int = 80, budget_s: float = 1.2) -> list[Element]:
    """Visible, named, interactive elements of the foreground window (breadth-first). Call from a thread
    that initialised COM (World does) or the main thread."""
    import uiautomation as auto

    screen.dpi_aware()
    sw, sh = screen.size()
    out: list[Element] = []
    try:
        root = auto.GetForegroundControl()
    except Exception:
        return out
    if root is None:
        return out
    deadline = time.monotonic() + budget_s
    queue = deque([(root, 0)])
    while queue and len(out) < limit and time.monotonic() < deadline:
        c, depth = queue.popleft()
        try:
            children = c.GetChildren() if depth < 12 else []
        except Exception:
            children = []
        for ch in children:
            try:
                if ch.IsOffscreen:
                    continue
                ctype = ch.ControlTypeName
                name = (ch.Name or "").strip()
                r = ch.BoundingRectangle
                l, t, rr, b = r.left, r.top, r.right, r.bottom
                if ctype in INTERACTIVE and name and rr - l > 2 and b - t > 2 and rr > 0 and b > 0 \
                        and l < sw and t < sh:
                    out.append(Element(len(out) + 1, name[:80], ctype.replace("Control", ""), (l, t, rr, b)))
                    if len(out) >= limit:
                        break
                queue.append((ch, depth + 1))
            except Exception:
                continue
    return out


def _class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    ctypes.windll.user32.GetClassNameW(wintypes.HWND(hwnd), buf, 256)
    return buf.value


def is_dialog_foreground() -> bool:
    """True when the foreground window is a system/modal dialog (#32770 or an owned dialog-frame popup)."""
    u = ctypes.windll.user32
    u.GetForegroundWindow.restype = wintypes.HWND
    h = u.GetForegroundWindow()
    if not h:
        return False
    if _class_name(h) == "#32770":
        return True
    GW_OWNER, GWL_EXSTYLE, WS_EX_DLGMODALFRAME = 4, -20, 0x1
    owner = u.GetWindow(h, GW_OWNER)
    ex = u.GetWindowLongW(h, GWL_EXSTYLE)
    return bool(owner) and bool(ex & WS_EX_DLGMODALFRAME)
