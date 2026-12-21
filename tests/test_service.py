import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from websockets.sync.client import connect

from localdive import service
from localdive.agent import executor
from localdive.agent.types import Action, RunResult, StepRecord
from localdive.learning.store import Lesson, Recipe, Store
from localdive.config import Settings
from localdive.intent import SCHEMA
from localdive.llm import LLMError
from localdive.service import DoubleEsc, Service, is_stop_phrase
from localdive.speech import Speech


class FakeSpeech:
    def __init__(self, settings, on_partial, on_final, on_level):
        self.on_partial, self.on_final = on_partial, on_final
        self.started = False

    def start(self): self.started = True
    def stop(self): pass
    def mute(self, f): pass


class FakeLLM:
    def __init__(self): self.switched = []
    def switch_model(self, n): self.switched.append(n)

    def chat(self, messages, **kwargs):
        return task_route()


def task_route(**overrides):
    data = dict(intent="task", task_text="", confidence=1, lang="tr", creative=False,
                needs_vision=True, tool_calls=[])
    return json.dumps(data | overrides), {}


class FakeAgent:
    def __init__(self, events, mode="plain"):
        self.events, self.mode = events, mode
        self.runs, self.answers, self.stopped = [], [], threading.Event()
        self.release = threading.Event()
        self.started = threading.Event()
        self.paused = False

    def run(self, command, said_text=None, extra_context=""):
        self.runs.append(command)
        self.contexts = getattr(self, "contexts", []) + [extra_context]
        self.stopped.clear()
        self.started.set()
        self.events.emit("plan", steps=["a", "b"], current=0)
        if self.mode == "confirm":
            self.events.emit("confirm", id="c1", kind="action", label="Gönder", text=None, timeout_s=8)
            self.release.wait(5)
        elif self.mode == "block":
            self.events.emit("step", index=1, label="Tıkla", target={"x": 1, "y": 2})
            self.release.wait(5)
        elif self.mode == "llmerror":
            self.events.emit("error", message="Model yeniden başlatılıyor")
        else:
            self.events.emit("step", index=1, label="Tıkla: x", target={"x": 5, "y": 6})
        self.events.emit("done", ok=True, reason="")

    def answer_confirm(self, rid, ok):
        self.answers.append((rid, ok)); self.release.set()

    def stop(self):
        self.stopped.set(); self.release.set()

    def pause(self): self.paused = True
    def resume(self): self.paused = False
    def close(self): pass


def make(mode="plain", *, engine="classic", **kw):
    s = Settings(engine=engine, confirm_timeout_s=0.3)
    holder = {}

    def factory(ev):
        holder["agent"] = FakeAgent(ev, mode)
        return holder["agent"]
    saved = []
    kw.setdefault("metrics_path", service.ROOT / ".cloudex-tmp" / "test-service-metrics.jsonl")
    svc = Service(s, FakeLLM(), FakeSpeech, factory, gpu_probe=lambda: (100, 12000), save=saved.append,
                  status_interval=0.2, port=0, **kw)
    svc.start()
    svc.saved = saved
    return svc, holder["agent"]


