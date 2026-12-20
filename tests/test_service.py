import json
import threading
import time

import pytest
from websockets.sync.client import connect

from localdive.config import Settings
from localdive.llm import LLMError
from localdive.service import DoubleEsc, Service, is_stop_phrase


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


class FakeAgent:
    def __init__(self, events, mode="plain"):
        self.events, self.mode = events, mode
        self.runs, self.answers, self.stopped = [], [], threading.Event()
        self.release = threading.Event()
        self.started = threading.Event()
        self.paused = False

    def run(self, command, said_text=None):
        self.runs.append(command)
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


def make(mode="plain", **kw):
    s = Settings(confirm_timeout_s=0.3)
    holder = {}

    def factory(ev):
        holder["agent"] = FakeAgent(ev, mode)
        return holder["agent"]
    saved = []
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
    assert st["gpu_total_mb"] == 12000 and st["model"] == "qwen3-vl-8b"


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


def test_speech_during_run_is_queued():
    svc, agent = make("block")
    try:
        c = Client(svc)
        svc.speech.on_final("hey LocalDive, birinci", 1.0)
        assert agent.started.wait(2)
        svc.speech.on_final("hey LocalDive, ikinci", 1.0)
        m = c.pump(lambda m: m["type"] == "queued", 2)
        assert m["text"] == "ikinci"
        assert agent.runs == ["birinci"]
        agent.release.set()
        assert wait(lambda: agent.runs == ["birinci", "ikinci"])
    finally:
        svc.close()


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
        c.send(type="set_model", name="gui-owl-1.5-4b")
        m = c.pump(lambda m: m["type"] == "status" and m["model"] == "gui-owl-1.5-4b", 3)
        assert m and svc.llm.switched == ["gui-owl-1.5-4b"] and svc.saved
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


def test_stop_phrases():
    assert is_stop_phrase("LocalDive dur")
    assert is_stop_phrase("Dur.")
    assert is_stop_phrase("hey LocalDive, dur")
    assert not is_stop_phrase("durumu göster")
