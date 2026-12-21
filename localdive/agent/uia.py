"""UI Automation helpers: numbered elements of the foreground window, dialog detection."""
from __future__ import annotations

import ctypes
import re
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
AD_LABEL = re.compile(r"^(?:sponsorlu|reklam|ad|sponsored)(?:\s*[·•:].*|\s*)$", re.I)
ACTIONABLE = {"ButtonControl", "SplitButtonControl", "MenuItemControl", "HyperlinkControl", "EditControl"}


@dataclass
class Element:
    id: int
    name: str
    control_type: str
    rect: tuple[int, int, int, int]  # left, top, right, bottom in screen pixels
    automation_id: str = ""
    window: WindowInfo | None = None
    ad: bool = False
    parent_texts: tuple[str, ...] = ()
    in_document: bool = False

    @property
    def center(self) -> tuple[int, int]:
        return (self.rect[0] + self.rect[2]) // 2, (self.rect[1] + self.rect[3]) // 2


def _name(control) -> str:
    return (control.Name or "").strip()


def _rect(control) -> tuple[int, int, int, int]:
    r = control.BoundingRectangle
    return r.left, r.top, r.right, r.bottom


def _ad_labels(control, name: str) -> tuple[str, ...]:
    if AD_LABEL.fullmatch(name):
        return (name,)
    # The marker is often a sibling of the clickable link, underneath a card group.
    if control.ControlTypeName not in {"GroupControl", "PaneControl", "ListItemControl", "CustomControl"}:
        return ()
    return tuple(label for child in control.GetChildren()[:12]
                 if not child.IsOffscreen and AD_LABEL.fullmatch(label := _name(child)))


def in_document(control) -> bool:
    for _ in range(16):
        if control is None or control.ControlTypeName == "WindowControl":
            break
        if control.ControlTypeName == "DocumentControl":
            return True
        control = control.GetParentControl()
    return False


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
            parents = []
            parent = c
            for _ in range(8):
                parent = parent.GetParentControl()
                if parent is None or parent.ControlTypeName in {"DocumentControl", "WindowControl"}:
                    break
                parents.append(parent)
            labels = tuple(label for node in (c, *parents) for label in _ad_labels(node, _name(node)))
            parent_texts = tuple(dict.fromkeys((*filter(None, map(_name, parents)), *labels)))
            named = c
            if not _name(c):
                descendants = [c]
                for depth in range(3):
                    parent = parents[depth] if depth < len(parents) else None
                    children = []
                    for node in descendants[:8]:
                        for child in node.GetChildren()[:12]:
                            l, t, r, b = _rect(child)
                            if not child.IsOffscreen and l <= x < r and t <= y < b:
                                children.append(child)
                    found = next((child for child in children if _name(child)), None)
                    if found is not None or (parent is not None and _name(parent)):
                        named = found if found is not None else parent
                        break
                    descendants = children
                else:
                    named = next((p for p in parents[3:] if _name(p)), c)
            if named.ControlTypeName not in INTERACTIVE:
                named = next((p for p in parents if p.ControlTypeName in ACTIONABLE and _name(p)), named)
            return Element(0, _name(named), named.ControlTypeName.removesuffix("Control"),
                           _rect(named), named.AutomationId or "", window_at_point(x, y),
                           bool(labels or _ad_labels(named, _name(named))), parent_texts,
                           in_document(c) if named.ControlTypeName == "EditControl" else False)
    except Exception:
        return None


def focused_elements(limit: int = 80, budget_s: float = 1.2) -> list[Element]:
    """Visible, named, interactive elements, with the page document first. Call from a thread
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
    chrome = []
    documents = []
    queue = deque([(root, 0, False)])
    chrome_children = deque()
    discovery_deadline = min(deadline, time.monotonic() + budget_s * 0.4)
    while queue and time.monotonic() < discovery_deadline and not documents:
        c, depth, ad = queue.popleft()
        try:
            if c.IsOffscreen:
                continue
            ctype = c.ControlTypeName
            if ctype == "DocumentControl":
                documents.append((c, 0, False))
                continue
            name = _name(c)
            ad = ad or bool(_ad_labels(c, name))
            if len(chrome) < limit:
                _append_visible(chrome, c, name, ad, sw, sh)
            if depth < 16:
                pending = chrome_children if ctype in {"ToolBarControl", "MenuBarControl", "TabControl"} else queue
                pending.extend((child, depth + 1, ad) for child in c.GetChildren())
        except Exception:
            continue
    page_first = bool(documents)
    queue.extend(chrome_children)
    while (documents or queue) and time.monotonic() < deadline:
        in_page = bool(documents)
        if len(out) + (0 if in_page else len(chrome)) >= limit:
            break
        pending = documents if in_page else queue
        c, depth, ad = pending.pop() if in_page else pending.popleft()
        try:
            if c.IsOffscreen or (page_first and not in_page and c.ControlTypeName == "DocumentControl"):
                continue
            name = _name(c)
            ad = ad or bool(_ad_labels(c, name))
            _append_visible(out if in_page else chrome, c, name, ad, sw, sh)
            if depth < 32:
                children = c.GetChildren()
                pending.extend((child, depth + 1, ad) for child in (reversed(children) if in_page else children))
        except Exception:
            continue
    out = (out + chrome)[:limit]
    for i, element in enumerate(out, 1):
        element.id = i
    return out


def _append_visible(out, control, name, ad, sw, sh):
    ctype = control.ControlTypeName
    if ctype in INTERACTIVE and name:
        l, t, r, b = _rect(control)
        if r - l > 2 and b - t > 2 and r > 0 and b > 0 and l < sw and t < sh:
            out.append(Element(0, name, ctype.removesuffix("Control"), (l, t, r, b),
                               control.AutomationId or "", ad=ad))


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
