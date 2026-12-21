"""LocalDive service: LLM + Speech + Agent + WebSocket server (ws://127.0.0.1:ws_port)."""
from __future__ import annotations

import asyncio
import collections
import json
import logging
import re
import sys
import threading
import time
from functools import partial
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from . import protocol as P
from .agent import executor
from .config import ROOT, Settings, load_settings, save_settings
from .intent import Route, answer, covers, detect_language, route, stop_requested
from .llm import LLM, LLMError, nvidia_gpu
from .remote import gateway_url
from .tools import tool_label
from .learning import reflect, select
from .learning.store import Store
from .speech import WAKE, is_hallucination, wake_split as _speech_wake_split
import difflib

log = logging.getLogger("localdive.service")
LISTEN_WINDOW_S = 8.0
# Speech that starts this soon after a voice command ended is the rest of the same sentence
# ("ChatGPT ara, web sitesine gir … ve merhaba mesajını gönder").
CONTINUE_S = 2.5
STOPPED_TEXT = "Kullanıcı durdurdu"
SESSION_SIZE = 8
# Words that point back at an earlier command; without one the pilot gets no history (it mistook old commands and
# recipes for steps it had just done and thought for 19 s).
REFERENCE = re.compile(r"\b(?:onu|onun|ona|onlar\w*|bunu|bunun|buna|bunlar\w*|şunu|aynı\w*|tekrar\w*|yine|önceki\w*|demin\w*|az önce|"
                       r"sonraki\w*|diğer\w*|öbür\w*|devam|ikinci\w*|üçüncü\w*|dördüncü\w*|sonuncu\w*|"
                       r"it|that|them|those|same|again|previous|last|next|other|second|third|continue)\b", re.I)
