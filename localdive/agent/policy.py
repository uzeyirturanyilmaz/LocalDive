"""Safety policy: decides whether an action may run, needs confirmation, or is blocked."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .actions import POINTER
from .types import Action

RISKY = re.compile(r"\b(gönder\w*|send|sil|delete|discard|çöp|trash|satın|buy|öde|pay|paylaş\w*|post|onayla|confirm)\b",
                   re.I)
OK_BUTTON = re.compile(r"^\s*(ok|tamam)\s*$", re.I)
OK_WORD = re.compile(r"(?<!\w)(ok|tamam|evet|yes)(?!\w)", re.I)
DIALOGISH = re.compile(r"(error|hata|dialog|uyar[ıi]|warning|message ?box|ileti kutusu)", re.I)
FORBIDDEN_HOTKEYS = {"ctrl+enter", "alt+s", "ctrl+shift+enter", "delete", "alt+f4"}


@dataclass
class PolicyContext:
    said_text: str = ""
    last_typed: str = ""
    foreground_is_dialog: bool = False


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


def check(action: Action, ctx: PolicyContext) -> Verdict:
    kind = action.kind
    if kind in POINTER and action.element is None:
        if action.x is None or action.y is None or not (0 <= action.x <= 1000 and 0 <= action.y <= 1000):
            return Verdict("block", "coordinates out of range")
    if kind == "hotkey":
        keys = "+".join(action.keys).lower().replace(" ", "")
        if keys in FORBIDDEN_HOTKEYS or ("win" in action.keys and len(action.keys) > 1):
            return Verdict("block", "forbidden hotkey")
        return Verdict("allow")
    target = action.target  # never `thought`: the model's reasoning mentions words like "send" harmlessly
    if kind in POINTER or kind == "type":
        if RISKY.search(target):
            return Verdict("confirm", target)
        # Live run: the model wrote "Tamam button on the error message", which the exact-match regex missed.
        if kind in POINTER and OK_WORD.search(target) and (ctx.foreground_is_dialog or DIALOGISH.search(target)):
            return Verdict("confirm", target)
    if kind == "type" and not text_was_said(action.text, ctx.said_text):
        return Verdict("confirm_text", action.text)
    return Verdict("allow")
