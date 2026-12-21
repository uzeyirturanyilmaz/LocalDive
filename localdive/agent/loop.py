"""The agent loop: perceive (World snapshot) -> ask the model -> policy -> execute -> feedback."""
from __future__ import annotations

import base64
import io
import itertools
import json
import os
import re
import threading
import time
from collections import deque
from dataclasses import replace
from difflib import SequenceMatcher
from typing import Callable, Protocol

from PIL import Image

from localdive import tools

from . import actions, executor, planner, policy, screen, uia
from .types import Action, RunResult, StepRecord

SENT = (1280, 720)
WALL_CLOCK_S = 300
STOPPED = "Kullanıcı durdurdu"
REPEATED = "Aynı eylem son 8 adımda 5 kez önerildi. Başka bir yol dene."
# Facts a small model often gets wrong. Knowledge, not rules: the model still decides what to do.
KNOWLEDGE = ("Useful facts: Chrome/Edge private (incognito, 'gizli') window = ctrl+shift+n, or the open_private tool (optionally with a site); new tab = ctrl+t "
             "(ctrl+shift+t only reopens a closed tab); address bar = ctrl+l; "
             "web_search with site 'spotify' opens the Spotify app's search results for a song or artist; "
             "Windows Start search = win, then type the app name, then enter. In Spotify search results, start the top "
             "result with its own green play button, not the play/pause button in the bottom player bar. "
             "To write an e-mail use compose_email: it opens a filled Gmail draft and never sends. "
             "To search Spotify use web_search with site 'spotify' instead of clicking its search box. "
             "Incognito (gizli) windows are not signed in: open Gmail and other accounts with the open_url tool, "
             "which uses the normal signed-in window. "
             "In search results, items marked Sponsorlu, Reklam, Ad or Sponsored are ads, not the top result.")
DECLINED = "Onay verilmedi; durdum."
STUCK_LIMIT = 4
STUCK = "Ajan takıldı: üst üste 4 adım uygulanamadı"
VERIFY_SCHEMA = {
    "type": "object",
    "properties": {"complete": {"type": "boolean"}, "evidence": {"type": "string"}},
    "required": ["complete", "evidence"],
}
SYSTEM = """You control a Windows PC. Reply with one JSON action per step. Be brief: thought, observation and
expectation are one short sentence each.
In observation, describe NOW and whether the last action produced its expected effect. Set previous_expectation_met when you can tell.
Use thought to reason about what to do and expectation to describe the visible result you expect.
Use NOW for coordinates (0–1000 relative to the image) and element IDs. Set element to 0 when using coordinates.
Typing goes into the focused field unless you target a field. A trailing newline presses Enter.
Start search works regardless of open windows: press win, type the app name, then press Enter if needed.
A taskbar icon with several windows opens previews. Click the wanted thumbnail.
Open websites in a new tab with ctrl+t and leave the user's other tabs alone unless asked.
Read unexpected dialogs and decide if they block the task. If unrelated, close them or move on. Dialog OK needs user confirmation handled by the app.
Use wait when something is loading. If the plan no longer fits, use replan with a plan list of remaining sub-goals in Turkish.
Say done when the current goal is complete. If it is truly impossible, use fail and explain why in thought.
Never invent data. Get information the user asks for from the screen or web."""
SYSTEM += (
    '\nPrefer a direct tool when one fits. Use clicks only for things tools cannot do.'
    '\nFor action "tool", put a JSON string in text containing {"name":"...","args":{...}}.'
    '\nAvailable tools: ' + json.dumps(tools.TOOL_SPECS, ensure_ascii=False)
)
STEP_SCHEMA = {
    **actions.SCHEMA,
    "properties": {
        **actions.SCHEMA["properties"],
        "action": {"type": "string", "enum": [*actions.KINDS, "tool"]},
    },
}


def _parse_step(raw, profile):
    # Keep the legacy action parser and schema independent of tool dispatch.
    action, *feedback = actions.parse_step(raw, profile)
    if action is not None:
        return action, *feedback
    try:
        data = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
    except json.JSONDecodeError:
        return None, *feedback
    if isinstance(data, dict) and data.get("action") == "tool" and isinstance(data.get("text"), str):
        if all(isinstance(data.get(key), str) for key in ("observation", "expectation")):
            met = data.get("previous_expectation_met")
            return Action("tool", text=data["text"]), data["observation"], data["expectation"], (
                met if isinstance(met, bool) else None)
    return None, *feedback


def _resolve_target(el, action, profile, size) -> tuple[int, int]:
    """The model often names a wrong element id next to correct coordinates (Gmail: element 22 = a
    Chrome tab, with x,y on the Compose button; seven clicks went to the tab). When the coordinates
    point outside the named element, trust the coordinates."""
    if (action.x or action.y) and action.x is not None and action.y is not None \
            and 0 <= action.x <= 1000 and 0 <= action.y <= 1000:
        px, py = actions.map_point(action.x, action.y, profile, SENT, size)
        left, top, right, bottom = el.rect
        margin = 12
        if not (left - margin <= px <= right + margin and top - margin <= py <= bottom + margin):
            return min(px, size[0] - 1), min(py, size[1] - 1)
    return el.center