BROWSERS = {"chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "chromium"}
BROWSER_SITES = {"youtube": "youtube.com", "gmail": "mail.google.com", "spotify": "spotify.com"}


def _foreground_scope(snapshot) -> tuple[str, str | None]:
    window = next((window for window in snapshot.windows if window.focused), None)
    if window is None:
        return "", None
    app = window.process.casefold()
    if app.removesuffix(".exe") not in BROWSERS:
        return app, None
    title = re.sub(r"\s+[-–—]\s+(?:google chrome|microsoft edge|mozilla firefox|brave|opera|vivaldi|chromium)\b.*$",
                   "", window.title.casefold())
    # Search trailing title labels first (for example, "Video adı - YouTube").
    for label in reversed(re.split(r"\s+[-–—|]\s+", title)):
        if label.strip() in BROWSER_SITES:
            return app, BROWSER_SITES[label.strip()]
        host = re.search(r"(?:https?://|^)([a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,})(?=$|[\s/:?#])",
                         label.strip())
        if host:
            return app, host[1].removeprefix("www.")
    for name, host in BROWSER_SITES.items():
        if re.search(rf"\b{re.escape(name)}\b", title):
            return app, host
    return app, None


def _default_browser() -> str | None:
    try:
        from .tools.apps import default_browser
        return default_browser()
    except Exception:
        return None


LANGUAGE_MODES = {"tr": ("tr", "en"), "en": ("en",)}


def language_mode(settings) -> str:
    return "en" if tuple(settings.languages) == ("en",) else "tr"


def wake_split(text: str) -> tuple[bool, str]:
    """speech.wake_split: the best-matching wake phrase wins, so "Hey Local Dive, aç" -> "aç".
    (A shortest-match version here split it into "Hey Local" + "Dive, aç".)"""
    return _speech_wake_split(text)


def is_stop_phrase(text: str, task_running: bool = False) -> bool:
    ok, rest = wake_split(text)
    return stop_requested(text, task_running) or (ok and stop_requested(rest, task_running))


class DoubleEsc:
    """Edge detector: True when Esc is pressed twice within `window` seconds."""

    def __init__(self, window: float = 1.0):
        self.window, self.down, self.last = window, False, None

    def feed(self, pressed: bool, now: float) -> bool:
        if now < executor.injecting_until:
            self.down = pressed
            return False
        fired = False
        if pressed and not self.down:
            if self.last is not None and now - self.last <= self.window:
                fired, self.last = True, None
            else:
                self.last = now
        self.down = pressed
        return fired


def _esc_pressed() -> bool:
    import ctypes
    return bool(ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000)


class Service:
    def __init__(self, settings: Settings, llm, speech_factory: Callable, agent_factory: Callable,
                 store=None, esc_probe: Callable[[], bool] | None = None, gpu_probe: Callable = nvidia_gpu,
                 save: Callable = save_settings, status_interval: float = 2.0, host: str = "127.0.0.1",
                 port: int | None = None, store_executor: ThreadPoolExecutor | None = None,
                 metrics_path=None):
        self.settings, self.llm, self.store = settings, llm, store
        self._store_executor = store_executor
        self.gpu_probe, self.save, self.status_interval = gpu_probe, save, status_interval
        self.host, self.port = host, settings.ws_port if port is None else port
        self.esc_probe = esc_probe
        self._metrics_path = Path(metrics_path) if metrics_path is not None else ROOT / "logs" / "metrics.jsonl"
        self._metrics_lock = threading.Lock()
        self._metrics: dict | None = None
        self._history: collections.deque[dict] = collections.deque(maxlen=12)
        self._cancelled = threading.Event()
        self._task_active = False
        self.agent = agent_factory(self)  # self is the EventSink
        self._lock = threading.RLock()
        self._state = P.BOSTA
        self._busy = False
        self._paused = False
        self._gaze = None
        self._queue: collections.deque[tuple[str, float]] = collections.deque()
        self._pending_confirms: set[str] = set()
        self._listen_until = 0.0
        self._wake_listen = False
        self._last_voice_cmd: tuple[str, float] | None = None
        self._prev_command = ""
        # Short session memory: the latest commands and what came of them, for the router and the agent.
        self._session: collections.deque[str] = collections.deque(maxlen=SESSION_SIZE)
        self._outcome = ""
        self._last_latency = 0
        self._last_step_t: float | None = None
        self._running = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: dict = {}
        self._ready = threading.Event()
        self._stop_evt: asyncio.Event | None = None
        self._threads: list[threading.Thread] = []
        self._worker_thread: threading.Thread | None = None
        self.speech = speech_factory(settings, self._on_partial, self._on_final, lambda lvl: None)

    # ------------------------------------------------------------------ outgoing
    def _send(self, msg: dict) -> None:
        loop = self._loop
        if loop is None:
            return
        data = P.dumps(msg)

        def put():
            for q in list(self._clients.values()):
                q.put_nowait(data)
        try:
            loop.call_soon_threadsafe(put)
        except RuntimeError:
            pass

    def _set_state(self, state: str) -> None:
        with self._lock:
            if state == self._state:
                return
            self._state = state
        self._send({"type": P.STATE, "state": state})

    @property
    def state(self) -> str:
        return self._state

    def status_msg(self) -> dict:
        remote = self.settings.role in ("client", "host")
        health = self.llm.remote_health() if remote else {}
        if remote:
            used, total = health.get("gpu_used_mb", 0), health.get("gpu_total_mb", 0)
            server = {"ready": "ready", "loading": "loading", "unloaded": "loading"}.get(
                health.get("models"), "offline")
        else:
            used, total = self.gpu_probe()
            server = "ready"
        return {"type": P.STATUS, "model": health.get("model", self.settings.model),
                "latency_ms": int(self._last_latency), "gpu_used_mb": used, "gpu_total_mb": total,
                "language": language_mode(self.settings), "role": self.settings.role, "server": server}

    # ------------------------------------------------------------------ EventSink (called from agent thread)
    def _publish_gaze(self, gaze):
        if gaze["phase"] == "rest":
            self._send(gaze)
        elif not self._paused and not self._cancelled.is_set() and self._state != P.ONAY:
            self._set_state(P.DUSUNUYOR)
            self._send(gaze)

    def emit(self, type: str, **payload) -> None:
        now = time.monotonic()
        if type == "plan":
            self._send({"type": P.PLAN, "steps": list(payload.get("steps", [])), "current": payload.get("current", 0)})
        elif type == P.GAZE:
            gaze = {"type": P.GAZE, **payload}
            with self._lock:
                if not self._cancelled.is_set():
                    self._gaze = gaze if gaze["phase"] != "rest" else None
                    self._publish_gaze(gaze)
        elif type == P.RING:
            with self._lock:
                if not self._paused and not self._cancelled.is_set():
                    self._send({"type": P.RING, **payload})
        elif type == "step":
            if self._metrics is not None and self._metrics["t_first_action"] is None:
                self._metrics["t_first_action"] = now
            if self._last_step_t is not None:
                self._last_latency = (now - self._last_step_t) * 1000
            self._last_step_t = now
            with self._lock:
                self._back_from_confirm()
                if self._gaze is not None and not self._paused and not self._cancelled.is_set():
                    self._set_state(P.UYGULUYOR)
                self._gaze = None
                step = {"type": P.STEP, "index": payload.get("index", 0), "label": payload.get("label", ""),
                        "target": payload.get("target")}
                if "ring" in payload:
                    if self._paused or self._cancelled.is_set():
                        return
                    step["ring"] = payload["ring"]
                step.update({key: payload[key] for key in ("caption", "detail") if payload.get(key)})
                self._send(step)
        elif type == "confirm":
            rid = payload["id"]
            with self._lock:
                self._pending_confirms.add(rid)
            self._set_state(P.ONAY)
            timeout = payload.get("timeout_s", self.settings.confirm_timeout_s)
            self._send({"type": P.CONFIRM, "id": rid, "kind": payload.get("kind", "action"),
                        "label": payload.get("label", ""), "text": payload.get("text"),
                        "timeout_s": timeout})
            timer_s = timeout if self.settings.engine == "pilot" else self.settings.confirm_timeout_s
            t = threading.Timer(float(timer_s), self._confirm_timeout, (rid,))
            t.daemon = True
            t.start()
        elif type == "error":
            self._send({"type": P.ERROR, "message": payload.get("message", "")})

    def _confirm_timeout(self, rid: str) -> None:
        with self._lock:
            if rid not in self._pending_confirms:
                return
            self._pending_confirms.discard(rid)
        self.agent.answer_confirm(rid, False)
        self._back_from_confirm()

    def _back_from_confirm(self) -> None:
        with self._lock:
            if self._state == P.ONAY and not self._pending_confirms and self._busy:
                self._state = P.DURAKLATILDI if self._paused else P.UYGULUYOR
                st = self._state
            else:
                return
        self._send({"type": P.STATE, "state": st})

    # ------------------------------------------------------------------ speech
    def _on_partial(self, text: str) -> None:
        # Only the wake word (or the follow-up window after a reply) opens listening. Other speech,
        # a video playing in the background, or a Whisper hallucination never does.
        if is_hallucination(text):
            return
        wake, cmd = wake_split(text)
        with self._lock:
            active = self._busy
            listening = time.monotonic() < self._listen_until
        if active and wake:
            self._wake_during_run()
            return
        if active or not (wake or listening):
            return
        if wake and not active:
            self._listen_until = time.monotonic() + LISTEN_WINDOW_S
            self._set_state(P.DINLIYOR)
        self._send({"type": P.TRANSCRIPT, "text": cmd if wake else text, "final": False})

    def _on_final(self, text: str, secs: float = 0.0) -> None:
        try:
            self._handle_final(text, secs)
        except Exception:
            log.exception("on_final failed")

    def _wake_during_run(self) -> None:
        """The wake word while a run is going means "stop, I'm talking to you": stop now and listen."""
        with self._lock:
            if not self._busy:
                return
            self._listen_until = time.monotonic() + LISTEN_WINDOW_S
            self._wake_listen = True
        log.info("wake word during run: stopping and listening")
        self.stop()

    def _continuation(self, text: str, started: float) -> str | None:
        last = self._last_voice_cmd
        if last is None or not 0.0 <= started - last[1] < CONTINUE_S:
            return None
        return f"{last[0].rstrip()} {text.strip()}"

    def _handle_final(self, text: str, secs: float = 0.0) -> None:
        # The speech callback provides duration; its arrival is the endpoint time available here.
        now = time.monotonic()
        if is_hallucination(text):
            log.info("ignored hallucination: %r", text)
            return
        wake, cmd = wake_split(text)
        with self._lock:
            active = self._busy
            listening = now < self._listen_until
        merged = None if wake or is_stop_phrase(text, True) else self._continuation(text, now - secs)
        if merged:
            log.info("continuation: %r", merged)
            self._last_voice_cmd = (merged, now)
            if active:
                self._interrupt(merged, now)
            else:
                self._send({"type": P.TRANSCRIPT, "text": merged, "final": True})
                self.submit(merged, now)
            return
        if active:
            # While a run is going, speech without the wake word is ignored (background, talking to
            # someone else). "Dur" stops; "LocalDive" stops and listens; "LocalDive, <command>"
            # replaces the current run.
            if is_stop_phrase(text, self._task_active):
                self._voice_stop(now)
            elif wake and cmd.strip():
                self._last_voice_cmd = (cmd.strip(), now)
                self._interrupt(cmd.strip(), now)
            elif wake:
                self._wake_during_run()
            else:
                log.info("ignored during run: %r", text)
            return
        if wake and not cmd.strip():
            if not active:
                self._listen_until = now + LISTEN_WINDOW_S
                self._set_state(P.DINLIYOR)
            return
        if not wake and not listening:
            return
        cmd = (cmd if wake else text).strip()
        if cmd:
            self._listen_until = 0.0
            self._last_voice_cmd = (cmd, now)
            log.info("command: %r", cmd)
            self._send({"type": P.TRANSCRIPT, "text": cmd, "final": True})
            self.submit(cmd, now)

    def _interrupt(self, cmd: str, speech_end: float) -> None:
        log.info("interrupt with: %r", cmd)
        self._send({"type": P.TRANSCRIPT, "text": cmd, "final": True})
        self.stop()  # cancels the run and clears the queue
        with self._lock:
            if self._busy:
                self._queue.append((cmd, speech_end))
            else:
                self._start_worker((cmd, speech_end))

    # ------------------------------------------------------------------ runs
    def submit(self, cmd: str, speech_end: float | None = None) -> None:
        started = time.monotonic() if speech_end is None else speech_end
        with self._lock:
            if self._busy:
                if is_stop_phrase(cmd, self._task_active):
                    self._voice_stop(started)
                    return
                self._queue.append((cmd, started))
                self._send({"type": P.QUEUED, "text": cmd})
            else:
                self._start_worker((cmd, started))

    def _start_worker(self, item: tuple[str, float]) -> None:
        # Caller holds _lock so the watchdog cannot see a worker before it starts.
        self._busy = True
        self._cancelled.clear()
        try:
            self._worker_thread = threading.Thread(target=self._worker, args=(item,), daemon=True, name="agent-run")
            self._worker_thread.start()
        except BaseException:
            self._reset_run()
            raise

    def _reset_run(self) -> None:
        # Caller holds _lock so the idle notification precedes any new run.
        self._busy = self._paused = False
        self._gaze = None
        self._task_active = False
        self._worker_thread = None
        self._pending_confirms.clear()
        # Stopped by the wake word: the island shows that LocalDive is listening for the next command.
        self._state = P.DINLIYOR if self._wake_listen and time.monotonic() < self._listen_until else P.BOSTA
        self._wake_listen = False
        self._send({"type": P.STATE, "state": self._state})

    def _worker(self, item: tuple[str, float]) -> None:
        try:
            while True:
                self._last_step_t = None
                try:
                    self._route_command(*item)
                except BaseException as e:
                    log.exception("Görev çalıştırılamadı")
                    self._send({"type": P.ERROR, "message": getattr(e, "message", None) or str(e)
                                or "Görev çalıştırılamadı"})
                with self._lock:
                    if not self._queue:
                        self._reset_run()
                        return
                    self._pending_confirms.clear()
                    self._paused = False
                    self._task_active = False
                    self._cancelled.clear()
                    self._set_state(P.BOSTA)
                    item = self._queue.popleft()
        except BaseException:
            log.exception("Görev iş parçacığı beklenmedik biçimde sonlandı")
        finally:
            with self._lock:
                if self._worker_thread is threading.current_thread():
                    self._reset_run()
                    if self._queue:
                        self._start_worker(self._queue.popleft())

    def _record_metrics(self, metrics: dict) -> None:
        metrics["t_done"] = time.monotonic()
        try:
            with self._metrics_lock:
                self._metrics_path.parent.mkdir(parents=True, exist_ok=True)
                with self._metrics_path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(metrics) + "\n")
        except OSError:
            log.exception("Ölçümler kaydedilemedi")

    def _voice_stop(self, speech_end: float) -> None:
        self._send({"type": P.INTENT, "intent": "stop", "label": "Durdur"})
        done = time.monotonic()
        self.stop()
        self._record_metrics({"intent": "stop", "t_speech_end": speech_end, "t_route_done": done,
                              "t_first_action": None})

    def _route_command(self, cmd: str, speech_end: float) -> None:
        if self.settings.role in ("client", "host") and (error := self.llm.remote_error()):
            raise LLMError(error)
        metrics = dict(intent=None, t_speech_end=speech_end, t_route_done=None, t_first_action=None)
        self._metrics = metrics
        try:
            with self._lock:
                if not self._cancelled.is_set():
                    self._set_state(P.DUSUNUYOR)
            begin = getattr(self.agent, "begin_command", None)
            if callable(begin):
                begin()
            world = getattr(self.agent, "world", None)
            snapshot = world.snapshot() if world is not None else None
            foreground = getattr(snapshot, "foreground", None)
            if foreground is None:
                foreground = next((w for w in getattr(snapshot, "windows", ()) if w.focused), None)
            routing_context = {
                "foreground_title": foreground.title if foreground else "",
                "foreground_app": getattr(foreground, "process", "") if foreground else "",
                "previous_command": self._prev_command,
                "recent": list(self._session),
            }
            if self.settings.engine == "pilot":
                routing_context["engine"] = "pilot"
            else:
                routing_context["default_browser"] = _default_browser()
            warm = getattr(self.agent, "warm", None) if self.settings.engine == "pilot" else None
            if warm is not None:
                warm(cmd, self._session_note(cmd))
            decision = route(cmd, self.llm, routing_context)
            if decision.intent == "task":
                self._prev_command = cmd
            elif warm is not None:
                self.agent.cool()
            metrics.update(intent=decision.intent, t_route_done=time.monotonic())
            with self._lock:
                if self._cancelled.is_set():
                    return
                self._task_active = decision.intent == "task"
                label = {"chat": "Sohbet", "question": "Soru", "clarify": "Açıklama",
                         "task": f"Görev: {cmd}", "stop": "Durdur"}[decision.intent]
                self._send({"type": P.INTENT, "intent": decision.intent, "label": label})
            self._outcome = ""
            if decision.intent == "stop":
                self.stop()
            elif decision.intent == "task":
                self._run_task(decision, cmd)
            else:
                self._reply(decision, cmd, metrics)
        finally:
            self._remember(cmd)
            self._metrics = None
            self._record_metrics(metrics)

    def _remember(self, cmd: str) -> None:
        outcome = "durduruldu" if self._cancelled.is_set() else (self._outcome or "bitti")
        front = ""
        world = getattr(self.agent, "world", None)
        try:
            window = next((w for w in world.snapshot().windows if w.focused), None) if world else None
            front = f"; öndeki pencere: {window.title[:60]}" if window else ""
        except Exception:
            pass
        self._session.append(f"{time.strftime('%H:%M')} \"{cmd[:120]}\" → {outcome[:140]}{front}")

    def _session_note(self, command: str | None = None) -> str:
        if not self._session or (command is not None and not REFERENCE.search(command)):
            return ""
        return ("\nRecent commands in this session (oldest first; use them to understand references like "
                "'the third one', 'that', 'the same'):\n- " + "\n- ".join(self._session))

    def _reply(self, decision: Route, cmd: str, metrics: dict) -> None:
        reply = decision.reply
        if decision.intent == "question" or not reply:
            reply = answer(self.llm, cmd, list(self._history), decision.creative)
        if not reply:
            return
        lang = decision.lang or detect_language(cmd)
        with self._lock:
            if self._cancelled.is_set():
                return
            self._history.extend(({"role": "user", "content": cmd}, {"role": "assistant", "content": reply}))
            self._send({"type": P.REPLY, "text": reply, "lang": lang})
            self._outcome = "cevap: " + reply[:100]
            # A short follow-up may come without the wake word. It is a new request, not the rest
            # of the answered one.
            self._listen_until = time.monotonic() + LISTEN_WINDOW_S
            self._last_voice_cmd = None

    def _run_task(self, decision: Route, said_text: str) -> None:
        # The agent works from the user's own words. The router's paraphrase is only a hint (it once
        # turned "ChatGPT'ye merhaba, benim adım LocalDive mesajını gönder" into "LocalDive mesajını gönder").
        task = said_text
        hint = (decision.task_text or "").strip()
        if hint and hint.casefold().strip(" .") != said_text.casefold().strip(" ."):
            task += f"{P.HINT}{hint})"
        pilot = self.settings.engine == "pilot"
        calls = [] if pilot else decision.tool_calls
        if decision.creative:
            draft = answer(self.llm, said_text, list(self._history), creative=True)
            if not draft:
                raise ValueError("Yazılacak metin oluşturulamadı.")
            if any(call["name"] == "type_text" for call in calls):
                calls = [{"name": "type_text", "args": {"text": draft}} if call["name"] == "type_text"
                         else call for call in calls]
            else:
                # Vision must determine where in the workflow typing belongs.
                calls = []
            task += "\nYazılacak metni aynen kullan (JSON dizesi): " + json.dumps(draft, ensure_ascii=False)
        with self._lock:
            if self._cancelled.is_set():
                return
            self._set_state(P.UYGULUYOR)
        run_tools = None if pilot else getattr(self.agent, "run_tools", None)
        if decision.needs_vision:
            # The agent that sees the screen types; typing blind first would type the text twice.
            calls = [call for call in calls if call["name"] != "type_text"]
        if calls and run_tools is not None:
            # Tools finish the run only when they cover the whole request ("Spotify'ı aç");
            # otherwise they are a head start ("Spotify'dan Ahmet Kaya çal" opens Spotify, then
            # the vision agent continues from there).
            # A generated draft for type_text is the whole creative request.
            # Tools always run first as a head start; they finish the run only when the router did not ask
            # for the screen and they cover the whole request.
            complete = not decision.needs_vision and (covers(said_text, calls) or (decision.creative and any(
                call["name"] == "type_text" for call in calls)))
            try:
                result = run_tools(calls, said_text)
                if not result.ok and getattr(result, "reason", "") in ("Onay verilmedi.", STOPPED_TEXT):
                    self._outcome = "onay verilmedi" if result.reason == "Onay verilmedi." else "durduruldu"
                    return
                if result.ok:
                    if complete:
                        self._outcome = "yapıldı: " + "; ".join(
                            tool_label(call["name"], call.get("args") or {}) for call in calls)
                        return
                    # Tell the agent what is already done so it does not do it again.
                    task += "\nAlready done before you started: " + "; ".join(
                        tool_label(call["name"], call.get("args") or {}) for call in calls)
                else:
                    log.info("head-start tool failed: %s", result.reason)
                if not result.ok and result.reason.startswith("Adres açma isteği iletildi."):
                    task += "\nİlk araç sonucu: " + result.reason
            except Exception:
                log.exception("Araç çalıştırılamadı")
        if not self._cancelled.is_set():
            if self.store is None:
                note = self._session_note(said_text if pilot else None)
                result = self.agent.run(task, said_text, extra_context=note) if note or pilot else self.agent.run(task, said_text)
            else:
                result = self._run_with_learning(task, said_text)
            if result is not None and hasattr(result, "ok"):
                self._outcome = ("tamamlandı" if result.ok else "olmadı") + f" ({result.reason})"
                with self._lock:
                    if pilot and result.reason and not self._cancelled.is_set():
                        self._send({"type": P.REPLY, "text": result.reason, "lang": decision.lang})

    def _watch_worker(self) -> None:
        with self._lock:
            if self._busy and (self._worker_thread is None or not self._worker_thread.is_alive()):
                log.error("Görev iş parçacığı çalışmıyor, servis sıfırlanıyor")
                self._reset_run()
                if self._queue:
                    self._start_worker(self._queue.popleft())

    def _store_call(self, fn, *args):
        if self._store_executor is not None:
            return self._store_executor.submit(fn, *args).result()
        return fn(*args)

    def _run_with_learning(self, cmd: str, said_text: str) -> None:
        world = getattr(self.agent, "world", None)
        app, site = _foreground_scope(world.snapshot()) if world is not None else ("", None)
        # Lessons and recipes were learned by the classic agent; the pilot took them for its own last steps.
        pilot = self.settings.engine == "pilot"
        lessons = [] if pilot else self._store_call(select.choose, self.store, app, site)

        def context(subgoals: list[str]) -> str:
            items = [lesson.text for lesson in lessons]
            for goal in dict.fromkeys([cmd, *subgoals]):
                for recipe in self._store_call(self.store.recipes_for, goal):
                    if recipe.enabled:
                        actions = " → ".join(
                            "+".join(action.keys) if action.keys else
                            f"{action.kind} ({action.target})" if action.target else action.kind
                            for action in recipe.actions
                        )
                        items.append(f"Tarif [{goal}]: {actions}")
            lessons_text = ("Öğrenilmiş dersler (mevcut ekrana ve isteğe uygunsa kullan):\n- "
                            + "\n- ".join(items)) if items else ""
            return (lessons_text + self._session_note()).strip()

        if self._cancelled.is_set():
            return None
        extra = self._session_note(said_text) if pilot else context
        result = self.agent.run(cmd, said_text, extra_context=extra)

        def record():
            run_id = self.store.record_run(cmd, result)
            self.store.record_outcome([lesson.id for lesson in lessons], run_id, result.ok, len(result.steps))
            self.store.update_statuses()
            return run_id

        run_id = self._store_call(record)
        if not pilot:
            threading.Thread(target=self._reflect_run, args=(result, run_id, app, site),
                             daemon=True, name="reflect-run").start()
        return result

    def _reflect_run(self, result, run_id: int, app: str, site: str | None) -> None:
        try:
            for mistake in reflect.find_mistakes(result.steps):
                last = mistake.steps[-1]
                # The undo is part of the mistake signal; look for a correction after it.
                end = last.index + (mistake.kind == "undo_after_click")
                fix = next((step for step in result.steps if step.index > end and step.subgoal == last.subgoal
                            and step.action is not None and step.action.kind not in {"done", "fail"}
                            and step.status in {"executed", "confirmed"} and step.screen_changed is True), None)
                if fix is None:
                    continue
                mistake.app, mistake.site = app, site or ""
                try:
                    text = reflect.write_lesson(self.llm, mistake, fix).strip()
                    if text:
                        self._store_call(self.store.add_lesson, text, {"app": app, "site": site}, run_id)
                except Exception:
                    log.exception("Ders yazılamadı")
        except Exception:
            log.exception("Çalıştırma incelenemedi")

    def stop(self) -> None:
        log.info("stop requested")
        with self._lock:
            self._cancelled.set()
            self._queue.clear()
            self._paused = False
            self._gaze = None
            self._send({"type": P.GAZE, "x": 0, "y": 0, "certain": False, "phase": "rest"})
        self.agent.stop()

    def pause(self) -> None:
        with self._lock:
            self._paused = True
        if hasattr(self.agent, "pause"):
            self.agent.pause()
        self._set_state(P.DURAKLATILDI)

    def resume(self) -> None:
        with self._lock:
            self._paused = False
            self._set_state(P.UYGULUYOR if self._busy else P.BOSTA)
            if self._gaze is not None:
                self._publish_gaze(self._gaze)
        if hasattr(self.agent, "resume"):
            self.agent.resume()

    def set_language(self, mode: str) -> None:
        """'tr': Turkish with English words/sentences allowed; 'en': English only."""
        if mode not in LANGUAGE_MODES:
            return
        self.settings.languages = LANGUAGE_MODES[mode]
        speech_settings = getattr(self.speech, "settings", None)
        if speech_settings is not None and speech_settings is not self.settings:
            speech_settings.languages = LANGUAGE_MODES[mode]
        try:
            self.save(self.settings)
        except Exception:
            log.exception("Ayarlar kaydedilemedi")
        self._send(self.status_msg())

    def set_model(self, name: str) -> None:
        try:
            self.llm.switch_model(name)
            self.settings.model = name
            self.save(self.settings)
        except Exception as e:
            self._send({"type": P.ERROR, "message": getattr(e, "message", None) or str(e)})
            return
        self._send(self.status_msg())

    # ------------------------------------------------------------------ incoming
    def handle_message(self, msg: dict) -> dict | None:
        """Returns a direct reply for the requesting client (or None)."""
        t = msg.get("type")
        if t == P.COMMAND:
            text = str(msg.get("text", "")).strip()
            if text:
                self._send({"type": P.TRANSCRIPT, "text": text, "final": True})
                self.submit(text)
        elif t == P.CONFIRM_ANSWER:
            rid = str(msg.get("id", ""))
            with self._lock:
                self._pending_confirms.discard(rid)
            self.agent.answer_confirm(rid, bool(msg.get("ok")))
            self._back_from_confirm()
        elif t == P.STOP:
            self.stop()
        elif t == P.PAUSE:
            self.pause()
        elif t == P.RESUME:
            self.resume()
        elif t == "set_language":
            self.set_language(str(msg.get("mode", "")))
        elif t == P.SET_MODEL:
            threading.Thread(target=self.set_model, args=(str(msg.get("name", "")),), daemon=True).start()
        elif t == P.LESSONS:
            items = []
            try:
                if self.store is not None:
                    items = [{"id": lesson.id, "text": lesson.text, "status": lesson.status}
                             for lesson in self._store_call(self.store.list_lessons)]
            except Exception:
                log.exception("lessons")
            return {"type": P.LESSONS, "items": items}
        elif t == "lesson_toggle" and self.store is not None:
            lesson_id, enabled = msg.get("id"), msg.get("enabled")
            if type(lesson_id) is int and isinstance(enabled, bool):
                self._store_call(self.store.set_enabled, lesson_id, enabled)
        return None

    # ------------------------------------------------------------------ websocket server
    async def _handler(self, ws) -> None:
        q: asyncio.Queue = asyncio.Queue()
        self._clients[ws] = q
        q.put_nowait(P.dumps({"type": P.STATE, "state": self._state}))
        q.put_nowait(P.dumps(self.status_msg()))

        async def sender():
            while True:
                await ws.send(await q.get())
        task = asyncio.ensure_future(sender())
        try:
            async for raw in ws:
                msg = P.loads(raw)
                if msg is None:
                    continue
                reply = await asyncio.get_running_loop().run_in_executor(None, self.handle_message, msg)
                if reply:
                    q.put_nowait(P.dumps(reply))
        except Exception:
            pass
        finally:
            task.cancel()
            self._clients.pop(ws, None)

    async def _serve(self) -> None:
        import websockets
        self._stop_evt = asyncio.Event()
        async with websockets.serve(self._handler, self.host, self.port) as server:
            self.port = server.sockets[0].getsockname()[1]
            self._ready.set()
            await self._stop_evt.wait()

    def _server_thread(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._serve())
        finally:
            loop.close()

    def _status_loop(self) -> None:
        while self._running:
            self._watch_worker()
            if self._state == P.DINLIYOR and time.monotonic() > self._listen_until and not self._busy:
                self._set_state(P.BOSTA)
            self._send(self.status_msg())
            time.sleep(self.status_interval)

    def _esc_loop(self) -> None:
        det = DoubleEsc()
        while self._running:
            try:
                if det.feed(bool(self.esc_probe()), time.monotonic()):
                    log.info("Esc Esc -> stop")
                    self.stop()
            except Exception:
                log.exception("esc watcher")
            time.sleep(0.025)

    def start(self, start_speech: bool = True) -> None:
        self._running = True
        specs = [("ws", self._server_thread), ("status", self._status_loop)]
        if self.esc_probe is not None:
            specs.append(("esc", self._esc_loop))
        for name, fn in specs:
            t = threading.Thread(target=fn, daemon=True, name=name)
            t.start()
            self._threads.append(t)
        if not self._ready.wait(10):
            raise RuntimeError("WebSocket sunucusu başlamadı")
        if start_speech:
            self.speech.start()

    def close(self) -> None:
        self._running = False
        try:
            self.speech.stop()
        except Exception:
            pass
        try:
            self.stop()
            if hasattr(self.agent, "close"):
                self.agent.close()
        except Exception:
            pass
        if self._loop and self._stop_evt:
            self._loop.call_soon_threadsafe(self._stop_evt.set)
        for t in self._threads:
            t.join(timeout=3)


