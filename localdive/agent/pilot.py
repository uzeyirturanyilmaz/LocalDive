"""Screenshot-driven UI-Venus agent with checked mouse and keyboard actions."""
from __future__ import annotations

import json
import math
import re
import threading
import time
from dataclasses import replace

from . import brake, hands, screen, uia, venus
from .loop import RunControl, STOPPED, _Stopped
from .types import RunResult, StepRecord
from .world import World
from ..motion import travel_s
from ..protocol import HINT
from ..wire import jpeg_url

WALL_CLOCK_S = 3600
DECLINED = "Onay verilmedi; durdum."
UNCHANGED = " Ekranda hiçbir şey değişmedi."
WINDOW_CHANGED = "Ön plandaki pencere değişti. Dizinin kalan adımları uygulanmadı."
POINT_ACTIONS = brake.CLICK | {"mouse_up", "hover"}
LABELS = {
    "click": "Tıkla", "double_click": "Çift tıkla", "triple_click": "Üç kez tıkla",
    "right_click": "Sağ tıkla", "middle_click": "Orta tuşla tıkla", "hover": "İmleci taşı",
    "drag": "Sürükle", "scroll": "Kaydır", "type": "Yaz", "hotkey": "Tuşlara bas",
    "key_down": "Tuşları basılı tut", "key_up": "Tuşları bırak", "mouse_down": "Fare tuşunu basılı tut",
    "mouse_up": "Fare tuşunu bırak", "wait": "Bekle", "note": "Not al",
}
# What the caption beside the cursor says while the action runs.
CAPTIONS = {
    "click": "Tıklıyor", "double_click": "Çift tıklıyor", "triple_click": "Seçiyor", "right_click": "Sağ tıklıyor",
    "middle_click": "Orta tuşla tıklıyor", "hover": "Üzerine geliyor", "drag": "Sürüklüyor", "scroll": "Kaydırıyor",
    "type": "Yazıyor", "hotkey": "Tuşa basıyor", "key_down": "Tuşu basılı tutuyor", "key_up": "Tuşu bırakıyor",
    "mouse_down": "Basılı tutuyor", "mouse_up": "Bırakıyor", "wait": "Bekliyor", "note": "Not alıyor",
}
KEY_NAMES = {"win": "Windows", "pagedown": "Page Down", "pageup": "Page Up",
             "left": "←", "right": "→", "up": "↑", "down": "↓", "space": "Boşluk", "backspace": "Geri"}
THOUGHT = re.compile(r"(<think(?:ing)?>)(.*?)(</think(?:ing)?>)", re.S)
PAIR = r"([0-9]{1,3})\s*,\s*([0-9]{1,3})"
BOX = rf"(?:\(\s*{PAIR}\s*\)|\[\s*{PAIR}\s*\])"
POINT = re.compile(rf"{BOX}|\bx\s*=\s*([0-9]{{1,3}})\s*,\s*y\s*=\s*([0-9]{{1,3}})(?![\w.])", re.I)
ACTION_BOX = re.compile(rf"\s*(?:Sequence\(\s*actions\s*=\s*[\[(]\s*)?"
                        rf"(?:{'|'.join(venus.POINTER)})\(\s*box\s*=\s*{BOX}")
GAZE_INTERVAL = 0.1
KEEP_PICTURES, MAX_PICTURES = 2, 6  # past screenshots left after a clean-up; most in one request
MAX_TOKENS = 22000
LATE_LOOKS = 1  # times per step that a screen which changed after all is looked at again
LATE_PIXELS = 2500  # of 960x540: a menu, a dialog or a new page; not a highlight or a tooltip


def _pair(match):
    return tuple(int(n) for n in match.groups() if n is not None)


def _gaze_point(text, *, partial=False):
    thought, tag, action = text.partition("<action>")
    if tag:
        match = ACTION_BOX.match(action)
        return (_pair(match) if match else None), "act"
    thought = re.split(r"</think(?:ing)?>", thought, maxsplit=1)[0]
    point = None
    for match in POINT.finditer(thought):
        if partial and match.end() == len(text) and match[0][-1].isdigit():
            continue  # A bare y= value can still gain more digits.
        point = _pair(match)
    return point, "think"


def _pixel(frame, x, y):
    return round(x * (frame.width - 1) / 999), round(y * (frame.height - 1) / 999)


def _image(frame):
    return {"type": "image_url", "image_url": {"url": jpeg_url(frame, 92)}}