_GENERIC = set(("button buttons link hyperlink video dugme dugmesi buton butonu sonuc result element oge "
                "tab sekme icon ikon simge click tikla the on at a").split())
_QUOTED = re.compile(r'"([^"]+)"|“([^”]+)”|(?<!\w)\x27([^\x27]+)\x27')


def _label_words(name):
    return [w for w in re.findall(r"[^\W_]+", tools.apps.normalize(name))
            if w not in _GENERIC and not (w.isdigit() and len(w) < 3)]


def _claim(action):
    values = (action.target, action.text) if action.kind in actions.POINTER else (action.target,)
    for value in values:
        match = _QUOTED.search(value)
        label = next((s for s in match.groups() if s), value) if match else value
        label = re.sub(r"\b(?:element|öğe)\s*#?\d+\b", "", label, flags=re.I)
        if _label_words(label):
            return label.strip()
    return ""


def _name_score(claim, name):
    a, b = _label_words(claim), _label_words(name)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    common = set(a) & set(b)
    coverage = len(common) / max(len(set(a)), len(set(b)))
    if len(common) >= 2 and (" ".join(a) in " ".join(b) or " ".join(b) in " ".join(a)):
        coverage = max(coverage, 0.86)
    return max(coverage, SequenceMatcher(None, " ".join(a), " ".join(b)).ratio())


def _hit_label(hit):
    return f'"{hit.name}" ({hit.control_type})' if hit and hit.name else "(unlabeled area)"


_LEAF = {"Button", "SplitButton", "Hyperlink", "MenuItem", "TabItem", "ListItem", "TreeItem", "DataItem",
         "CheckBox", "RadioButton", "ComboBox", "Edit"}


def _ground(action, point, hit, elements, size, said, chosen=None):
    claim = _claim(action)
    ad_allowed = bool(hit and hit.ad and hit.name and policy.text_was_said(hit.name, said))
    in_ad = any(e.ad and e.rect[0] <= point[0] < e.rect[2] and e.rect[1] <= point[1] < e.rect[3] for e in elements)
    unwanted_ad = bool((in_ad or hit and hit.ad) and not ad_allowed)
    if not unwanted_ad and (not claim or not hit or hit.name and _name_score(claim, hit.name) >= 0.8):
        return point, hit, ""
    if chosen is not None and hit and hit.name == chosen.name and not unwanted_ad:
        return point, hit, ""  # picked by id and really there; the model often translates or paraphrases the label
    ranked = sorted(((_name_score(claim, e.name), e.id, e) for e in elements
                     if not e.ad and 0 <= e.center[0] < size[0] and 0 <= e.center[1] < size[1]), reverse=True)
    if ranked and ranked[0][0] >= 0.8 and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= 0.08):
        candidate = ranked[0][2]
        current = uia.element_at(*candidate.center)
        if current and not current.ad and current.name and _name_score(claim, current.name) >= 0.8:
            return candidate.center, current, ""
    if unwanted_ad:
        return point, hit, f"At that point there is an ad: {_hit_label(hit)}. Pick an element id from the list."
    if not hit.name or hit.control_type.removesuffix("Control") not in _LEAF:
        return point, hit, ""  # a panel or group says nothing about the field inside it ("Yeni İleti" for "Kime")
    if not set(_label_words(claim)).intersection(_label_words(hit.name)):
        return point, hit, (f'At that point there is {_hit_label(hit)}, not "{claim}". '
                            "It may have scrolled or be another page. Pick an element id from the list.")
    return point, hit, ""


def _hit_identity(hit):
    return (hit.name, hit.control_type, hit.automation_id, hit.ad) if hit else None


class _Stopped(Exception):
    """Raised out of a model call when the user stops the run."""


def _tool_call(call):
    if isinstance(call, dict) and isinstance(call.get("name"), str) and isinstance(call.get("args"), dict):
        return call["name"], call["args"]
    return "", {}


def _signature(action: Action) -> tuple:
    if action.kind == "tool":
        try:
            return action.kind, json.dumps(json.loads(action.text), sort_keys=True)
        except json.JSONDecodeError:
            return action.kind, action.text
    if action.kind == "hotkey":
        return action.kind, tuple(action.keys)
    if action.kind == "scroll":
        return action.kind, action.direction or "down"
    if action.kind in actions.POINTER or action.kind == "type":
        target = action.element if action.element is not None else (
            round((action.x or 0) / 15), round((action.y or 0) / 15))
        return action.kind, target, action.text if action.kind == "type" else ""
    return (action.kind,)


class EventSink(Protocol):
    def emit(self, type: str, **payload) -> None: ...


