"""Direct keyboard input and UI Automation text verification."""
from __future__ import annotations

import time
from contextlib import contextmanager, nullcontext

from localdive.agent import executor

MEDIA_KEYS = dict(play_pause=0xB3, next=0xB0, previous=0xB1, volume_up=0xAF, volume_down=0xAE, mute=0xAD)


@contextmanager
def focused_control():
    import uiautomation as auto

    with auto.UIAutomationInitializerInThread():
        try:
            control = auto.GetFocusedControl()
        except Exception:
            control = None
        yield control, auto


def _pattern(control, pattern_id):
    try:
        return control.GetPattern(pattern_id)
    except Exception:
        return None


def media(action: str) -> None:
    key = MEDIA_KEYS[action]
    executor.key(key)
    executor.key(key, flags=executor.KEY_UP)


def unicode_input(text: str, stopped=lambda: False) -> None:
    # SendInput takes UTF-16 code units, including surrogate pairs for emoji.
    encoded = text.encode("utf-16-le")
    for offset in range(0, len(encoded), 2):
        if stopped():
            return
        unit = int.from_bytes(encoded[offset:offset + 2], "little")
        executor.key(scan=unit, flags=executor.KEY_UNICODE)
        executor.key(scan=unit, flags=executor.KEY_UNICODE | executor.KEY_UP)


def _replacement(old: str, text: str, pattern) -> str | None:
    if not old:
        return text
    if pattern is None:
        return None
    # TextPattern is read-only. Use its selection to preserve native insertion
    # semantics if ValuePattern can write the same document.
    try:
        selection, = pattern.GetSelection()
        document = pattern.DocumentRange
        before, after = document.Clone(), document.Clone()
        before.MoveEndpointByRange(1, selection, 0)  # End -> selection start
        after.MoveEndpointByRange(0, selection, 1)   # Start -> selection end
        prefix, suffix = before.GetText(), after.GetText()
        if prefix + selection.GetText() + suffix == old:
            return prefix + text + suffix
    except Exception:
        pass
    return None


def type_text(text: str, stopped, *, bound_document=None) -> tuple[bool, str, dict]:
    source = focused_control() if bound_document is None else nullcontext(bound_document)
    with source as (control, auto):
        value = _pattern(control, auto.PatternId.ValuePattern)
        document = _pattern(control, auto.PatternId.TextPattern)
        editable = control is None or control.ControlTypeName in ("EditControl", "DocumentControl")
        try:
            if control is not None and (control.IsPassword or not control.IsEnabled):
                return False, "Odaktaki alan yazı girişine uygun değil.", {}
            if value is not None and value.IsReadOnly:
                return False, "Odaktaki alan salt okunur.", {}
            if document is not None and value is None:
                if document.DocumentRange.GetAttributeValue(auto.TextAttributeId.IsReadOnlyAttribute) is True:
                    return False, "Odaktaki alan salt okunur.", {}
        except (AttributeError, OSError):
            pass
        if not editable and value is None:
            return False, "Odakta düzenlenebilir bir alan yok.", {}

        def read():
            try:
                if value is not None:
                    return value.Value
                if document is not None:
                    return document.DocumentRange.GetText()
            except Exception:
                pass
            return None

        old = read()
        if bound_document is not None and (value is None or old != ""):
            return False, "Boş test belgesi güvenli yazma için doğrulanamadı.", {}
        replacement = _replacement(old, text, document) if value is not None and old is not None else None
        wrote = False
        if stopped():
            return False, "Kullanıcı durdurdu", {}
        if replacement is not None:
            try:
                # Re-read even if the provider reports failure. A provider may
                # have applied the write before reporting an error.
                wrote = bool(value.SetValue(replacement, waitTime=0))
            except Exception:
                pass
            if not wrote:
                observed = read()
                wrote = observed == replacement
                if not wrote and observed is not None and observed != old:
                    return False, "Yazılan metin doğrulanamadı.", {"verified": False}
        if not wrote:
            if bound_document is not None:
                return False, "Test belgesine güvenli yazma başarısız.", {}
            unicode_input(text, stopped)
        if stopped():
            return False, "Kullanıcı durdurdu", {}

        def normalize(s):
            return s.replace("\r\n", "\n").replace("\r", "\n")

        readable = old is not None
        for _ in range(5):
            current = read()
            if current is not None:
                readable = True
                current = normalize(current)
                verified = (current == normalize(replacement) if wrote
                            else normalize(text) in current and (old is None or current != normalize(old)))
                if verified:
                    return True, "Metin doğrulandı.", {"verified": True}
            elif value is None and document is None:
                break
            if stopped():
                return False, "Kullanıcı durdurdu", {}
            time.sleep(0.05)
        if not readable:
            return True, "Metin yazıldı.", {"verified": False}
        return False, "Yazılan metin doğrulanamadı.", {"verified": False}