def _body(feedback="", notes=(), context=""):
    return "\n".join(filter(None, [
        "Notes so far:\n" + "\n".join(notes) if notes else "",
        "Last action: " + feedback if feedback else "",
        context,
    ])) or "Current screenshot."


def _messages(command, history, image, body):
    """The conversation. Everything before the new screenshot stays exactly as it was sent before: the server then
    continues from its cache and reads only the new picture (1 s instead of 3-4 s)."""
    task, mark, hint = command.partition(HINT)
    out = [{"role": "system", "content": venus.SYSTEM_PROMPT.replace("{user_task}", task)}]
    for i, (raw, picture, text) in enumerate([*history, (None, image, body)]):
        out.append({"role": "user", "content": [*([picture] if picture is not None else []),
                                                {"type": "text", "text": text}]})
        if mark and i == 0:  # apart from the first screenshot, which was read before the hint was known
            out.append({"role": "user", "content": [{"type": "text", "text": (mark + hint).strip()}]})
        if raw is not None:
            out.append({"role": "assistant", "content": raw})
    return out


def _compact(history, vision_tokens):
    """Old screenshots leave together, once in a while: every removal makes the server read the rest again."""
    shown = [i for i, item in enumerate(history) if item[1] is not None]
    size = len(venus.SYSTEM_PROMPT) + sum(len(raw) + len(text) for raw, _, text in history)
    if len(shown) < MAX_PICTURES and size / 4 + vision_tokens * (len(shown) + 1) < MAX_TOKENS:
        return
    for i in shown[:-KEEP_PICTURES]:
        history[i][1] = None
    if size > 4 * (MAX_TOKENS - vision_tokens * (MAX_PICTURES - 1)):
        for item in history[:-KEEP_PICTURES]:
            item[0] = THOUGHT.sub(
                lambda m: m[1] + re.split(r"(?<=[.!?])\s+|\n+", m[2].strip())[-1] + m[3], item[0])


def _plain_name(name):
    """The visible label of a clicked element, without class-like names ("DesktopWindowXamlSource", "CoreInput"):
    the second look once took such a name for the project code the user had asked about."""
    return "" if re.fullmatch(r"(?:[A-ZÇĞİÖŞÜ][a-zçğıöşü0-9]+){2,}", name or "") else (name or "")


def _window_id(window):
    return window.hwnd if window else None


def _detail(action, name, focused):
    """The second half of the caption. Dictated text is left out: the field may be a password."""
    if action.kind in {"hotkey", "key_down", "key_up"}:
        return " + ".join(KEY_NAMES.get(key, key.capitalize()) for key in action.keys or ())
    if action.kind == "type":
        name = _plain_name(getattr(focused, "name", ""))
    return name[:60]


class _ScreenMoved(Exception):
    """The screen changed before the model had said anything about the old picture."""