class Client:
    def __init__(self, svc):
        self.ws = connect(f"ws://127.0.0.1:{svc.port}")
        self.log = []

    def pump(self, until=lambda m: False, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            try:
                m = json.loads(self.ws.recv(timeout=max(0.05, end - time.time())))
            except TimeoutError:
                break
            self.log.append(m)
            if until(m):
                return m
        return None

    def send(self, **m): self.ws.send(json.dumps(m))
    def states(self): return [m["state"] for m in self.log if m["type"] == "state"]
    def types(self): return [m["type"] for m in self.log]


@pytest.fixture
def svc_plain():
    svc, agent = make()
    yield svc, agent
    svc.close()


def wait(cond, t=3.0):
    end = time.time() + t
    while time.time() < end:
        if cond(): return True
        time.sleep(0.02)
    return False


def test_service_initializes_with_real_speech():
    svc = Service(Settings(), FakeLLM(), Speech, FakeAgent)
    assert isinstance(svc.speech, Speech)

def test_command_flow_events(svc_plain):
    svc, agent = svc_plain
    c = Client(svc)
    c.send(type="command", text="Not Defteri'ni aç")
    c.pump(lambda m: m["type"] == "state" and m["state"] == "bosta" and "uyguluyor" in c.states(), 3)
    t = c.types()
    assert agent.runs == ["Not Defteri'ni aç"]
    assert {"plan", "step", "transcript", "status"} <= set(t)
    assert c.states()[-2:] == ["uyguluyor", "bosta"]
    assert t.index("plan") < t.index("step")
    st = next(m for m in c.log if m["type"] == "status")
    assert st["gpu_total_mb"] == 12000 and st["model"] == "ui-venus-2-9b"


def test_confirm_timeout_cancels():
    svc, agent = make("confirm")
    try:
        c = Client(svc)
        c.send(type="command", text="x")
        c.pump(lambda m: m["type"] == "confirm", 2)
        assert wait(lambda: agent.answers == [("c1", False)], 2)
        assert "onay" in c.states() or c.pump(lambda m: m.get("state") == "onay", 1)
    finally:
        svc.close()


def test_confirm_answer_forwarded():
    svc, agent = make("confirm")
    try:
        c = Client(svc)
        c.send(type="command", text="x")
        m = c.pump(lambda m: m["type"] == "confirm", 2)
        assert m["id"] == "c1" and m["timeout_s"] == 8
        c.send(type="confirm_answer", id="c1", ok=True)
        assert wait(lambda: agent.answers[:1] == [("c1", True)])
    finally:
        svc.close()


def test_stop_message():
    svc, agent = make("block")
    try:
        c = Client(svc)
        c.send(type="command", text="x")
        assert agent.started.wait(2)
        c.send(type="stop")
        assert agent.stopped.wait(2)
        assert c.pump(lambda m: m.get("state") == "bosta", 3)
    finally:
        svc.close()


def test_dur_phrase_stops_run():
    svc, agent = make("block")
    try:
        svc.speech.on_final("hey LocalDive, Not Defteri'ni aç", 2.0)
        assert agent.started.wait(2)
        svc.speech.on_final("LocalDive dur", 1.0)
        assert agent.stopped.wait(2)
        assert wait(lambda: svc.state == "bosta")
    finally:
        svc.close()


def test_bare_dur_stops_run():
    svc, agent = make("block")
    try:
        svc.speech.on_final("hey LocalDive, aç", 2.0)
        assert agent.started.wait(2)
        svc.speech.on_final("Dur.", 0.5)
        assert agent.stopped.wait(2)
    finally:
        svc.close()


def test_speech_without_wake_during_run_is_ignored_but_typed_command_queues():
    svc, agent = make("block")
    try:
        c = Client(svc)
        svc.speech.on_final("hey LocalDive, birinci", 1.0)
        assert agent.started.wait(2)
        svc.speech.on_final("Zayvun arkasından yakalıyor", 1.0)
        svc.submit("üçüncü")
        m = c.pump(lambda m: m["type"] == "queued", 2)
        assert m["text"] == "üçüncü"
        assert not agent.stopped.is_set()
        agent.release.set()
        assert wait(lambda: agent.runs == ["birinci", "üçüncü"])
        time.sleep(0.2)
        assert agent.runs == ["birinci", "üçüncü"]
    finally:
        svc.close()


@pytest.mark.parametrize("said", ["Hey Local Dive, ikinci", "hey LocalDive, ikinci"])
def test_wake_command_during_run_replaces_it(said):
    svc, agent = make("block")
    try:
        svc.speech.on_final("Hey Local Dive, birinci", 1.0)
        assert agent.started.wait(2)
        assert agent.runs == ["birinci"]
        svc.speech.on_final(said, 1.0)
        assert agent.stopped.wait(2)
        assert wait(lambda: agent.runs == ["birinci", "ikinci"])
    finally:
        svc.close()


@pytest.mark.parametrize(("said", "command"), [
    ("Hey Local Dive, open Google!", "open Google!"),
    ("Hey, Local Dive, gizli sekme aç", "gizli sekme aç"),
    ("Local Dive, Spotify'dan Ahmet Kaya çal", "Spotify'dan Ahmet Kaya çal"),
])
def test_two_word_wake_phrase_is_not_split(svc_plain, said, command):
    svc, agent = svc_plain
    svc.speech.on_final(said, 1.0)
    assert wait(lambda: agent.runs == [command])


def test_two_word_wake_stop_phrase():
    assert is_stop_phrase("Local Dive, dur", task_running=True)


def test_background_speech_never_opens_listening(svc_plain):
    svc, agent = svc_plain
    for _ in range(3):
        svc.speech.on_partial("Faker'le beraber rakibini")
        svc.speech.on_final("Faker'le beraber rakibini hataya zorluyor", 1.0)
    time.sleep(0.2)
    assert agent.runs == []
    assert svc.state == "bosta"


@pytest.mark.parametrize("text", ["Sous-titres par Jérémy Diaz", "Google, Google, Google, Google.",
                                  "Altyazı M.K.", "Thanks for watching!"])
def test_hallucinations_ignored_even_while_listening(svc_plain, text):
    svc, agent = svc_plain
    svc.speech.on_final("hey LocalDive", 1.0)
    assert svc.state == "dinliyor"
    svc.speech.on_final(text, 1.0)
    time.sleep(0.2)
    assert agent.runs == []


def test_speech_without_wake_ignored_unless_listening(svc_plain):
    svc, agent = svc_plain
    svc.speech.on_final("bugün hava güzel", 1.0)
    time.sleep(0.2)
    assert agent.runs == []
    svc.speech.on_final("hey LocalDive", 1.0)
    assert svc.state == "dinliyor"
    svc.speech.on_final("not defterini aç", 1.0)
    assert wait(lambda: agent.runs == ["not defterini aç"])


def test_partial_transcript_marks_listening(svc_plain):
    svc, _ = svc_plain
    c = Client(svc)
    svc.speech.on_partial("hey LocalDive youtube")
    m = c.pump(lambda m: m["type"] == "transcript", 2)
    assert m == {"type": "transcript", "text": "youtube", "final": False}
    assert svc.state == "dinliyor"


def test_pause_resume():
    svc, agent = make("block")
    try:
        c = Client(svc)
        c.send(type="command", text="x")
        assert agent.started.wait(2)
        c.send(type="pause")
        assert wait(lambda: agent.paused and svc.state == "duraklatildi")
        c.send(type="resume")
        assert wait(lambda: not agent.paused and svc.state == "uyguluyor")
    finally:
        svc.close()


def test_set_model_saves_and_reports():
    svc, _ = make()
    try:
        c = Client(svc)
        c.send(type="set_model", name="qwen3-vl-8b")
        m = c.pump(lambda m: m["type"] == "status" and m["model"] == "qwen3-vl-8b", 3)
        assert m and svc.llm.switched == ["qwen3-vl-8b"] and svc.saved
    finally:
        svc.close()


def test_llm_error_ends_cleanly():
    svc, agent = make("llmerror")
    try:
        c = Client(svc)
        c.send(type="command", text="x")
        m = c.pump(lambda m: m["type"] == "error", 2)
        assert m["message"] == "Model yeniden başlatılıyor"
        assert c.pump(lambda m: m.get("state") == "bosta", 2)
    finally:
        svc.close()


def test_lessons_placeholder(svc_plain):
    svc, _ = svc_plain
    c = Client(svc)
    c.send(type="lessons")
    assert c.pump(lambda m: m["type"] == "lessons", 2) == {"type": "lessons", "items": []}


def test_lessons_reply_from_store():
    with ThreadPoolExecutor(max_workers=1) as executor:
        store = executor.submit(Store, ":memory:").result()
        lesson_id = executor.submit(store.add_lesson, "Sayfanın yüklenmesini bekle.", {"app": "chrome.exe"}, 1).result()
        svc, _ = make(store=store, store_executor=executor)
        try:
            c = Client(svc)
            c.send(type="lessons")
            assert c.pump(lambda m: m["type"] == "lessons", 2) == {
                "type": "lessons", "items": [{"id": lesson_id, "text": "Sayfanın yüklenmesini bekle.", "status": "deneme"}],
            }
            c.send(type="lesson_toggle", id=lesson_id, enabled=False)
            c.send(type="lessons")
            assert c.pump(lambda m: m["type"] == "lessons", 2)
            assert executor.submit(store.lessons_for, "chrome.exe").result() == []
        finally:
            svc.close()
            executor.submit(store.close).result()


def test_run_records_and_reflects():
    app, site = "chrome.exe", "youtube.com"
    lesson = Lesson(3, "Arama alanına tıkla.", {"app": app, "site": site}, "aktif", 1, 0, 0, 0)
    recipe = Recipe(7, "find video", [Action("hotkey", keys=["ctrl", "l"]), Action("type")], 3, 0, True)
    disabled = Recipe(8, "find video", [Action("hotkey", keys=["alt", "f4"])], 3, 2, False)
    store = Mock(spec=Store)
    store.lessons_for.return_value = [lesson]
    store.recipes_for.side_effect = lambda goal: [recipe, disabled] if goal == "find video" else []
    store.record_run.side_effect = [42, 43]
    steps = [StepRecord(1, "", Action("click"), "blocked", "unknown element", 0, None, 0),
             StepRecord(2, "", Action("click", target="Ara"), "executed", "", 0, True, 0)]
    first = RunResult(True, "", "birinci", steps, ["find video"], 0)
    second = RunResult(True, "", "ikinci", [], [], 0)
    snapshot = SimpleNamespace(windows=[
        SimpleNamespace(focused=False, process="notepad.exe", title="Not Defteri"),
        SimpleNamespace(focused=True, process="Chrome.EXE", title="Video - YouTube - Google Chrome"),
    ])
    reflecting, release_reflection, second_finished, saved = (threading.Event() for _ in range(4))
    llm = Mock(spec=["chat"])

    def chat(messages, **kwargs):
        if kwargs.get("schema") is SCHEMA:
            return task_route()
        reflecting.set()
        assert release_reflection.wait(5)
        return "YouTube.com chrome.exe arama alanına tıkla.", {}

    def run(command, said_text, extra_context):
        if command == first.command:
            prompts.append(extra_context(first.plan))
            return first
        return second

    def update_statuses():
        if store.update_statuses.call_count == 2:
            second_finished.set()

    prompts = []
    llm.chat.side_effect = chat
    store.add_lesson.side_effect = lambda *args: saved.set()
    store.update_statuses.side_effect = update_statuses
    agent = SimpleNamespace(world=SimpleNamespace(snapshot=lambda: snapshot), run=run, stop=lambda: None)
    svc = Service(Settings(engine="classic"), llm, FakeSpeech, lambda _: agent, store=store,
                  metrics_path=service.ROOT / ".cloudex-tmp" / "test-service-metrics.jsonl")
    try:
        svc.submit(first.command)
        assert reflecting.wait(2)
        store.lessons_for.assert_called_once_with(app, site, limit=None)
        store.record_run.assert_called_once_with(first.command, first)
        store.record_outcome.assert_called_once_with([lesson.id], 42, True, 2)
        store.update_statuses.assert_called_once_with()
        assert "Öğrenilmiş dersler" in prompts[0] and lesson.text in prompts[0]
        assert "ctrl+l" in prompts[0] and "alt+f4" not in prompts[0]

        svc.submit(second.command)
        assert second_finished.wait(2)
        store.record_run.assert_called_with(second.command, second)
        assert not saved.is_set()
        release_reflection.set()
        assert saved.wait(2)
        store.add_lesson.assert_called_once_with("YouTube.com chrome.exe arama alanına tıkla.",
                                                {"app": app, "site": site}, 42)
    finally:
        release_reflection.set()
        svc.close()


def test_esc_watcher_stops():
    pressed = {"v": False}
    svc, agent = make("block", esc_probe=lambda: pressed["v"])
    try:
        svc.submit("x")
        assert agent.started.wait(2)
        for _ in range(2):
            pressed["v"] = True; time.sleep(0.1)
            pressed["v"] = False; time.sleep(0.1)
        assert agent.stopped.wait(2)
    finally:
        svc.close()


def test_double_esc_logic():
    d = DoubleEsc()
    assert not d.feed(True, 0.0) and not d.feed(False, 0.1)
    assert d.feed(True, 0.5)
    d = DoubleEsc()
    d.feed(True, 0.0); d.feed(False, 0.1)
    assert not d.feed(True, 1.5)  # too slow
    d = DoubleEsc()
    assert not d.feed(True, 0.0) and not d.feed(True, 0.5)  # held key is one press


@pytest.mark.parametrize("after_stop", [False, True])
def test_worker_recovers_from_base_exception(svc_plain, monkeypatch, caplog, after_stop):
    svc, agent = svc_plain
    original = agent.run

    def run(command, said_text, extra_context=""):
        if command == "ilk":
            agent.started.set()
            if after_stop:
                assert agent.stopped.wait(2)
            raise SystemExit("iş parçacığı hatası")
        original(command, said_text, extra_context)

    monkeypatch.setattr(agent, "run", run)
    client = Client(svc)
    with client.ws:
        client.send(type="command", text="ilk")
        assert agent.started.wait(2)
        if after_stop:
            client.send(type="stop")
        assert client.pump(lambda m: m.get("state") == "bosta" and "uyguluyor" in client.states())
        assert not svc._busy and not svc._paused
        assert "SystemExit: iş parçacığı hatası" in caplog.text
        client.send(type="command", text="ikinci")
        assert client.pump(lambda m: m["type"] == "step")
        assert agent.runs == ["ikinci"]


def test_worker_watchdog_recovers_and_drains_queue(svc_plain, monkeypatch, caplog):
    svc, agent = svc_plain
    original = svc._worker
    with svc._lock:
        monkeypatch.setattr(svc, "_worker", lambda cmd: None)
        svc.submit("ilk")
        svc.submit("ikinci")
        assert svc._worker_thread is not None
        svc._worker_thread.join(1)
        monkeypatch.setattr(svc, "_worker", original)
    assert agent.started.wait(2)
    assert wait(lambda: svc.state == "bosta" and not svc._busy)
    assert agent.runs == ["ikinci"]
    assert "Görev iş parçacığı çalışmıyor" in caplog.text


def test_esc_watcher_ignores_injection_and_cooldown(monkeypatch):
    svc = Service(Settings(), FakeLLM(), FakeSpeech, FakeAgent)
    monkeypatch.setattr(executor, "injecting_until", 0.0)
    samples = iter([(1.0, True, float("inf")), (1.05, False, 1.35), (1.1, True, 1.35),
                    (1.2, False, 1.35), (1.4, True, 1.35), (1.5, False, 1.35), (1.6, True, 1.35)])
    stops = []
    now = 0.0

    def probe():
        nonlocal now
        sample = next(samples, None)
        if sample is None:
            svc._running = False
            return False
        now, pressed, executor.injecting_until = sample
        return pressed

    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=lambda: now, sleep=lambda _: None))
    svc.esc_probe = probe
    svc.stop = lambda: stops.append(now)
    svc._running = True
    svc._esc_loop()
    assert stops == [1.6]


