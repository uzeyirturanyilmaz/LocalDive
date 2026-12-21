"""Policy-checked direct Windows tools shared by routing and vision."""
from __future__ import annotations

import math
import os
import re
import time
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

from localdive.agent import executor, policy, uia
from localdive.agent.types import Action
from localdive.agent.world import World, list_windows

from . import apps, keyboard


@dataclass
class ToolResult:
    ok: bool
    message: str
    data: dict = field(default_factory=dict)


@dataclass
class ToolContext:
    said_text: str
    world: World | None
    confirm: Callable[[str, str], bool]
    _stopped = staticmethod(lambda: False)
    _execute = staticmethod(executor.do)
    _is_dialog = staticmethod(uia.is_dialog_foreground)
    _subgoal = ""


def _spec(tool_name, description, required=(), **properties):
    return {"name": tool_name, "description": description, "args": {
        "type": "object", "properties": properties, "required": list(required), "additionalProperties": False,
    }}


_STRING = {"type": "string"}
TOOL_SPECS: list[dict] = [
    _spec("open_app", "Open an installed app or focus its existing window.", ("name",),
          name=_STRING, new={"type": "boolean", "default": False}),
    _spec("focus_window", "Focus an open window by title.", ("title",), title=_STRING),
    _spec("open_url", "Open an HTTP or HTTPS site.", ("url",), url=_STRING),
    _spec("web_search", "Search Google, YouTube, or Spotify (opens the Spotify app's search results).",
          ("query",), query=_STRING,
          site={"type": "string", "enum": ["google", "youtube", "spotify"], "default": "google"}),
    _spec("media", "play_pause pauses or resumes CURRENT playback (müziği durdur, devam ettir, stop the music); next/previous skip tracks; volume_up/volume_down change system volume; mute mutes/unmutes the whole computer sound, not for stopping music. Cannot start a specific song.", ("action",),
          action={"type": "string", "enum": list(keyboard.MEDIA_KEYS)}),
    _spec("type_text", "Enter text into the focused editable field.", ("text",), text=_STRING),
    _spec("press", "Press a key or a combination.", ("keys",),
          keys={"type": "array", "items": _STRING, "minItems": 1}),
    _spec("wait_for_window", "Wait for a window title to appear.", ("title_contains",),
          title_contains=_STRING, timeout_s={"type": "number", "minimum": 0, "default": 5}),
]

_SCHEMAS = {spec["name"]: spec["args"] for spec in TOOL_SPECS}
_MEDIA_LABELS = dict(play_pause="Oynat / Duraklat", next="Sonraki", previous="Önceki",
                     volume_up="Sesi artır", volume_down="Sesi azalt", mute="Sesi kapat / aç")
_KEY_ALIASES = {"control": "ctrl", "return": "enter", "escape": "esc"}
_MODIFIER_ORDER = {"ctrl": 0, "alt": 1, "shift": 2, "win": 3}
STOPPED = "Kullanıcı durdurdu"
DECLINED_MESSAGE = "Onay verilmedi."
FOCUS_FAILED = "Pencere öne getirilemedi."


def tool_label(name: str, args: dict) -> str:
    if name == "web_search":
        site = {"youtube": "YouTube", "spotify": "Spotify"}.get(args.get("site"), "Google")
        return f"Ara: {site} — {args.get('query', '')}"
    if name == "press":
        keys = args.get("keys")
        return "Kısayol: " + "+".join(map(str, keys)) if isinstance(keys, list) else "Kısayol"
    if name == "media":
        action = args.get("action")
        return _MEDIA_LABELS.get(action, "Medya") if isinstance(action, str) else "Medya"
    labels = {"open_app": ("Aç", "name"), "focus_window": ("Öne getir", "title"), "open_url": ("Aç", "url"),
              "type_text": ("Yaz", "text"), "wait_for_window": ("Pencereyi bekle", "title_contains")}
    label, key = labels.get(name, ("Araç", ""))
    return f"{label}: {args[key]}" if key in args else label


def search_url(query: str, site: str = "google") -> str:
    if site == "spotify":
        # Spotify search URIs use a percent-encoded query; %20 preserves spaces.
        return "spotify:search:" + quote(query, safe="")
    base, param = {
        "google": ("https://www.google.com/search", "q"),
        "youtube": ("https://www.youtube.com/results", "search_query"),
    }[site]
    return base + "?" + urlencode({param: query})


def _http_url(value: str) -> str:
    value = value.strip()
    if "\\" in value or any(ord(c) < 32 for c in value):
        raise ValueError("Geçersiz web adresi.")
    url = urlsplit(value if "://" in value else "https://" + value)
    if url.scheme not in ("http", "https") or not url.hostname or url.username is not None:
        raise ValueError("Yalnızca HTTP ve HTTPS adresleri açılabilir.")
    host = url.hostname
    if any(c.isspace() for c in host):
        raise ValueError("Geçersiz web adresi.")
    host = f"[{host}]" if ":" in host else host.encode("idna").decode("ascii")
    netloc = host if url.port is None else f"{host}:{url.port}"
    safe = "/%!$&'()*+,;=:@"
    return urlunsplit((url.scheme, netloc, quote(url.path, safe=safe),
                       quote(url.query, safe=safe + "?"), quote(url.fragment, safe=safe + "?")))