class RunControl:
    def __init__(self):
        self._stop = threading.Event()
        self._resume = threading.Event()
        self._resume.set()
        self._confirms: dict[str, tuple[threading.Event, list]] = {}
        self._ids = itertools.count(1)
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ control
    def pause(self) -> None:
        self._resume.clear()

    def resume(self) -> None:
        self._resume.set()

    def stop(self) -> None:
        self._stop.set()
        self._resume.set()
        with self._lock:
            for ev, _ in self._confirms.values():
                ev.set()

    def answer_confirm(self, request_id: str, ok: bool) -> None:
        with self._lock:
            entry = self._confirms.get(request_id)
        if entry:
            entry[1][:] = [bool(ok)]
            entry[0].set()

    def close(self) -> None:
        if self._owns_world and self.world:
            self.world.stop()

    def _ask(self, kind: str, label: str, text: str | None, *, timeout=None) -> bool:
        rid = f"c{next(self._ids)}"
        ev, box = threading.Event(), []
        with self._lock:
            if self._stop.is_set():
                return False
            self._confirms[rid] = (ev, box)
        timeout = self.settings.confirm_timeout_s if timeout is None else timeout
        self.events.emit("confirm", id=rid, kind=kind, label=label, text=text, timeout_s=timeout)
        ev.wait(timeout)
        with self._lock:
            self._confirms.pop(rid, None)
        return bool(box and box[0]) and not self._stop.is_set()

    def _chat(self, messages, **kwargs):
        """Return promptly on stop and cancel this call's transport when supported."""
        box: dict = {}
        cancel = kwargs.get("cancel") or threading.Event()
        if on_text := kwargs.get("on_text"):
            def forward(text):
                if not cancel.is_set() and not self._stop.is_set():
                    on_text(text)

            kwargs["on_text"] = forward
            kwargs["cancel"] = cancel
        elif getattr(self.llm, "remote", False):
            kwargs["cancel"] = cancel

        def call():
            try:
                box["value"] = self.llm.chat(messages, **kwargs)
            except BaseException as e:  # re-raised on the agent thread
                box["error"] = e

        worker = threading.Thread(target=call, daemon=True, name="agent-llm")
        worker.start()
        while worker.is_alive():
            worker.join(0.05)
            if self._stop.is_set():
                cancel.set()
                raise _Stopped()
        if self._stop.is_set():
            cancel.set()
            raise _Stopped()
        if "error" in box:
            raise box["error"]
        return box["value"]