def test_stop_phrases():
    assert is_stop_phrase("LocalDive dur")
    assert is_stop_phrase("Dur.")
    assert is_stop_phrase("hey LocalDive, dur")
    assert not is_stop_phrase("durumu göster")


def test_chat_reply_shown(tmp_path):
    path = tmp_path / "metrics.jsonl"
    svc, agent = make(metrics_path=path)
    try:
        c = Client(svc)
        with c.ws:
            svc.speech.on_final("Hey LocalDive, Can you hear me?")
            assert c.pump(lambda m: m.get("type") == "reply")
            assert {"type": "intent", "intent": "chat", "label": "Sohbet"} in c.log
            assert {"type": "reply", "text": "Yes, I can hear you.", "lang": "en"} in c.log
            assert not agent.runs
            assert c.pump(lambda m: m.get("state") == "bosta")
            assert wait(lambda: path.exists() and path.read_text(encoding="utf-8").count("\n") == 1)
            record = json.loads(path.read_text(encoding="utf-8"))
            assert record["intent"] == "chat" and record["t_first_action"] is None
            assert "t_first_audio" not in record
            assert record["t_speech_end"] <= record["t_route_done"] <= record["t_done"]
            svc.speech.on_partial("Open")
            svc.speech.on_final("Open Notepad")
            assert agent.started.wait(2)
            assert agent.runs == ["Open Notepad"]
    finally:
        svc.close()


