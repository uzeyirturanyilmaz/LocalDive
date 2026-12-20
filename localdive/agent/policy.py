"""Safety policy: decides whether an action may run, needs confirmation, or is blocked."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .actions import POINTER
from .types import Action

if TYPE_CHECKING:
    from .uia import Element
    from .world import WindowInfo

RISKY = re.compile(r"\b(gönder\w*|send|sil|delete|discard|çöp|trash|satın|buy|öde|pay|paylaş\w*|post|onayla|confirm|"
                   r"hesap\s+oluştur\w*|create\s+(?:an\s+)?account|sign\s*up|kaydol\w*|kayıt\s+ol\w*)\b", re.I)
OK_BUTTON = re.compile(r"^\s*(ok|tamam)\s*$", re.I)
OK_WORD = re.compile(r"(?<!\w)(ok|tamam|evet|yes)(?!\w)", re.I)
DIALOGISH = re.compile(r"(error|hata|dialog|uyar[ıi]|warning|message ?box|ileti kutusu)", re.I)
FORBIDDEN_HOTKEYS = {"ctrl+enter", "alt+s", "ctrl+shift+enter", "delete", "alt+f4"}
CLOSE = re.compile(r"(?:(?:titlebar|window|pencereyi)?(?:close|kapat)(?:button|düğmesi|butonu)?|"
                   r"(?:close|kapat)(?:window|pencere))(?:altf4)?")
OTHER_CAPTION = re.compile(r"(?:titlebar)?(?:minimi[sz]e|maximi[sz]e|restore(?:down)?|"
                           r"simge(?:durumuna|ye)?küçült|ekranıkapla|geriyükle|öncekiboyut)(?:button)?")
EDIT_TARGET = re.compile(r"\b(editor|textbox|text box|text field|input|compose|document|edit|search|address bar|"
                         r"metin|mesaj|yazı|düzenleyici|arama|adres)\b", re.I)
TYPING_INTENT = re.compile(r"\b(type|typing|enter text|paste|yaz\w*|metin gir\w*)\b", re.I)
APPS = {
    "notepad": "notepad.exe", "not defteri": "notepad.exe", "chrome": "chrome.exe",
    "google": "chrome.exe", "youtube": "chrome.exe", "gmail": "chrome.exe",
    "spotify": "spotify.exe", "word": "winword.exe", "excel": "excel.exe",
    "explorer": "explorer.exe", "dosya gezgini": "explorer.exe",
}
APP_NAMES = re.compile(r"\b(not defteri(?:ne|ni|nde|nden|nin)?|dosya gezgini(?:ne|ni|nde|nden|nin)?|"
                       r"notepad|chrome|google|youtube|gmail|spotify|word|excel|explorer)\b")
KNOWN_PROCESSES = set(APPS.values()) | {"claude.exe", "localdive.exe"}
CLOSE_LABEL = "Pencereyi kapat: "


@dataclass
class PolicyContext:
    said_text: str = ""
    last_typed: str = ""
    foreground_is_dialog: bool = False
    hit: Element | None = None
    foreground: WindowInfo | None = None
    point: tuple[int, int] | None = None
    point_window: WindowInfo | None = None
    subgoal: str = ""
    typing_click: bool = False


@dataclass
class Verdict:
    kind: str  # allow | block | confirm | confirm_text
    reason: str = ""


def _norm(s: str) -> list[str]:
    return re.sub(r"[^\w.@ ]+", " ", s.casefold()).split()


def text_was_said(text: str, said: str) -> bool:
    v = " ".join(_norm(text))
    if not v:
        return True
    said_words = _norm(said)
    if v in " ".join(said_words):
        return True
    m = re.fullmatch(r"(?:https?://)?(?:www\.)?([a-z0-9-]+)\.(com|org|net|com\.tr)/?", text.strip().casefold())
    return bool(m) and any(w.startswith(m.group(1)) for w in said_words)


def _close_window(ctx: PolicyContext) -> str | None:
    hit = ctx.hit
    window = (hit.window if hit else None) or ctx.point_window
    if hit:
        tokens = [re.sub(r"[^\w]+", "", s.casefold()).replace("_", "") for s in (hit.name, hit.automation_id)]
        if any(CLOSE.fullmatch(s) for s in tokens):
            return window.title if window and window.title else (
                ctx.foreground.title if ctx.foreground else "Başlıksız pencere")
        if any(OTHER_CAPTION.fullmatch(s) for s in tokens):
            return None
    if ctx.point is not None and window and not window.minimized:
        x, y = ctx.point
        l, t, r, b = window.rect
        if max(l, r - 150) <= x < r and t <= y < min(t + 45, b):
            return window.title or "Başlıksız pencere"
    return None


def _wrong_app(action: Action, ctx: PolicyContext) -> str | None:
    edit_click = action.kind in POINTER and (
        ctx.typing_click or (ctx.hit and ctx.hit.control_type in ("Edit", "EditControl", "Document"))
        or EDIT_TARGET.search(action.target) or TYPING_INTENT.search(action.thought))
    if action.kind != "type" and not edit_click:
        return None
    for source in (action.target, action.thought, ctx.subgoal):
        match = APP_NAMES.search(" ".join(source.lower().replace("i\u0307", "i").split()))
        if match:
            alias = match[0]
            app = next(name for name in APPS if alias.startswith(name))
            break
    else:
        return None
    target_window = (ctx.hit.window if ctx.hit else None) or ctx.point_window
    for window in (ctx.foreground, target_window):
        if window:
            process = window.process.casefold()
            localdive = window.title.casefold() in ("localdive", "localdive tepsi")
            if localdive or (process in KNOWN_PROCESSES and process != APPS[app]):
                return (f"Ön plandaki pencere '{window.title}' ({window.process}); "
                        f"'{app}' değil. Önce doğru pencereyi aç.")
    return None


def check(action: Action, ctx: PolicyContext) -> Verdict:
    kind = action.kind
    if kind in POINTER and action.element is None:
        if action.x is None or action.y is None or not (0 <= action.x <= 1000 and 0 <= action.y <= 1000):
            return Verdict("block", "coordinates out of range")
    if kind == "hotkey":
        keys = "+".join(action.keys).lower().replace(" ", "")
        if (keys in FORBIDDEN_HOTKEYS or {"alt", "f4"}.issubset(keys.split("+"))
                or ("win" in action.keys and len(action.keys) > 1)):
            return Verdict("block", "forbidden hotkey")
        return Verdict("allow")
    target = action.target  # never `thought`: the model's reasoning mentions words like "send" harmlessly
    if kind in POINTER or kind == "type":
        mismatch = _wrong_app(action, ctx)
        if mismatch:
            return Verdict("block", mismatch)
        close = _close_window(ctx)
        if close is not None:
            return Verdict("confirm", CLOSE_LABEL + close)
        if RISKY.search(target):
            return Verdict("confirm", target)
        # Live run: the model wrote "Tamam button on the error message", which the exact-match regex missed.
        if kind in POINTER and OK_WORD.search(target) and (ctx.foreground_is_dialog or DIALOGISH.search(target)):
            return Verdict("confirm", target)
    if kind == "type" and not text_was_said(action.text, ctx.said_text):
        return Verdict("confirm_text", action.text)
    return Verdict("allow")