def _log_uncaught(exc_type, exc_value, traceback) -> None:
    log.critical("Yakalanmamış servis hatası", exc_info=(exc_type, exc_value, traceback))


def _log_thread_exception(args: threading.ExceptHookArgs) -> None:
    log.critical("İş parçacığında yakalanmamış hata (%s)", args.thread.name if args.thread else "?",
                 exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


def main() -> None:
    (ROOT / "logs").mkdir(exist_ok=True)
    logging.basicConfig(filename=str(ROOT / "logs" / "service.log"), level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sys.stderr = (ROOT / "logs" / "service.stderr.log").open("a", encoding="utf-8", buffering=1)
    sys.excepthook = _log_uncaught
    threading.excepthook = _log_thread_exception

    from .agent.loop import Agent
    from .agent.pilot import Pilot
    from .agent.world import World
    from .speech import Speech

    settings = load_settings()
    llm = LLM(settings, base_url=gateway_url(settings) if settings.role in ("client", "host") else None)
    log.info("starting llm (%s)", settings.model)
    llm.start_background()
    try:
        # Keep SQLite and its thread-local A/B assignments on the same thread.
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="learning-store") as store_executor, World() as world:
            store = store_executor.submit(Store).result()
            engine = Agent
            if settings.engine == "pilot":
                engine = partial(Pilot, trace_dir=ROOT / "logs" / "pilot")
            svc = Service(settings, llm, Speech, lambda ev: engine(llm, settings, ev, world=world),
                          store=store, esc_probe=_esc_pressed, store_executor=store_executor)
            try:
                svc.start()
                log.info("service ready on ws://%s:%s", svc.host, svc.port)
                while True:
                    time.sleep(1)
            finally:
                svc.close()
                store_executor.submit(store.close).result()
    except KeyboardInterrupt:
        pass
    finally:
        llm.stop()


if __name__ == "__main__":
    main()