def test_question_answer_receives_chat_history(tmp_path):
    svc, agent = make(metrics_path=tmp_path / "metrics.jsonl")
    try:
        svc.llm.chat = Mock(return_value=("It is Earth's natural satellite.", {}))
        svc.submit("Hello")
        assert wait(lambda: not svc._busy)
        svc.submit("What is the Moon?")
        assert wait(lambda: not svc._busy)
        assert agent.runs == []
        svc.llm.chat.assert_called_once()
        messages, = svc.llm.chat.call_args.args
        assert messages[1:] == [{"role": "user", "content": "Hello"},
                                {"role": "assistant", "content": "Hello!"},
                                {"role": "user", "content": "What is the Moon?"}]
    finally:
        svc.close()


@pytest.mark.parametrize(("ok", "needs_vision"), [(True, False), (False, False), (True, True)])
def test_tools_route_and_vision_fallback(tmp_path, ok, needs_vision):
    svc, agent = make(metrics_path=tmp_path / "metrics.jsonl")
    try:
        calls = [{"name": "open_app", "args": {"name": "Notepad"}}]
        svc.llm.chat = Mock(return_value=task_route(tool_calls=calls, needs_vision=needs_vision,
                                                  task_text="Start Notepad"))

        def run_tools(calls, said_text):
            svc.emit("step", index=1, label="Not Defteri")
            return SimpleNamespace(ok=ok)

        agent.run_tools = Mock(side_effect=run_tools)
        c = Client(svc)
        with c.ws:
            c.send(type="command", text="Open Notepad")
            assert c.pump(lambda m: m.get("state") == "bosta" and "uyguluyor" in c.states())
        agent.run_tools.assert_called_once_with(calls, "Open Notepad")  # tools always give a head start
        if needs_vision or not ok:
            assert len(agent.runs) == 1 and agent.runs[0].startswith("Open Notepad")
            assert "Start Notepad" in agent.runs[0]  # the router's reading is only a hint
        else:
            assert agent.runs == []
        record = json.loads(svc._metrics_path.read_text(encoding="utf-8"))
        assert record["intent"] == "task" and record["t_route_done"] <= record["t_first_action"] <= record["t_done"]
    finally:
        svc.close()