class Agent(RunControl):
    def __init__(self, llm, settings, events: EventSink, world=None,
                 execute: Callable[[Action, tuple[int, int] | None], None] | None = None,
                 is_dialog: Callable[[], bool] | None = None, sleep: Callable[[float], None] | None = None):
        super().__init__()
        self.llm, self.settings, self.events = llm, settings, events
        self.world = world
        self._owns_world = False
        self.execute = execute or executor.do
        self.is_dialog = is_dialog or uia.is_dialog_foreground
        self.sleep = sleep or time.sleep
        self._task_app: str | None = None  # process of the app this command works in
        self._focus_failure: tuple[int | None, int | None, str] | None = None

    # ------------------------------------------------------------------ prompt
    def _profile(self) -> str:
        try:
            return self.settings.current.profile
        except Exception:
            return "qwen3_rel1000"

    @staticmethod
    def _rel(rect, size) -> str:
        w, h = size
        l, t, r, b = rect
        return f"({round(l * 1000 / w)},{round(t * 1000 / h)})-({round(r * 1000 / w)},{round(b * 1000 / h)})"

    def _screen_context(self, snap, size) -> str:
        fg = snap.foreground
        foreground = f"{fg.title} ({fg.process}), rect {fg.rect}" if fg else "(none)"
        wins = "\n".join(
            f"  {i + 1}. '{w.title[:60]}' [{w.process}] {self._rel(w.rect, size)}"
            f"{' (minimized)' if w.minimized else ''}{' (maximized)' if w.maximized else ''}"
            f"{' <- focused' if w.focused else ''}" for i, w in enumerate(snap.windows[:12]))
        els = "\n".join(
            f"  [{e.id}] {e.control_type} '{e.name}'{' (ad)' if e.ad else ''} center "
            f"({round(e.center[0] * 1000 / size[0])},{round(e.center[1] * 1000 / size[1])})" for e in snap.elements)
        return (f"Foreground window: {foreground}\n"
                f"Open windows in NOW (top first, coordinates 0-1000):\n{wins or '  (none)'}\n"
                f"Clickable elements of the focused window in NOW:\n{els or '  (none)'}")

    @staticmethod
    def _image_url(img: Image.Image, role: str) -> str:
        buf = io.BytesIO()
        if role == "local":
            img.save(buf, format="PNG")
            mime = "image/png"
        else:
            img.convert("RGB").save(buf, format="JPEG", quality=85, subsampling=0, optimize=True)
            mime = "image/jpeg"
        return f"data:{mime};base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    # ------------------------------------------------------------------ task window
    def begin_command(self) -> None:
        """A new user command: forget which app the previous one worked in."""
        self._task_app = None
        self._focus_failure = None

    def _note_task_window(self) -> None:
        """Right after one of our own actions settles, the app in front is the one this task works in."""
        try:
            snap = self.world.snapshot()
        except Exception:
            return
        front = next((w for w in snap.windows if w.focused), None)
        if front is not None and front.process:
            self._task_app = front.process.casefold()

    def _bring_forward(self, window) -> bool:
        try:
            from ..tools import apps
            ok = apps.focus(window)
        except Exception:
            return False
        if ok:
            self.events.emit("step", index=0, label=f"Öne getir: {window.title[:40]}", target=None)
            self.sleep(0.4)
        return ok

    def _restore_window(self, seen) -> bool:
        """The user may switch windows while the model is thinking. The click was planned on `seen`, so
        bring it back first; otherwise the click lands on whatever the user is looking at."""
        if seen is None:
            return True
        try:
            snap = self.world.snapshot()
        except Exception:
            return False
        front = next((w for w in snap.windows if w.focused), None)
        if front is not None and front.hwnd == seen.hwnd:
            return True
        target = next((w for w in snap.windows if w.hwnd == seen.hwnd), None)
        return target is not None and self._bring_forward(target)

    def _keep_task_window(self, snap):
        """If the user brought another app forward mid-run (for example to watch LocalDive work),
        bring the task's app back before looking, so clicks never land on the other app."""
        app = getattr(self, "_task_app", None)
        front = next((w for w in snap.windows if w.focused), None)
        if not app or (front is not None and (front.process or "").casefold() == app):
            self._focus_failure = None
            return snap
        target = next((w for w in snap.windows if (w.process or "").casefold() == app), None)
        attempt = (front.hwnd if front else None, target.hwnd if target else None, app)
        if attempt == getattr(self, "_focus_failure", None):
            return snap
        if target is None or not self._bring_forward(target):
            self._focus_failure = attempt
            return snap
        self._focus_failure = None
        return self.world.snapshot()

    def _focus_feedback(self) -> str:
        if self._focus_failure is None:
            return ""
        return (f"{self._focus_failure[2]} penceresi öne getirilemedi. "
                "Aynı açma veya odaklama işlemini tekrarlama. Ekrana göre başka bir adım seç.")

    def _verify(self, task: str) -> tuple[bool, str]:
        snap = self._keep_task_window(self.world.snapshot())
        feedback = self._focus_feedback()
        if feedback:
            feedback += " "
        frame = snap.frame if snap.frame is not None else screen.capture()
        img = frame.resize(SENT, Image.Resampling.LANCZOS) if frame.size != SENT else frame
        raw, _ = self._chat([{"role": "user", "content": [
            {"type": "text", "text": "NOW"},
            {"type": "image_url", "image_url": {"url": self._image_url(img, self.settings.role)}},
            {"type": "text", "text": f"Task: {task}. Look at the screen. Is the task actually complete? "
             f"{feedback}Reply JSON {{complete: bool, evidence: str}}"},
        ]}], schema=VERIFY_SCHEMA, max_tokens=256)
        try:
            result = json.loads(raw)
        except json.JSONDecodeError:
            result = None
        if isinstance(result, dict) and type(result.get("complete")) is bool:
            evidence = result.get("evidence")
            if isinstance(evidence, str) and evidence.strip():
                return result["complete"], evidence.strip()
        return False, "Geçerli doğrulama kanıtı alınamadı."

    def _policy_context(self, said, last_typed, goal, point, typing_click=False, *, hit=None) -> policy.PolicyContext:
        snap = self.world.snapshot()
        window_at = getattr(self.world, "window_at", snap.window_at)
        return policy.PolicyContext(
            said_text=said, last_typed=last_typed, foreground_is_dialog=self.is_dialog(),
            hit=hit, foreground=snap.foreground, point=point,
            point_window=window_at(*point) if point is not None and (hit is None or hit.window is None) else None,
            subgoal=goal, typing_click=typing_click,
        )

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _describe(a: Action, hit=None, targeted=False) -> str:
        if a.kind in actions.POINTER:
            verb = {"click": "clicked", "double_click": "double-clicked", "right_click": "right-clicked"}[a.kind]
            return f"{verb} {_hit_label(hit)}"
        if a.kind == "type":
            return (f"clicked {_hit_label(hit)} and " if targeted else "") + f"typed '{a.text.strip()}'"
        if a.kind == "hotkey":
            return "pressed " + "+".join(a.keys)
        return f"{a.kind}" + (f" element {a.element}" if a.element else (f" at ({a.x},{a.y})" if a.x is not None else ""))

    @staticmethod
    def _label(a: Action) -> str:
        t = f": {a.target}" if a.target else ""
        return {"click": "Tıkla", "double_click": "Çift tıkla", "right_click": "Sağ tık", "type": "Yaz",
                "hotkey": "Kısayol", "scroll": "Kaydır", "wait": "Bekle"}.get(a.kind, a.kind) + (
            f": {a.text.strip()}" if a.kind == "type" else (f": {'+'.join(a.keys)}" if a.kind == "hotkey" else t))

    # ------------------------------------------------------------------ run
    def _run_tool(self, index, name, args, said, goal):
        if self._stop.is_set():
            return tools.ToolResult(False, STOPPED)
        if not name:
            return tools.ToolResult(False, "Araç çağrısı geçersiz.")
        label = tools.tool_label(name, args)
        self.events.emit("step", index=index, label=label, target=None)

        def confirm(kind, label):
            return self._ask(kind, label, args.get("text", "\n".join(map(str, args.values()))) if kind == "text" else None)

        ctx = tools.ToolContext(said, self.world, confirm)
        ctx._stopped = self._stop.is_set
        ctx._execute = self.execute
        ctx._is_dialog = self.is_dialog
        ctx._subgoal = goal
        result = tools.run_tool(name, args, ctx)
        if result.ok and result.data.get("url") and result.data.get("focused"):
            self._settle(True, None)
        return tools.ToolResult(False, STOPPED) if self._stop.is_set() else result

    def run_tools(self, tool_calls: list[dict], said_text: str) -> RunResult:
        self._stop.clear()
        self._resume.set()
        start = time.monotonic()
        records = []
        ok, reason = bool(tool_calls), "Tamamlandı" if tool_calls else "Çalıştırılacak araç yok."
        for index, call in enumerate(tool_calls, 1):
            while not self._resume.wait(0.2):
                pass
            if self._stop.is_set():
                ok, reason = False, STOPPED
                break
            name, args = _tool_call(call)
            raw = json.dumps(call, ensure_ascii=False)
            step_start = time.monotonic()
            result = self._run_tool(index, name, args, said_text, said_text)
            records.append(StepRecord(index, raw, Action("tool", text=raw),
                                      "executed" if result.ok else "failed", result.message,
                                      (time.monotonic() - step_start) * 1000, None, 0))
            if not result.ok:
                ok, reason = False, result.message
                break
        if self._stop.is_set():
            ok, reason = False, STOPPED
        self.events.emit("done", ok=ok, reason=reason)
        return RunResult(ok, reason, said_text, records, [said_text], time.monotonic() - start)

    def run(self, command: str, said_text: str | None = None,
            extra_context: str | Callable[[list[str]], str] = "") -> RunResult:
        said = command if said_text is None else said_text
        self._stop.clear()
        self._resume.set()
        start = time.monotonic()
        records: list[StepRecord] = []
        subgoals: list[str] = []
        try:
            if self.world is None:
                from .world import World
                self.world, self._owns_world = World().start(), True
            # Plan from the user's own words only; hints and tool notes after the first line are context.
            words = command.split("\n", 1)[0]
            done = command.partition("Already done before you started: ")[2].split("\n", 1)[0]
            subgoals = (planner.plan(self.llm, words, done) if planner.needs_plan(words) else []) or [command]
            self.events.emit("plan", steps=subgoals.copy() or [command], current=0)
            context = extra_context(subgoals) if callable(extra_context) else extra_context
            ok, reason = self._steps(command, said, subgoals, records, start, context)
        except _Stopped:
            ok, reason = False, STOPPED
        except Exception as e:  # LLMError carries a Turkish `message`
            msg = getattr(e, "message", None) or str(e)
            self.events.emit("error", message=msg)
            ok, reason = False, msg
        self.events.emit("done", ok=ok, reason=reason)
        return RunResult(ok, reason, command, records, subgoals, time.monotonic() - start)

    def _steps(self, command, said, subgoals, records, start, extra_context="") -> tuple[bool, str]:
        profile = self._profile()
        taskbase = ("The screenshot shows the user's current Windows 11 screen. The user said: \"" + command +
                    "\". Use whatever is already open; use desktop apps (e.g. via the taskbar or Start search) when "
                    "the user names an app, and the browser only for websites. Do what the user asked, step by step. "
                    "Say done when finished. " + KNOWLEDGE)
        sg, history = 0, deque(maxlen=10)
        prev_frame, prev_image, pending = None, None, None
        missed: dict[int, str] = {}
        click_keys: dict[int, tuple] = {}
        failed_clicks: set[int] = set()
        policy_blocks = 0
        stuck = 0  # blocked/declined steps in a row, any reason
        verify_fails = 0
        self._focus_failure = None
        failed_focus_tools = set()
        last_typed = ""

        def cur_task() -> str:
            if not subgoals:
                return taskbase
            return (taskbase + f"\nOverall plan: {subgoals}\nYou are on sub-goal {sg + 1}/{len(subgoals)}: "
                    f"\"{subgoals[sg]}\". Say done when this sub-goal is complete, or replan if the screen calls for it.")

        for index in range(1, self.settings.max_steps + 1):
            while not self._resume.wait(0.2):  # paused between steps
                start += 0.2
            if self._stop.is_set():
                return False, STOPPED
            if time.monotonic() - start > WALL_CLOCK_S:
                return False, "Süre sınırı aşıldı"
            snap = self._keep_task_window(self.world.snapshot())
            if snap.frame is None:
                snap.frame = screen.capture()
            if os.environ.get("LOCALDIVE_DUMP_FRAMES"):  # debug: save exactly what the model sees
                d = os.path.join(os.environ["LOCALDIVE_DUMP_FRAMES"], time.strftime("%H%M%S"))
                os.makedirs(os.path.dirname(d), exist_ok=True)
                snap.frame.save(f"{d}_step{index:02d}_age{int((time.time() - snap.frame_ts) * 1000)}ms.jpg", quality=80)
            size = snap.frame.size
            seen = next((w for w in snap.windows if w.focused), None)  # the window the model is looking at
            img = snap.frame.resize(SENT, Image.Resampling.LANCZOS) if snap.frame.size != SENT else snap.frame
            now_image = self._image_url(img, self.settings.role)
            missed.pop(index - 9, None)
            click_keys.pop(index - 9, None)
            failed_clicks.discard(index - 9)
            if pending is not None:
                previous = records[-1]
                previous.screen_changed = screen.changed(prev_frame, snap.frame)
                result = "screen changed" if previous.screen_changed else "no visible change"
                pending += f" | result: {result}"
                if not previous.screen_changed:
                    missed[previous.index] = pending
            recent = records[-8:]
            last_input = next((r for r in reversed(recent) if r.action and r.action.kind != "wait"
                               and r.screen_changed is not None), None)
            misses = []
            if last_input:
                sig = _signature(last_input.action)
                for r in reversed(recent):
                    if r.screen_changed is None or _signature(r.action) != sig:
                        continue
                    if r.index not in missed:
                        break
                    misses.append(missed[r.index])
            context = [cur_task(), self._screen_context(snap, size)]
            if feedback := self._focus_feedback():
                context.append(feedback)
            if extra_context:
                context.append(extra_context)
            lines = list(history)
            if pending is not None:
                lines.append(pending + " | model saw: assess this in observation")
            if lines:
                context.append("Previous actions (oldest first):\n" + "\n".join(lines[-10:]))
            if len(misses) >= 2:
                context.append(
                    "REFLECT\nYour last actions did not achieve their expectation: " + "\n".join(reversed(misses)) +
                    "\nStop and look at the NOW image. Why didn't it work? What would a person do instead "
                    "(e.g. Start search with the win key, a keyboard shortcut, alt+tab, choosing a preview thumbnail, "
                    "closing an obstacle)? Choose a different action.")
            parts = []
            for label, encoded in (("BEFORE your last action", prev_image), ("NOW", now_image)):
                if encoded is not None:
                    parts.extend([{"type": "text", "text": label},
                                  {"type": "image_url", "image_url": {"url": encoded}}])
            parts.append({"type": "text", "text": "\n".join(context)})
            messages = [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": parts},
            ]
            t = time.perf_counter()
            raw, _timings = self._chat(messages, schema=STEP_SCHEMA, max_tokens=320)
            lat = (time.perf_counter() - t) * 1000
            if self._stop.is_set():
                return False, STOPPED
            action, observation, expectation, met = _parse_step(raw, profile)
            if pending is not None:
                line = pending + f" | model saw: {observation or '(no observation)'}"
                history.append(line)
                if met is False or (met is None and not previous.screen_changed):
                    missed[previous.index] = line
                else:
                    missed.pop(previous.index, None)
                if met is False:
                    failed_clicks.add(previous.index)
                pending = None
            status, why, screen_xy = "executed", "", None
            hit, click_key = None, None
            policy_block = False

            def rec(st="executed"):
                records.append(StepRecord(index, raw, action, st, why, lat, None, sg))

            if action is None:
                status, why = "blocked", "unparseable action"
            elif action.kind == "replan":
                rec()
                subgoals[:] = json.loads(action.text)
                sg, policy_blocks, stuck = 0, 0, 0
                history.append(f"step {index}: replanned remaining goals: {subgoals}")
                self.events.emit("plan", steps=subgoals.copy(), current=sg)
                continue
            elif action.kind == "done":
                intermediate = bool(subgoals and sg < len(subgoals) - 1)
                complete, evidence = self._verify(subgoals[sg] if intermediate else command)
                lat = (time.perf_counter() - t) * 1000
                if self._stop.is_set():
                    return False, STOPPED
                if not complete:
                    if click_keys:
                        failed_clicks.add(max(click_keys))
                    verify_fails += 1
                    if verify_fails >= 2 and not intermediate:
                        # The 8B check often misreads the screen ("Brave is not open" with Brave in front);
                        # repeating the last action then paused a song it had just started.
                        rec()
                        return True, f"Büyük olasılıkla tamamlandı (doğrulanamadı): {evidence}"
                    why = f"Verification failed: {evidence}"
                    history.append(why + " If you are sure it is done, say done again; do not repeat an action "
                                   "that already worked.")
                    rec("blocked")
                    continue
                rec()
                if not intermediate:
                    return True, f"Tamamlandı: {evidence}"
                history.append(f"step {index}: sub-goal {sg + 1} done: {subgoals[sg]}")
                sg += 1
                policy_blocks = stuck = 0
                self.events.emit("plan", steps=subgoals.copy(), current=sg)
                continue
            elif action.kind == "fail":
                rec("executed")
                return False, "Model başaramadı" + (f": {action.thought}" if action.thought else "")
            elif action.kind == "tool":
                try:
                    name, args = _tool_call(json.loads(action.text))
                except json.JSONDecodeError:
                    name, args = "", {}
                if self._dead_loop(action, records[-7:]):
                    why = REPEATED
                    rec("blocked")
                    history.append(f"step {index}: blocked: {why}")
                    stuck += 1
                    if stuck >= STUCK_LIMIT:
                        return False, STUCK
                    continue
                focus_call = (seen.hwnd if seen else None, name,
                              tools.apps.normalize(str(args.get("name", args.get("title", "")))))
                if name in ("open_app", "focus_window") and focus_call in failed_focus_tools:
                    why = tools.FOCUS_FAILED + " Başka bir yol dene."
                    rec("blocked")
                    history.append(f"step {index}: blocked: {why}")
                    stuck += 1
                    if stuck >= STUCK_LIMIT:
                        return False, STUCK
                    continue
                result = self._run_tool(index, name, args, said, subgoals[sg] if subgoals else command)
                if self._stop.is_set():
                    return False, STOPPED
                why = result.message
                lat = (time.perf_counter() - t) * 1000
                rec("executed" if result.ok else "failed")
                policy_blocks = stuck = 0
                if result.ok:
                    prev_frame, prev_image = snap.frame, now_image
                    pending = f"step {index}: {why} | expected: {expectation}"
                    if name != "wait_for_window" and not result.data.get("url"):
                        self._settle(False, None)
                    if result.data.get("focused", True):
                        self._note_task_window()
                else:
                    if why == tools.DECLINED_MESSAGE:
                        return False, DECLINED
                    history.append(f"step {index}: tool failed: {why}")
                    if why == tools.FOCUS_FAILED:
                        failed_focus_tools.add(focus_call)
                        history.append("Aynı açma veya odaklama işlemini tekrarlama. Başka bir adım seç.")
                continue
            else:
                targeted = action.element is not None or bool(action.x or action.y)
                typing_click = action.kind == "type" and not action.text.strip() and targeted
                if typing_click:
                    action.kind = "click"
                # resolve the target against THIS step's snapshot
                if action.kind in actions.POINTER or action.kind == "type":
                    if action.element is not None:
                        el = next((e for e in snap.elements if e.id == action.element), None)
                        if el is None:
                            ids = [e.id for e in snap.elements]
                            status, why = "blocked", (
                                f"unknown element {action.element}; there is no such element on this screen"
                                + (f" (valid ids: {ids[0]}..{ids[-1]})" if ids else " (no element list now: use x,y)"))
                        else:
                            x, y = _resolve_target(el, action, profile, size)
                            if 0 <= x < size[0] and 0 <= y < size[1]:
                                screen_xy = (x, y)
                            else:
                                status, why = "blocked", "Öğe yakalanan ekranın dışında."
                    elif action.kind in actions.POINTER or targeted:
                        if (action.x is not None and action.y is not None
                                and 0 <= action.x <= 1000 and 0 <= action.y <= 1000):
                            x, y = actions.map_point(action.x, action.y, profile, SENT, size)
                            screen_xy = min(x, size[0] - 1), min(y, size[1] - 1)
                        else:
                            status, why = "blocked", "coordinates out of range"
                            policy_block = True
                if status != "blocked" and not self._restore_window(seen):
                    status, why = "blocked", f"{seen.title} öne getirilemedi. Ekran değiştiği için eylem uygulanmadı."
                if status != "blocked":
                    goal = subgoals[sg] if subgoals else command
                    if screen_xy is not None:
                        screen_xy, hit, why = _ground(action, screen_xy, uia.element_at(*screen_xy),
                                                     self.world.snapshot().elements, size, said,
                                                     next((e for e in snap.elements if e.id == action.element), None))
                    ctx = self._policy_context(said, last_typed, goal, screen_xy, typing_click, hit=hit)
                    if action.kind in actions.POINTER and screen_xy is not None:
                        click_key = (action.kind, ctx.foreground.hwnd if ctx.foreground else None,
                                     tuple(round(p / 20) for p in screen_xy), _hit_identity(hit))
                    repeated_no_effect = 0
                    for record in reversed(records[-8:]):
                        if click_key is None or click_keys.get(record.index) != click_key:
                            continue
                        if record.screen_changed is not False and record.index not in failed_clicks:
                            break
                        repeated_no_effect += 1
                    if repeated_no_effect >= 2:
                        why = (f"Two clicks on {_hit_label(hit)} had no verified effect. "
                               "Pick a different element or action.")
                    url = (tools.address_navigation(action.text, ctx.foreground, hit, use_focus=screen_xy is None)
                           if action.kind == "type" and not why else None)
                    if url:
                        self.execute(Action("hotkey", keys=["ctrl", "l"]), None)
                        self.sleep(0.2)
                        result = self._run_tool(index, "type_text", {"text": url}, said, goal)
                        why = result.message
                        rec("executed" if result.ok else "failed")
                        if self._stop.is_set():
                            return False, STOPPED
                        if why == tools.DECLINED_MESSAGE:
                            return False, DECLINED
                        if result.ok:
                            policy_blocks = stuck = 0
                            prev_frame, prev_image = snap.frame, now_image
                            pending = f"step {index}: {why} | expected: {expectation}"
                            self._note_task_window()
                        else:
                            history.append(f"step {index}: navigation failed: {why}")
                            stuck += 1
                            if stuck >= STUCK_LIMIT:
                                return False, STUCK
                        continue
                    verdict = policy.check(action, ctx)
                    if why:
                        status = "blocked"
                    elif verdict.kind == "block":
                        status, why = "blocked", verdict.reason
                        policy_block = True
                    elif action.kind != "wait" and self._dead_loop(action, records[-7:]):
                        status, why = "blocked", REPEATED
                    elif verdict.kind in ("confirm", "confirm_text"):
                        if verdict.kind == "confirm":
                            label = verdict.reason if verdict.reason.startswith(policy.CLOSE_LABEL) else (
                                f"Tıkla: {hit.name}" if hit and hit.name else self._label(action))
                            okc = self._ask("action", label, None)
                            if (okc and action.kind == "type" and not verdict.reason.startswith(policy.CLOSE_LABEL)
                                    and not policy.text_was_said(action.text, said)):
                                okc = self._ask("text", self._label(action), action.text)
                        else:
                            okc = self._ask("text", self._label(action), action.text)
                        if self._stop.is_set():
                            return False, STOPPED
                        if okc:
                            status = "confirmed"
                            current_hit = uia.element_at(*screen_xy) if screen_xy is not None else None
                            current = self._policy_context(said, last_typed, goal, screen_xy, typing_click,
                                                           hit=current_hit)
                            refreshed = policy.check(action, current)
                            before = (ctx.hit.window if ctx.hit else None) or ctx.point_window
                            after = (current.hit.window if current.hit else None) or current.point_window
                            if refreshed.kind == "block":
                                status, why = "blocked", refreshed.reason
                                policy_block = True
                            elif (refreshed != verdict or _hit_identity(hit) != _hit_identity(current_hit)
                                  or (ctx.foreground.hwnd if ctx.foreground else None)
                                  != (current.foreground.hwnd if current.foreground else None)
                                  or ((before.hwnd if before else None)
                                      != (after.hwnd if after else None))):
                                status, why = "blocked", "Onay sırasında hedef değişti."
                            elif action.kind == "type" and verdict.reason.startswith(policy.CLOSE_LABEL):
                                # Closing can focus a different window. Leave typing to the next step.
                                action = replace(action, kind="click", text="")
                        else:
                            status, why = "declined", "user declined: " + (verdict.reason or action.target)
            if status == "declined":
                # "No" (or no answer) means the user does not want this; asking again and again was
                # the worst part of a run (the same text confirm three times).
                rec(status)
                return False, DECLINED
            if status in ("blocked", "declined"):
                rec(status)
                history.append(f"step {index}: {status}: {why}")
                policy_blocks = policy_blocks + 1 if policy_block else 0
                if policy_blocks >= 3:
                    return False, "Üst üste 3 engellenen eylem"
                stuck += 1
                if stuck >= STUCK_LIMIT:
                    return False, STUCK
                continue

            if self._stop.is_set():
                return False, STOPPED
            current_front = self.world.snapshot().foreground
            if ((current_front.hwnd if current_front else None) != (ctx.foreground.hwnd if ctx.foreground else None)):
                why = "Eylemden önce ön plandaki pencere değişti."
                rec("blocked")
                history.append(why)
                stuck += 1
                if stuck >= STUCK_LIMIT:
                    return False, STUCK
                continue
            self.events.emit("step", index=index, label=self._label(action),
                             target={"x": screen_xy[0], "y": screen_xy[1]} if screen_xy else None)
            if action.kind == "type":
                if screen_xy is not None:
                    self.execute(replace(action, kind="click", text=""), screen_xy)
                    self.sleep(0.35)
                if self._stop.is_set():
                    return False, STOPPED
                refreshed = policy.check(action, self._policy_context(said, last_typed, goal, None))
                if refreshed.kind == "block":
                    why = ((f"clicked {_hit_label(hit)}. Typing blocked. " if screen_xy is not None else "")
                           + refreshed.reason)
                    rec("blocked")
                    history.append(f"step {index}: blocked: {why}")
                    policy_blocks += 1
                    if policy_blocks >= 3:
                        return False, "Üst üste 3 engellenen eylem"
                    continue
                last_typed = action.text
                self.execute(action, None)
            else:
                self.execute(action, screen_xy)
            policy_blocks = stuck = 0
            if click_key is not None:
                click_keys[index] = click_key
            description = self._describe(action, hit, screen_xy is not None)
            if action.kind in actions.POINTER or (action.kind == "type" and screen_xy is not None):
                why = description
            rec(status)
            prev_frame, prev_image = snap.frame, now_image
            pending = f"step {index}: {description} | expected: {expectation}"
            enter = action.kind == "hotkey" and "enter" in action.keys or (
                action.kind == "type" and executor.should_press_enter(action))
            self._settle(enter, screen_xy)
            self._note_task_window()
        return False, "Adım sınırı aşıldı"

    @staticmethod
    def _dead_loop(action: Action, recent: list[StepRecord]) -> bool:
        sig = _signature(action)
        return sum(r.action is not None and (r.status in ("executed", "confirmed") or r.reason == REPEATED)
                   and _signature(r.action) == sig for r in recent) >= 4

    def _settle(self, enter: bool, screen_xy) -> None:
        """Wait until the screen stops changing after an action (window opening, page loading).

        Fixed sleeps made the model look at half-opened windows and click again (e.g. a taskbar icon
        toggling Spotify open/closed). Wait at least 0.35 s, then until frames stay unchanged for
        0.3 s; give up after 4 s (6 s after Enter or a taskbar click, where apps/pages load).
        """
        if self.sleep is not time.sleep or self.world is None:  # tests inject a fake sleep
            self.sleep(2.0 if enter else 0.9)
            return
        taskbar = bool(screen_xy) and screen_xy[1] > screen.size()[1] - 60
        limit = 6.0 if (enter or taskbar) else 4.0
        t0 = time.monotonic()
        time.sleep(0.35)
        last, stable_since = None, time.monotonic()
        while time.monotonic() - t0 < limit and not self._stop.is_set():
            frame = self.world.snapshot().frame
            if frame is not None:
                th = frame.convert("L").resize((96, 54))
                if last is not None and sum(abs(a - b) for a, b in zip(th.getdata(), last.getdata())) / (96 * 54) > 0.6:
                    stable_since = time.monotonic()
                last = th
            if time.monotonic() - stable_since >= (0.6 if taskbar else 0.3):
                break
            time.sleep(0.05)