class Pilot(RunControl):
    def __init__(self, llm, settings, events, world=None, confirm_timeout=None, *, input_device=None,
                 hit_test=None, focused=None, is_dialog=None, cursor_pos=None, trace_dir=None):
        super().__init__()
        self.llm, self.settings, self.events = llm, settings, events
        self.world, self._owns_world = world, False
        self._trace_dir, self._trace_path = trace_dir, None
        self._known_windows: set[int] | None = None  # windows open before this task
        self.confirm_timeout = confirm_timeout
        self.hands = input_device if input_device is not None else hands.Hands(self._stop)
        self.hit_test = hit_test or uia.element_at
        self.focused = focused or brake.focused_element
        self.is_dialog = is_dialog or uia.is_dialog_foreground
        self.cursor_pos = cursor_pos or hands.cursor
        self._gaze_last = None
        self._gaze_time = -math.inf
        self._arrive_at = -math.inf
        self._warm = None
        self._restless = False

    def begin_command(self):
        self._stop.clear()
        self._resume.set()

    def _picture(self, frame):
        picture = getattr(self.llm, "picture", None)
        return picture(frame) if picture is not None else _image(frame)

    def warm(self, command, context=""):
        """The server reads the first screenshot while the router is still deciding what the command is."""
        if self.world is None or not getattr(self.llm, "remote", False):
            return
        frame = self.world.snapshot().frame
        if frame is None:
            return
        cancel = threading.Event()
        messages = _messages(command, [], self._picture(frame), _body(context=context))

        def read():
            try:
                self.llm.chat(messages, max_tokens=1, thinking=None, thinking_budget=1000, timeout=20, cancel=cancel,
                              own_connection=True)
            except Exception:
                pass  # only a head start

        thread = threading.Thread(target=read, daemon=True, name="pilot-warm")
        self._warm = (frame, thread, cancel)
        thread.start()

    def cool(self):
        """The command was not a task."""
        warm, self._warm = self._warm, None
        if warm is not None:
            warm[2].set()

    def _first_frame(self):
        frame, warm, self._warm = self._frame(), self._warm, None
        if warm is None:
            return frame
        seen, thread, cancel = warm
        if screen.touched(seen, frame):
            cancel.set()
        while thread.is_alive():
            self._wait(0.02)
        return frame if cancel.is_set() else seen

    def stop(self):
        super().stop()
        self.cool()
        self.hands.release()

    def close(self):
        self.stop()
        super().close()

    def _ready(self):
        self._resume.wait()
        if self._stop.is_set():
            raise _Stopped()

    def _wait(self, seconds):
        if self._stop.wait(seconds):
            raise _Stopped()

    def _head_for(self, point):
        """Notes when the cursor on screen reaches the point; the real click waits for it."""
        origin = self._gaze_last or point
        if point != origin:
            self._arrive_at = time.monotonic() + travel_s(math.dist(origin, point), True)
        self._gaze_last = point

    def _emit_gaze(self, point, phase, certain=False):
        if certain:
            self._head_for(point)
        self._gaze_last = point
        self._gaze_time = time.monotonic()
        try:
            self.events.emit("gaze", x=point[0], y=point[1], certain=certain, phase=phase)
        except Exception:
            pass

    def _gaze_chat(self, messages, frame, watch=False):
        """watch: give up with _ScreenMoved when the screen changes before the first word of the answer."""
        spoke, moved, cancel = threading.Event(), threading.Event(), threading.Event()

        def look():
            seen = frame
            while not spoke.wait(0.06) and not self._stop.is_set():
                now = self.world.snapshot().frame
                if now is None or now is seen:
                    continue
                seen = now
                if screen.touched(frame, now, LATE_PIXELS):
                    if not spoke.is_set():
                        moved.set()
                        cancel.set()
                    return

        pending = None
        previous = None
        phase = "think"
        certain = False
        self._wait(max(0, self._gaze_time + GAZE_INTERVAL - time.monotonic()))
        self._emit_gaze(self._gaze_last or self.cursor_pos(), phase)

        def on_text(text):
            nonlocal previous, phase, certain, pending
            spoke.set()
            if self._stop.is_set():
                return
            point, current_phase = _gaze_point(text, partial=True)
            known = point is not None and current_phase == "act"
            if current_phase != phase or known and not certain:
                pending = (_pixel(frame, *point) if known else self._gaze_last, current_phase, known)
            elif current_phase == "think" and point is not None:
                if previous is None or math.dist(point, previous) > 12:
                    pending = (_pixel(frame, *point), current_phase, False)
                else:
                    pending = None
            if pending is not None and time.monotonic() - self._gaze_time >= GAZE_INTERVAL:
                target, phase, certain = pending
                self._emit_gaze(target, phase, certain)
                previous, pending = point, None

        if watch:
            threading.Thread(target=look, daemon=True, name="pilot-watch").start()
        try:
            result = self._chat(messages, max_tokens=2000, thinking=None, thinking_budget=1000, on_text=on_text,
                                **({"cancel": cancel} if watch else {}))
        except _Stopped:
            raise
        except Exception:
            if moved.is_set():
                raise _ScreenMoved() from None
            raise
        finally:
            spoke.set()
        # The final chunk may contain the box just after an earlier gaze update.
        # Publish that target before any step can use it.
        if pending is not None and pending[1] == "act":
            self._wait(max(0, self._gaze_time + GAZE_INTERVAL - time.monotonic()))
            self._emit_gaze(*pending)
        return result

    def _frame(self):
        deadline = time.monotonic() + 2.5
        while (frame := self.world.snapshot().frame) is None:
            if time.monotonic() >= deadline:
                raise RuntimeError("Ekran görüntüsü alınamadı.")
            self._wait(0.05)
        return frame

    def _settle(self, between=False):
        """Wait until the screen is still. between: the next action of a sequence follows, a glance is enough."""
        if between:
            self._wait(0.15)
            return
        deadline = time.monotonic() + 2.5
        self._wait(0.15)
        last = self.world.snapshot().frame
        stable = time.monotonic()
        while time.monotonic() < deadline:
            self._wait(0.05)
            frame = self.world.snapshot().frame
            if frame is None or last is None or frame is not last and screen.touched(last, frame):
                stable = time.monotonic()
            last = frame
            if time.monotonic() - stable >= 0.2:
                self._restless = False
                return
        self._restless = True  # a video, an animation: never still

    def _moved_since(self, before):
        """"Nothing changed" is told to the model only after the screen had a fair chance to react."""
        deadline = time.monotonic() + 0.6
        while not (moved := screen.touched(before, self._frame())) and time.monotonic() < deadline:
            self._wait(0.06)
            if screen.touched(before, self._frame()):
                self._settle()
                return True
        return moved

    def _review(self, action, said, point, previous_click):
        snap = self.world.snapshot()
        foreground = snap.foreground
        hit = self.hit_test(*point) if point is not None and action.kind in brake.CLICK else None
        point_window = self.world.window_at(*point) if point is not None and action.kind in brake.CLICK else None
        focused = self.focused() if action.kind == "type" else None
        clicked = previous_click if previous_click and _window_id(previous_click.window) == _window_id(foreground) else None
        verdict = brake.check(
            action, said, foreground=foreground, point=point, point_window=point_window,
            hit=hit, focused=focused, clicked=clicked, held_keys=self.hands.held_keys,
            dialog=action.kind in brake.CLICK and self.is_dialog(),
            known_windows=self._known_windows,
            blocked_apps={str(a).casefold() for a in self.settings.blocked_apps},
        )
        identity = (_window_id(foreground), _window_id(point_window), hit, focused)
        return verdict, hit, identity

    def _sequence(self, actions, raw, said, records, notes, clicked, frame):
        feedback = []
        refusal = False
        executed = False
        expected = _window_id(self.world.snapshot().foreground)

        terminal = None
        for i, action in enumerate(actions):
            self._ready()
            if _window_id(self.world.snapshot().foreground) != expected:
                feedback.append(WINDOW_CHANGED)
                refusal = True
                break
            if action.kind in {"done", "fail"}:
                terminal = action
                break
            started = time.monotonic()
            point = None
            if action.kind in POINT_ACTIONS:
                point = _pixel(frame, action.x, action.y) if action.x is not None else self.cursor_pos()
            verdict, hit, identity = self._review(action, said, point, clicked)
            name = _plain_name(hit.name) if hit else ""
            status, reason = "executed", ""
            if verdict.kind == "block":
                status, reason = "blocked", verdict.reason
            elif verdict.kind in {"confirm", "confirm_text"}:
                text = action.text if verdict.kind == "confirm_text" else None
                approved = self._ask("text" if text is not None else "action", verdict.reason, text,
                                     timeout=self.confirm_timeout)
                if not approved:
                    if self._stop.is_set():
                        raise _Stopped()
                    status, reason = "declined", DECLINED
                else:
                    self._ready()
                    current, _, target = self._review(action, said, point, clicked)
                    if target != identity:
                        status, reason = "blocked", "Onay sırasında hedef değişti."
                    elif current.kind == "block":
                        status, reason = "blocked", current.reason
                    else:
                        status = "confirmed"
            if status in {"executed", "confirmed"}:
                self._ready()
                if _window_id(self.world.snapshot().foreground) != expected:
                    status, reason = "blocked", WINDOW_CHANGED
            index = len(records) + 1
            label = LABELS[action.kind] + (f" · {name}" if name else "")
            moved = None
            if status in {"executed", "confirmed"}:
                if point is not None:
                    self._head_for(point)
                self.events.emit("step", label=label, index=index,
                                 target={"x": point[0], "y": point[1]} if point else None, ring=False,
                                 caption=CAPTIONS[action.kind], detail=_detail(action, name, identity[3]))
                if action.kind == "note":
                    notes.append(action.text)
                    feedback.append("Not kaydedildi.")
                elif action.kind == "wait":
                    self._wait(1.5)
                    self._settle()
                    feedback.append("Ekranın oturması beklendi.")
                else:
                    before = self._frame()
                    def same_window():
                        return (_window_id(self.world.snapshot().foreground) == expected and
                                (action.kind not in brake.CLICK or
                                 _window_id(self.world.window_at(*point)) == identity[1]))

                    completed = self.hands.execute(
                        action, point, _pixel(frame, *action.end) if action.end else None,
                        same_window=same_window, travel=max(0.12, self._arrive_at - time.monotonic()),
                    )
                    if completed is not False and action.kind in hands.CLICKS:
                        try:
                            self.events.emit("ring", x=point[0], y=point[1], label=label)
                        except Exception:
                            pass
                    more = i < len(actions) - 1 and action.kind != "drag"
                    self._settle(between=more)
                    moved = True if more else self._moved_since(before)
                    if completed is False:
                        status, reason = "blocked", "Hedef pencere değişti. Eylem tamamlanmadı."
                    else:
                        executed = True
                    if completed is not False and action.kind in hands.CLICKS:
                        clicked = (replace(hit, window=self.world.snapshot().foreground) if hit and not hit.window
                                   else hit)
                    elif action.kind not in {"hover", "key_up", "mouse_up"} and not (
                            action.kind == "hotkey" and set(action.keys) == {"ctrl", "a"}):
                        clicked = None
            records.append(StepRecord(index, raw, replace(action, target=name), status, reason,
                                      (time.monotonic() - started) * 1000, moved, 0))
            if status == "declined":
                return "declined", refusal, executed, clicked, None
            if status == "blocked":
                feedback.append("Eylem reddedildi: " + reason)
                refusal = True
                break
            if action.kind not in {"wait", "note"}:
                feedback.append(label + " uygulandı." + (UNCHANGED if moved is False else ""))
            window = _window_id(self.world.snapshot().foreground)
            expected_change = action.kind in hands.CLICKS or action.kind == "mouse_up" or (
                action.kind in {"hotkey", "key_down", "key_up"} and bool({"enter", "win"} & set(action.keys))) or (
                action.kind == "type" and any(c in action.text for c in "\r\n"))
            if window != expected and (i < len(actions) - 1 or not expected_change):
                feedback.append(WINDOW_CHANGED)
                refusal = True
                break
        return "\n".join(feedback), refusal, executed, clicked, terminal

    def _trace(self, **entry):
        """What the model was told, thought and answered, one line per turn; kept on this PC only."""
        if self._trace_path is None:
            return
        try:
            self._trace_path.parent.mkdir(parents=True, exist_ok=True)
            with self._trace_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _second_look(self, command, records):
        """A fresh look when the model says it is done. It gets no history: once the model had planned a rename
        it "saw" the new name on the screen although only the context menu was open."""
        frame = self._frame()
        did = "\n".join(f"- {LABELS.get(r.action.kind, r.action.kind)}"
                        + (f" · {r.action.target}" if r.action.target else "")
                        + (f" at ({r.action.x}, {r.action.y})" if r.action.x is not None else "")
                        + (f": {r.action.text.strip()[:60]}" if r.action.text else "")
                        + (f": {'+'.join(r.action.keys)}" if r.action.keys else "")
                        for r in records if r.status in {"executed", "confirmed"})[-1500:]
        text = (f"Task given by the user: {command.split(chr(10), 1)[0]}\n\nEverything that was really done:\n{did}\n\n"
                "Positions run from (0, 0) top left to (999, 999) bottom right; when several things share a name, they tell which "
                "one was used.\n"
                "Look at the current Windows screen. Was the whole task done? Judge only by the actions listed and what is "
                "visible. An open context menu, an unsaved form or a missing step means it is not done. A page may carry "
                "another title than the user's word for it. Information read earlier on a page that is no longer visible "
                "cannot be judged now: do not count it as missing or wrong. Reply only with JSON: "
                '{"complete": true or false, "why": "one short sentence in Turkish"}')
        try:
            asked = time.monotonic()
            raw, _ = self._chat([{"role": "user", "content": [self._picture(frame), {"type": "text", "text": text}]}],
                                max_tokens=700, thinking=None, thinking_budget=400)
            self._trace(told="second look", seconds=round(time.monotonic() - asked, 2), raw=raw, actions=[])
            answer = json.loads(raw[raw.rindex("{"):raw.rindex("}") + 1])
            return answer["complete"] is not False, str(answer.get("why") or "")
        except _Stopped:
            raise
        except Exception:
            return True, ""  # no usable second opinion: trust the first one

    def _drive(self, command, said, records, context):
        history, notes = [], []
        feedback, previous, repeated, invalid = "", None, 0, 0
        refused = executed = asked_again = second_look = False
        summary = ""
        clicked = None
        looks = 0
        for step in range(self.settings.max_steps):
            self._ready()
            frame = self._first_frame() if step == 0 else self._frame()
            foreground = _window_id(self.world.snapshot().foreground)
            image = self._picture(frame)
            vision_tokens = max(1, frame.width * frame.height // (32 * 32))
            _compact(history, vision_tokens)
            body = _body(feedback, notes, "" if history else context)
            messages = _messages(command, history, image, body)
            asked = time.monotonic()
            try:
                raw, timings = self._gaze_chat(messages, frame, watch=looks < LATE_LOOKS and not self._restless)
            except _ScreenMoved:
                looks += 1
                feedback = feedback.replace(UNCHANGED, "")
                self._trace(told="ekran sonradan değişti", seconds=round(time.monotonic() - asked, 2))
                self._settle()
                continue
            looks = 0
            raw = venus.complete_thought(raw)
            actions = venus.parse(raw)
            self._trace(told=feedback, seconds=round(time.monotonic() - asked, 2), raw=raw,
                        actions=[a.kind for a in actions],
                        **{k: timings[k] for k in ("sent_kb", "first_s") if k in (timings or {})})
            history.append([raw, image, body])
            if not actions:
                invalid += 1
                feedback = "Yanıt geçerli bir eylem değildi. Tek bir geçerli <action> yaz."
                if invalid == 3:
                    return False, "Model art arda üç geçerli eylem üretemedi."
                continue
            invalid = 0
            if len(actions) == 1 and actions[0].kind in {"done", "fail"}:
                terminal = actions[0]
            elif _window_id(self.world.snapshot().foreground) != foreground:
                refused, feedback = True, WINDOW_CHANGED
                continue
            else:
                feedback, blocked, acted, clicked, terminal = self._sequence(actions, raw, said, records, notes, clicked, frame)
                if feedback == "declined":
                    return False, DECLINED
                if blocked or acted:
                    refused = blocked
                executed |= acted
            if terminal is not None:
                if terminal.kind == "fail":
                    return False, terminal.text
                if not refused and executed and not second_look:
                    second_look = True
                    self._settle()
                    complete, seen = self._second_look(command, records)
                    summary = seen if complete else ""
                    if not complete:
                        feedback = (f"Bağımsız kontrol görevin bitmediğini söylüyor: {seen}\n"
                                    "Ekrana yeniden bak. Eksik varsa tamamla, gerçekten bittiyse yeniden Finished de.")
                        continue
                if not refused and executed:
                    return True, terminal.text or summary or "Görev tamamlandı."
                if asked_again:
                    return False, "Görevin tamamlandığını doğrulayamadım. Son eylemler reddedildi veya uygulanmadı."
                asked_again = True
                feedback = (feedback + "\nSon eylem reddedildi veya henüz hiçbir eylem uygulanmadı. "
                            "Ekranı kontrol et, gerekiyorsa başka bir eylem dene.")
                continue
            unchanged = not screen.touched(frame, self._frame())
            repeated = (repeated + 1 if actions == previous else 1) if unchanged else 0
            previous = actions
            if repeated >= 5:
                return False, "Aynı eylemler beş kez tekrarlandı ve ekran değişmedi."
            if repeated >= 3:
                feedback += "\nAynı eylemler tekrarlandı ve ekran değişmedi. Farklı bir yol dene."
        return False, "Adım sınırına ulaşıldı."

    def run(self, command, said_text=None, extra_context=""):
        start = time.monotonic()
        self._gaze_last = None
        self._gaze_time = -math.inf
        records, plan = [], [command.split("\n", 1)[0]]
        timer = threading.Timer(WALL_CLOCK_S, self.stop)
        timer.daemon = True
        timer.start()
        try:
            self._ready()
            if self.world is None:
                self.world, self._owns_world = World().start(), True
            if self._trace_dir is not None:
                for old in sorted(self._trace_dir.glob("*.jsonl"))[:-99]:
                    old.unlink(missing_ok=True)
                self._trace_path = self._trace_dir / f"{time.strftime('%Y%m%d_%H%M%S')}.jsonl"
                self._trace(command=command)
            self._known_windows = {w.hwnd for w in self.world.snapshot().windows}
            self.events.emit("plan", steps=plan.copy(), current=0)
            context = extra_context(plan) if callable(extra_context) else extra_context
            ok, reason = self._drive(command, command if said_text is None else said_text, records, context)
        except _Stopped:
            ok, reason = False, "60 dakikalık süre doldu." if time.monotonic() - start >= WALL_CLOCK_S else STOPPED
        except Exception as exc:
            ok, reason = False, getattr(exc, "message", None) or str(exc)
            self.events.emit("error", message=reason)
        finally:
            timer.cancel()
            if self._gaze_last is not None:
                self._emit_gaze(self._gaze_last, "rest")
            self.hands.release()
        self.events.emit("done", ok=ok, reason=reason)
        return RunResult(ok, reason, command, records, plan, time.monotonic() - start)