def test_tools_that_cover_only_part_of_request_hand_over_to_vision(tmp_path):
    svc, agent = make(metrics_path=tmp_path / "metrics.jsonl")
    try:
        calls = [{"name": "open_app", "args": {"name": "Spotify"}}]
        svc.llm.chat = Mock(return_value=task_route(tool_calls=calls, needs_vision=False,
                                                  task_text="Spotify'dan Ahmet Kaya çal"))
        agent.run_tools = Mock(return_value=SimpleNamespace(ok=True))
        svc.submit("Spotify'dan Ahmet Kaya çal")
        assert wait(lambda: len(agent.runs) == 1)
        assert agent.runs[0].startswith("Spotify'dan Ahmet Kaya çal")
        assert "Already done before you started: Ara: Spotify — Ahmet Kaya" in agent.runs[0]
        agent.run_tools.assert_called_once()
    finally:
        svc.close()


def test_routing_shows_thinking_state(tmp_path):
    svc, agent = make(metrics_path=tmp_path / "metrics.jsonl")
    try:
        c = Client(svc)
        with c.ws:
            c.send(type="command", text="Not Defteri'ni aç")
            assert c.pump(lambda m: m.get("state") == "bosta" and "uyguluyor" in c.states())
            states = c.states()
            assert states.index("dusunuyor") < states.index("uyguluyor")
    finally:
        svc.close()