def _validated(name: str, args: dict) -> dict:
    schema = _SCHEMAS.get(name)
    if schema is None:
        raise ValueError("Bilinmeyen araç.")
    props = schema["properties"]
    if not isinstance(args, dict) or args.keys() - props.keys() or set(schema["required"]) - args.keys():
        raise ValueError("Araç parametreleri geçersiz.")
    args = {**{key: prop["default"] for key, prop in props.items() if "default" in prop}, **args}
    if name == "web_search":
        original = args["query"]
        cleaned = re.sub(r"\s+(?:araması\s+yap|aramasını\s+yap|aratır\s+mısın|ara|arat|bul|çal|oynat|aç|search\s+for|search|play|find)[.!?,;:…]*\s*$", "", original, flags=re.IGNORECASE)
        if cleaned.strip():
            args["query"] = cleaned.strip()
    for key, value in args.items():
        prop = props[key]
        kind = prop["type"]
        if kind == "string":
            valid = isinstance(value, str) and bool(value if key == "text" else value.strip())
            valid = valid and ("enum" not in prop or value in prop["enum"])
        elif kind == "boolean":
            valid = type(value) is bool
        elif kind == "number":
            valid = type(value) in (int, float) and value >= 0 and math.isfinite(value)
        else:
            valid = isinstance(value, list) and bool(value) and all(isinstance(k, str) for k in value)
        if not valid:
            raise ValueError(f"Geçersiz araç parametresi: {key}")
    if name == "press":
        keys = [k.strip().lower() for k in args["keys"]]
        args["keys"] = sorted((_KEY_ALIASES.get(k, k) for k in keys),
                              key=lambda k: _MODIFIER_ORDER.get(k, len(_MODIFIER_ORDER)))
        if any(k not in executor.VK and not (len(k) == 1 and k.isascii() and k.isalnum()) for k in args["keys"]):
            raise ValueError("Bilinmeyen tuş.")
        if len(set(args["keys"])) != len(args["keys"]):
            raise ValueError("Yinelenen tuş.")
    return args


def _windows(ctx):
    if ctx.world is None or isinstance(ctx.world, World):
        return list_windows()
    return ctx.world.snapshot().windows


BROWSER_PROCESSES = ("chrome.exe", "msedge.exe", "brave.exe", "firefox.exe", "opera.exe", "vivaldi.exe")


def _bring_forward(ctx, processes, timeout_s: float = 2.5) -> bool:
    """The page opens in a background tab/window; without this the agent re-opened Chrome and clicked
    the taskbar to find it. Wait briefly for the app to come forward, else focus its top window."""
    try:
        end = time.monotonic() + timeout_s
        while time.monotonic() < end and not ctx._stopped():
            windows = _windows(ctx)
            front = next((w for w in windows if w.focused), None)
            if front is not None and (front.process or "").casefold() in processes:
                return True
            time.sleep(0.15)
        if ctx._stopped():
            return False
        target = next((w for w in _windows(ctx) if (w.process or "").casefold() in processes), None)
        return target is not None and apps.focus(target)
    except Exception:
        return False


def _wait(ctx, match, timeout_s, *, focus=False):
    end = time.monotonic() + timeout_s
    while not ctx._stopped():
        window = next((w for w in _windows(ctx) if match(w)), None)
        if window is not None:
            return _focus_result(ctx, window) if focus else _window_result(window)
        remaining = end - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.05, remaining))
    return ToolResult(False, STOPPED if ctx._stopped() else "Pencere bulunamadı.")


def _window_result(window):
    return ToolResult(True, f"Pencere hazır: {window.title}", {"hwnd": window.hwnd, "title": window.title})


def _focus_result(ctx, window):
    if ctx._stopped():
        return ToolResult(False, STOPPED)
    if not apps.focus(window):
        return ToolResult(False, FOCUS_FAILED)
    return _window_result(window)


def _title_match(title):
    wanted = apps.normalize(title)
    return lambda window: wanted in apps.normalize(window.title)


def _open_app(args, ctx):
    app = apps.resolve_app(args["name"].strip())
    if app is None:
        return ToolResult(False, f"Uygulama bulunamadı: {args['name']}")
    existing = [w for w in _windows(ctx) if app.matches(w)]
    if ctx._stopped():
        return ToolResult(False, STOPPED)
    if existing and not args["new"]:
        window = next((w for w in existing if w.focused), existing[0])
        return _focus_result(ctx, window)
    app.launch()
    old = {w.hwnd for w in existing}
    return _wait(ctx, lambda w: w.hwnd not in old and app.matches(w), 8, focus=True)


