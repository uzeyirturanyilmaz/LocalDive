"""The agent loop: perceive (World snapshot) -> ask the model -> policy -> execute -> feedback."""
from __future__ import annotations

import base64
import io
import itertools
import os
import threading
import time
from typing import Callable, Protocol

from PIL import Image

from . import actions, executor, planner, policy, screen, uia
from .types import Action, RunResult, StepRecord

SENT = (1280, 720)
WALL_CLOCK_S = 300
STOPPED = "Kullanıcı durdurdu"
REPEATED = "Aynı işlem tekrar ediyor; pencere zaten açık olabilir, başka bir yol dene"


def _signature(action: Action) -> tuple:
    target = action.element if action.element is not None else (
        round((action.x or 0) / 15), round((action.y or 0) / 15))
    return action.kind, target, action.text, tuple(action.keys)


class EventSink(Protocol):
    def emit(self, type: str, **payload) -> None: ...


class Agent:
    def __init__(self, llm, settings, events: EventSink, world=None,
                 execute: Callable[[Action, tuple[int, int] | None], None] | None = None,
                 is_dialog: Callable[[], bool] | None = None, sleep: Callable[[float], None] | None = None):
        self.llm, self.settings, self.events = llm, settings, events
        self.world = world
        self._owns_world = False
        self.execute = execute or executor.do
        self.is_dialog = is_dialog or uia.is_dialog_foreground
        self.sleep = sleep or time.sleep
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

    def _ask(self, kind: str, label: str, text: str | None) -> bool:
        rid = f"c{next(self._ids)}"
        ev, box = threading.Event(), []
        with self._lock:
            self._confirms[rid] = (ev, box)
        timeout = self.settings.confirm_timeout_s
        self.events.emit("confirm", id=rid, kind=kind, label=label, text=text, timeout_s=timeout)
        ev.wait(timeout)
        with self._lock:
            self._confirms.pop(rid, None)
        return bool(box and box[0]) and not self._stop.is_set()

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

    def _system(self, task: str, history: list[str], snap, size) -> str:
        wins = "\n".join(
            f"  {i + 1}. '{w.title[:60]}' [{w.process}] {self._rel(w.rect, size)}"
            f"{' (minimized)' if w.minimized else ''}{' (maximized)' if w.maximized else ''}"
            f"{' <- focused' if w.focused else ''}" for i, w in enumerate(snap.windows[:12]))
        els = "\n".join(
            f"  [{e.id}] {e.control_type} '{e.name}' center "
            f"({round(e.center[0] * 1000 / size[0])},{round(e.center[1] * 1000 / size[1])})" for e in snap.elements)
        return (
            f"You control a Windows PC. Task: {task}\nDo exactly ONE action per step, then you will get a new "
            "screenshot. Reply with one valid JSON object, for example "
            '{"thought":"...","action":"click","x":<x of the element>,"y":<y of the element>,"element":0,"text":"","keys":[],"target":"<element name>"} or '
            '{"thought":"...","action":"type","x":0,"y":0,"element":0,"text":"<text to type>","keys":[],"target":"<focused field>"} or '
            '{"thought":"...","action":"hotkey","x":0,"y":0,"element":0,"text":"","keys":["ctrl","l"],"target":"<what it affects>"}. '
            "Look at the screenshot carefully: x,y must point at the actual element you see. Typing goes into the "
            "currently focused field, so click a field before typing into it. "
            "For a website, open it in a new tab with ctrl+t or the address bar; do not switch to or close the "
            "user's other tabs unless asked. "
            "action is one of click, double_click, right_click, type, hotkey, scroll, wait, done, fail. "
            "x and y are 0-1000 relative to the screenshot. If the element you need is in the numbered list below, "
            'you may answer its number as "element" (and x=0,y=0) instead of coordinates; otherwise use "element":0. '
            "Ending typed text with \\n presses Enter. Say done when the task is complete; fail if stuck or a "
            "sign-in/password page appears.\n"
            f"Open windows (top first, coordinates 0-1000):\n{wins or '  (none)'}\n"
            f"Clickable elements of the focused window:\n{els or '  (none)'}\n"
            f"Previous actions (oldest first): {history[-12:]}")

    @staticmethod
    def _png_b64(img: Image.Image) -> str:
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode()

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _describe(a: Action) -> str:
        if a.kind == "type":
            return f"typed '{a.text.strip()}'"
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
            subgoals = planner.plan(self.llm, command)
            self.events.emit("plan", steps=subgoals or [command], current=0)
            context = extra_context(subgoals) if callable(extra_context) else extra_context
            ok, reason = self._steps(command, said, subgoals, records, start, context)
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
                    "Say done when finished.")
        sg, history = 0, []
        prev_frame, pending, last_sig, same, blocked = None, None, None, 0, 0
        last_typed = ""

        def cur_task() -> str:
            if not subgoals:
                return taskbase
            return (taskbase + f"\nOverall plan: {subgoals}\nYou are on sub-goal {sg + 1}/{len(subgoals)}: "
                    f"\"{subgoals[sg]}\". Do only this sub-goal now; say done when THIS sub-goal is complete.")

        for index in range(1, self.settings.max_steps + 1):
            while not self._resume.wait(0.2):  # paused between steps
                start += 0.2
            if self._stop.is_set():
                return False, STOPPED
            if time.monotonic() - start > WALL_CLOCK_S:
                return False, "Süre sınırı aşıldı"
            snap = self.world.snapshot()
            if snap.frame is None:
                snap.frame = screen.capture()
            if os.environ.get("LOCALDIVE_DUMP_FRAMES"):  # debug: save exactly what the model sees
                d = os.path.join(os.environ["LOCALDIVE_DUMP_FRAMES"], time.strftime("%H%M%S"))
                os.makedirs(os.path.dirname(d), exist_ok=True)
                snap.frame.save(f"{d}_step{index:02d}_age{int((time.time() - snap.frame_ts) * 1000)}ms.jpg", quality=80)
            size = snap.frame.size
            img = snap.frame.resize(SENT, Image.Resampling.LANCZOS) if snap.frame.size != SENT else snap.frame
            if pending is not None:
                changed = prev_frame is None or screen.changed(prev_frame, snap.frame)
                history.append(pending + (" -> screen changed" if changed else " -> NO visible change"))
                if records:
                    records[-1].screen_changed = changed
                if changed:
                    same = 0
                elif same >= 1:
                    history.append("warning: repeating the same action does nothing; choose a different action or element")
                pending = None
            prev_frame = snap.frame
            system = self._system(cur_task(), history, snap, size)
            if extra_context:
                system += "\n" + extra_context
            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64," + self._png_b64(img)}},
                    {"type": "text", "text": cur_task()}]},
            ]
            t = time.perf_counter()
            raw, _timings = self.llm.chat(messages, schema=actions.SCHEMA, max_tokens=256)
            lat = (time.perf_counter() - t) * 1000
            if self._stop.is_set():
                return False, STOPPED
            action = actions.parse_action(raw, profile)
            status, why, screen_xy = "executed", "", None

            def rec(st="executed"):
                records.append(StepRecord(index, raw, action, st, why, lat, None, sg))

            if action is None:
                status, why = "blocked", "unparseable action"
            elif action.kind == "done" and subgoals and sg < len(subgoals) - 1:
                history.append(f"sub-goal {sg + 1} done: {subgoals[sg]}")
                sg += 1
                last_sig, same = None, 0
                self.events.emit("plan", steps=subgoals, current=sg)
                rec("executed")
                continue
            elif action.kind in ("done", "fail"):
                rec("executed")
                if action.kind == "done":
                    return True, "Tamamlandı"
                return False, "Model başaramadı" + (f": {action.thought}" if action.thought else "")
            else:
                if action.kind == "type" and not action.text.strip() and action.x and action.y:
                    action.kind = "click"
                # resolve the target against THIS step's snapshot
                if action.kind in actions.POINTER or action.kind == "type":
                    if action.element is not None:
                        el = next((e for e in snap.elements if e.id == action.element), None)
                        if el is None:
                            status, why = "blocked", f"unknown element {action.element}"
                        else:
                            screen_xy = el.center
                    elif (action.x is not None and action.y is not None and 0 <= action.x <= 1000
                          and 0 <= action.y <= 1000 and (action.kind in actions.POINTER or (action.x and action.y))):
                        screen_xy = actions.map_point(action.x, action.y, profile, SENT, size)
                if status != "blocked" and action.kind != "wait":
                    sig = _signature(action)
                    if sum(step.subgoal == sg and step.action is not None and _signature(step.action) == sig
                           for step in records[-5:]) >= 2:
                        status, why = "blocked", REPEATED
                if status != "blocked":
                    verdict = policy.check(action, policy.PolicyContext(said, last_typed, self.is_dialog()))
                    if verdict.kind == "block":
                        status, why = "blocked", verdict.reason
                    elif verdict.kind in ("confirm", "confirm_text"):
                        if verdict.kind == "confirm":
                            okc = self._ask("action", self._label(action), None)
                        else:
                            okc = self._ask("text", self._label(action), action.text)
                        if self._stop.is_set():
                            return False, STOPPED
                        if okc:
                            status = "confirmed"
                        else:
                            status, why = "declined", "user declined: " + (verdict.reason or action.target)
                    if status in ("executed", "confirmed"):
                        sig = _signature(action)
                        same = same + 1 if sig == last_sig else 0
                        last_sig = sig

            if status in ("blocked", "declined"):
                records.append(StepRecord(index, raw, action, status, why, lat, None, sg))
                history.append(f"{status}: {why}")
                blocked = blocked + 1 if status == "blocked" else 0
                if blocked >= 3:
                    return False, "Üst üste 3 engellenen eylem"
                continue

            blocked = 0
            if self._stop.is_set():
                return False, STOPPED
            if action.kind == "type":
                last_typed = action.text
            self.events.emit("step", index=index, label=self._label(action),
                             target={"x": screen_xy[0], "y": screen_xy[1]} if screen_xy else None)
            self.execute(action, screen_xy)
            records.append(StepRecord(index, raw, action, status, why, lat, None, sg))
            pending = f"step {index}: {self._describe(action)} on '{action.target}'"
            enter = action.kind == "hotkey" and "enter" in action.keys or (
                action.kind == "type" and executor.should_press_enter(action))
            self._settle(enter, screen_xy)
        return False, "Adım sınırı aşıldı"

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