@pytest.mark.parametrize("needs_vision", [True, False])
def test_creative_task_uses_generated_draft_and_keeps_original_speech(tmp_path, needs_vision):
    svc, agent = make(metrics_path=tmp_path / "metrics.jsonl")
    try:
        utterance = "Not Defteri'ne bir şiir yaz"
        draft = "Bir kuş\nBir gökyüzü"
        svc.llm.chat = Mock(side_effect=[
            task_route(creative=True, tool_calls=[{"name": "type_text", "args": {"text": ""}}],
                       needs_vision=needs_vision),
            (draft, {}),
        ])
        agent.run = Mock()
        agent.run_tools = Mock(return_value=SimpleNamespace(ok=True))
        svc.submit(utterance)
        assert wait(lambda: not svc._busy)
        assert svc.llm.chat.call_args.kwargs["temperature"] == 0.7
        if needs_vision:
            goal, said_text = agent.run.call_args.args
            assert json.dumps(draft, ensure_ascii=False) in goal
            assert said_text == utterance
            agent.run_tools.assert_not_called()
        else:
            agent.run_tools.assert_called_once_with([{"name": "type_text", "args": {"text": draft}}], utterance)
            agent.run.assert_not_called()
    finally:
        svc.close()


def test_wake_word_alone_during_run_stops_and_listens():
    svc, agent = make("block")
    try:
        c = Client(svc)
        svc.speech.on_final("Hey Local Dive, birinci", 1.0)
        assert agent.started.wait(2)
        svc.speech.on_partial("Hey Local Dive")
        assert agent.stopped.wait(2)
        assert c.pump(lambda m: m.get("state") == "dinliyor" and "uyguluyor" in c.states(), 3)
        svc.speech.on_final("Spotify aç", 1.0)
        assert wait(lambda: agent.runs == ["birinci", "Spotify aç"])
    finally:
        svc.close()