def _focus_window(args, ctx):
    match = _title_match(args["title"])
    candidates = [w for w in _windows(ctx) if match(w)]
    if not candidates:
        return ToolResult(False, "Pencere bulunamadı.")
    window = next((w for w in candidates if apps.normalize(w.title) == apps.normalize(args["title"])), candidates[0])
    return _focus_result(ctx, window)


def _policy_action(name, args):
    if name == "type_text":
        return Action("type", text=args["text"])
    if name != "press":
        return Action(name)
    return Action("hotkey", keys=args["keys"])


def _press_verdict(action, pctx):
    keys = set(action.keys)
    if keys & {"enter", "space"} and not keys & {"ctrl", "alt", "shift", "win"}:
        # Keyboard activation can invoke the same risky buttons as a click.
        try:
            with keyboard.focused_control() as (control, _):
                if control and control.ControlTypeName in ("ButtonControl", "MenuItemControl", "HyperlinkControl"):
                    hit = uia.Element(0, control.Name or "", control.ControlTypeName, (0, 0, 0, 0),
                                      control.AutomationId or "", pctx.foreground)
                    pctx.hit = hit
        except Exception:
            pass
        target = pctx.hit.name if pctx.hit else ""
        if pctx.foreground_is_dialog and "enter" in keys:
            target = target if policy.RISKY.search(target) else "Tamam"
        return policy.check(Action("click", element=0, target=target), pctx)
    if keys in ({"ctrl", "w"}, {"ctrl", "shift", "w"}, {"ctrl", "f4"}):
        title = pctx.foreground.title if pctx.foreground else "Etkin pencere"
        return policy.Verdict("confirm", policy.CLOSE_LABEL + title)
    return policy.Verdict("allow")


def run_tool(name: str, args: dict, ctx: ToolContext) -> ToolResult:
    try:
        args = _validated(name, args)
        if ctx._stopped():
            return ToolResult(False, STOPPED)

        def check():
            input_tool = name in ("type_text", "press")
            foreground = next((w for w in _windows(ctx) if w.focused), None) if input_tool else None
            action = _policy_action(name, args)
            pctx = policy.PolicyContext(said_text=ctx.said_text, foreground=foreground,
                                        foreground_is_dialog=name == "press" and ctx._is_dialog(),
                                        subgoal=ctx._subgoal or ctx.said_text)
            verdict = policy.check(action, pctx)
            if name == "press" and verdict.kind == "allow":
                verdict = _press_verdict(action, pctx)
            target = (pctx.hit.name, pctx.hit.automation_id) if pctx.hit else None
            return verdict, (foreground.hwnd if foreground else None, target)

        verdict, identity = check()
        if verdict.kind == "block":
            return ToolResult(False, verdict.reason)
        if verdict.kind in ("confirm", "confirm_text"):
            kind = "text" if verdict.kind == "confirm_text" else "action"
            label = tool_label(name, args) if kind == "text" else verdict.reason
            focused_id = _focused_id() if kind == "text" else None
            if not ctx.confirm(kind, label):
                return ToolResult(False, STOPPED if ctx._stopped() else DECLINED_MESSAGE)
            refreshed, current_identity = check()
            if refreshed.kind == "block":
                return ToolResult(False, refreshed.reason)
            if (refreshed != verdict or current_identity != identity
                    or (kind == "text" and _focused_id() != focused_id)):
                return ToolResult(False, "Onay sırasında hedef değişti.")
        if ctx._stopped():
            return ToolResult(False, STOPPED)

        if name == "open_app":
            return _open_app(args, ctx)
        if name == "focus_window":
            return _focus_window(args, ctx)
        if name == "wait_for_window":
            return _wait(ctx, _title_match(args["title_contains"]), args["timeout_s"])
        if name in ("open_url", "web_search"):
            url = _http_url(args["url"]) if name == "open_url" else search_url(args["query"], args["site"])
            os.startfile(url)
            focused = _bring_forward(ctx, ("spotify.exe",) if url.startswith("spotify:") else BROWSER_PROCESSES)
            if ctx._stopped():
                return ToolResult(False, STOPPED)
            message = "Web adresi açıldı." if focused else "Adres açma isteği iletildi. " + FOCUS_FAILED
            return ToolResult(True, message, {"url": url, "focused": focused})
        if name == "media":
            keyboard.media(args["action"])
        elif name == "press":
            ctx._execute(Action("hotkey", keys=args["keys"]), None)
        else:
            return ToolResult(*keyboard.type_text(args["text"], ctx._stopped))
        return ToolResult(True, tool_label(name, args))
    except ValueError as exc:
        return ToolResult(False, str(exc))
    except Exception:
        return ToolResult(False, f"Araç çalıştırılamadı: {name}")


def _focused_id():
    try:
        with keyboard.focused_control() as (control, _):
            return tuple(control.GetRuntimeId()) if control else None
    except Exception:
        return None