def test_rest_of_sentence_after_a_pause_is_merged():
    svc, agent = make("block")
    try:
        svc.speech.on_final("Hey Local Dive, ChatGPT ara, web sitesine gir.", 1.0)
        assert agent.started.wait(2)
        svc.speech.on_final("Ve merhaba mesajını gönder.", 0.0)
        assert agent.stopped.wait(2)
        assert wait(lambda: agent.runs == ["ChatGPT ara, web sitesine gir.",
                                           "ChatGPT ara, web sitesine gir. Ve merhaba mesajını gönder."])
    finally:
        svc.close()


def test_language_setting_switches_and_reports():
    svc, _ = make()
    try:
        svc.handle_message({"type": "set_language", "mode": "en"})
        assert svc.settings.languages == ("en",) and svc.status_msg()["language"] == "en"
        svc.handle_message({"type": "set_language", "mode": "tr"})
        assert svc.settings.languages == ("tr", "en") and svc.status_msg()["language"] == "tr"
        svc.handle_message({"type": "set_language", "mode": "ru"})
        assert svc.settings.languages == ("tr", "en")
    finally:
        svc.close()


def test_session_memory_reaches_router_and_agent():
    svc, agent = make()
    try:
        seen = []

        def chat(messages, **kwargs):
            seen.append(json.loads(messages[1]["content"]).get("recent"))
            return task_route()
        svc.llm.chat = chat
        svc.submit("Spotify'da Ahmet Kaya ara")
        assert wait(lambda: len(agent.runs) == 1 and not svc._busy)
        svc.submit("Üçüncü şarkıyı çal")
        assert wait(lambda: len(agent.runs) == 2)
        assert seen[0] == [] and "Spotify'da Ahmet Kaya ara" in seen[1][0]
        assert "Spotify'da Ahmet Kaya ara" in agent.contexts[1]
        assert agent.runs[1] == "Üçüncü şarkıyı çal"  # memory is context, not part of the command
    finally:
        svc.close()


def test_pilot_service_preserves_utterance_and_displays_call_user(tmp_path):
    svc, agent = make(engine="pilot", metrics_path=tmp_path / "metrics.jsonl")
    utterance = "Not Defteri'ne bir şir yaz"
    hint = "Not Defteri'ne bir şiir yaz"
    draft = "Gökyüzü\nBir kuş"
    question = "Hangi dosyaya yazayım?"
    svc.llm.chat = Mock(side_effect=[task_route(creative=True, task_text=hint,
                                               tool_calls=[{"name": "type_text", "args": {}}]), (draft, {})])
    agent.run = Mock(return_value=RunResult(False, question, utterance, [], [], 0.0))
    try:
        client = Client(svc)
        try:
            svc.submit(utterance)
            assert client.pump(lambda m: m.get("type") == "reply" and m.get("text") == question)
        finally:
            client.ws.close()
        task, said = agent.run.call_args.args
        assert said == utterance and task.startswith(utterance + "\n")
        assert hint in task and json.dumps(draft, ensure_ascii=False) in task
        assert all("tools" not in str(msg).lower() for msg in svc.llm.chat.call_args_list[0].args[0])
    finally:
        svc.close()


def test_history_is_given_only_when_the_command_points_back():
    from localdive.service import REFERENCE
    assert all(REFERENCE.search(t) for t in ("Üçüncü şarkıyı çal", "bunu kapat", "aynısını tekrar yap", "open the second one"))
    assert not any(REFERENCE.search(t) for t in ("Açık olan klasördeki taslak dosyasının adını final yap.", "Spotify aç"))
