import json
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from localdive.agent import executor
from localdive.agent.loop import STOPPED, Agent
from localdive.agent.types import Action
from localdive.agent.uia import Element
from localdive.agent.world import Snapshot, WindowInfo
from localdive.config import load_settings


def act(kind, **kw):
    d = {"thought": "t", "action": kind, "x": 0, "y": 0, "element": 0, "text": "", "keys": [], "target": ""}
    d.update(kw)
    return json.dumps(d)


class FakeLLM:
    def __init__(self, script, subgoals=("a", "b"), on_call=None):
        self.script, self.subgoals, self.on_call, self.calls = list(script), list(subgoals), on_call, 0
        self.messages = []

    def chat(self, messages, schema=None, max_tokens=256, timeout=120):
        if schema and "subgoals" in schema.get("properties", {}):
            return json.dumps({"subgoals": self.subgoals}), {}
        self.calls += 1
        self.messages.append(messages)
        if self.on_call:
            self.on_call(self.calls)
        return self.script.pop(0), {}


class FakeWorld:
    def __init__(self, size=(1920, 1080), elements=()):
        self.img = Image.new("RGB", size, (30, 30, 30))
        self.elements = list(elements)

    def snapshot(self):
        w = WindowInfo(1, "Notepad", "notepad.exe", (100, 100, 900, 700), 0, False, False, True)
        return Snapshot(frame=self.img, windows=[w], elements=self.elements, ts=time.time())


class Sink:
    def __init__(self):
        self.events = []

    def emit(self, type, **p):
        self.events.append((type, p))

    def types(self):
        return [t for t, _ in self.events]


def settings(**kw):
    s = load_settings()
    s.confirm_timeout_s = kw.get("confirm", 1)
    return s


def make(script, world=None, execute=None, subgoals=("a", "b"), on_call=None, dialog=False, confirm=1):
    calls = []
    sink = Sink()
    ex = execute or (lambda a, xy: calls.append((a, xy)))
    agent = Agent(FakeLLM(script, subgoals, on_call), settings(confirm=confirm), sink, world=world or FakeWorld(),
                  execute=ex, is_dialog=lambda: dialog, sleep=lambda s: None)
    return agent, sink, calls


def test_loop_repeat_and_subgoals():
    script = [act("click", x=500, y=500, target="Ara")] * 3 + [act("done"), act("hotkey", keys=["ctrl", "l"]),
                                                               act("done")]
    agent, sink, calls = make(script)
    res = agent.run("a ve b yap", "a ve b yap")
    assert res.ok and res.reason == "Tamamlandı"
    assert len(calls) == 3  # 2 clicks + 1 hotkey; the 3rd identical click was blocked
    assert [r.status for r in res.steps][:3] == ["executed", "executed", "blocked"]
    assert calls[0][1] == (960, 540)
    t = sink.types()
    assert t.index("plan") < t.index("step") < t.index("done") and t[-1] == "done"
    assert res.plan == ["a", "b"]


@pytest.mark.parametrize("element", [0, 1])
def test_loop_blocks_toggle_on_changing_screen(element):
    world = FakeWorld(elements=[Element(1, "Spotify", "Button", (100, 200, 300, 260))])
    click = act("click", element=element, x=500, y=500, target="Spotify")
    same_click = act("click", element=element, x=800 if element else 499, y=500, target="Spotify")
    script = [click, act("wait"), same_click, act("wait"), click, act("done"), click, act("done")]
    executed = []

    def execute(action, xy):
        if action.kind == "click":
            executed.append(xy)
            world.img = Image.new("RGB", world.img.size, "white" if len(executed) % 2 else "black")

    agent, _, _ = make(script, world=world, execute=execute)
    result = agent.run("Spotify aç")
    assert result.ok and len(executed) == 3
    assert result.steps[0].screen_changed and result.steps[2].screen_changed
    blocked = result.steps[4]
    hint = "Aynı işlem tekrar ediyor; pencere zaten açık olabilir, başka bir yol dene"
    assert (blocked.status, blocked.reason) == ("blocked", hint)
    prompt = agent.llm.messages[5][0]["content"]
    assert hint in prompt
    assert "new tab with ctrl+t" in prompt and "user's other tabs unless asked" in prompt
    assert result.steps[6].status == "executed"


def test_loop_stop_midrun():
    holder = {}

    def on_call(n):
        if n == 2:
            holder["agent"].stop()

    script = [act("click", x=100, y=100, target="a"), act("click", x=600, y=600, target="b"), act("done")]
    agent, sink, calls = make(script, on_call=on_call)
    holder["agent"] = agent
    res = agent.run("x", "x")
    assert not res.ok and res.reason == STOPPED
    assert len(calls) == 1


def test_loop_element_click_uses_rect_center():
    world = FakeWorld(elements=[Element(1, "Ara", "Edit", (100, 200, 300, 260))])
    agent, _, calls = make([act("click", element=1, target="Ara"), act("done"), act("done")], world=world)
    agent.run("x", "x")
    assert calls[0][1] == (200, 230)
    prompt = agent.llm.messages[0][0]["content"]
    assert "[1] Edit 'Ara'" in prompt and "Notepad" in prompt


def test_loop_unknown_element_blocked():
    agent, _, calls = make([act("click", element=9), act("done"), act("done")])
    res = agent.run("x", "x")
    assert not calls and res.steps[0].status == "blocked"


def test_loop_confirm_yes_and_timeout():
    # answered yes
    agent, sink, calls = make([act("click", x=500, y=500, target="Send"), act("done"), act("done")])

    def answer():
        for _ in range(100):
            for t, p in sink.events:
                if t == "confirm":
                    agent.answer_confirm(p["id"], True)
                    return
            time.sleep(0.01)

    threading.Thread(target=answer, daemon=True).start()
    res = agent.run("x", "x")
    assert len(calls) == 1 and res.steps[0].status == "confirmed"
    # unanswered -> declined after the timeout
    agent, sink, calls = make([act("click", x=500, y=500, target="Send"), act("done"), act("done")], confirm=0.2)
    t0 = time.time()
    res = agent.run("x", "x")
    assert not calls and res.steps[0].status == "declined" and time.time() - t0 < 2
    assert [p["kind"] for t, p in sink.events if t == "confirm"] == ["action"]


def test_loop_generated_text_needs_confirmation():
    agent, sink, calls = make([act("type", text="Uydurma metin", target="editor"), act("done"), act("done")],
                              confirm=0.1)
    res = agent.run("not defterine selam yaz", "not defterine selam yaz")
    assert not calls
    ev = [p for t, p in sink.events if t == "confirm"][0]
    assert ev["kind"] == "text" and ev["text"] == "Uydurma metin"


def test_loop_llm_error_reports_and_ends():
    class Boom(FakeLLM):
        def chat(self, messages, schema=None, **kw):
            if schema and "subgoals" in schema.get("properties", {}):
                return json.dumps({"subgoals": ["a"]}), {}
            raise RuntimeError("Model yeniden başlatılıyor")

    sink = Sink()
    agent = Agent(Boom([]), settings(), sink, world=FakeWorld(), execute=lambda a, xy: None, sleep=lambda s: None)
    res = agent.run("x", "x")
    assert not res.ok and "Model yeniden" in res.reason
    assert "error" in sink.types() and sink.types()[-1] == "done"


def test_loop_three_unparseable_ends():
    agent, _, _ = make(["garbage"] * 5)
    res = agent.run("x", "x")
    assert not res.ok and "3" in res.reason


def test_loop_max_steps():
    s = settings()
    s.max_steps = 3
    sink = Sink()
    script = [act("scroll", direction="down"), act("hotkey", keys=["tab"]), act("click", x=5, y=5)]
    agent = Agent(FakeLLM(script), s, sink, world=FakeWorld(), execute=lambda a, xy: None, sleep=lambda s: None)
    res = agent.run("x", "x")
    assert not res.ok and "Adım" in res.reason


# ------------------------------------------------------------------ executor with a fake SendInput layer
def test_executor_click_and_type(monkeypatch):
    log = []
    monkeypatch.setattr(executor, "injecting_until", 0.0)
    monkeypatch.setattr(executor, "mouse", lambda x, y, f, d=0: log.append(("m", x, y, f)))
    monkeypatch.setattr(executor, "key", lambda vk=0, scan=0, flags=0: log.append(("k", vk, scan, flags)))
    monkeypatch.setattr(executor, "sleep", lambda s: None)
    monkeypatch.setattr(executor.screen, "size", lambda: (1920, 1080))
    executor.do(Action("click", x=500, y=500), (960, 540))
    moves = [e for e in log if e[3] == executor.MOVE_ABS]
    assert len(moves) == 8 and moves[-1][1] == round(960 * 65535 / 1919)
    assert ("m", 0, 0, executor.LEFT_DOWN) in log and ("m", 0, 0, executor.LEFT_UP) in log
    log.clear()
    executor.do(Action("type", text="ab", target="Search"), None)
    assert [e for e in log if e[1] == 0x0D]  # auto Enter for search targets
    log.clear()
    executor.do(Action("type", text="merhaba", target="mesaj"), None)
    assert not [e for e in log if e[1] == 0x0D]
    log.clear()
    executor.do(Action("hotkey", keys=["ctrl", "l"]), None)
    assert [e[1] for e in log] == [0x11, ord("L"), ord("L"), 0x11]
    assert [e[3] for e in log] == [0, 0, 2, 2]


@pytest.mark.parametrize("target,text", [("Address bar", "gmail.com"), ("", "gmail.com"), ("Search", "lofi")])
def test_executor_replaces_search_or_url_and_submits(monkeypatch, target, text):
    log = []
    monkeypatch.setattr(executor, "injecting_until", 0.0)
    monkeypatch.setattr(executor, "time", SimpleNamespace(monotonic=lambda: 10.0))
    monkeypatch.setattr(executor, "sleep", lambda s: None)
    monkeypatch.setattr(executor, "_click", lambda *args: log.append(("click", *args)))

    def key(vk=0, scan=0, flags=0):
        assert executor.injecting_until > 10.0
        log.append((vk, scan, flags))

    monkeypatch.setattr(executor, "key", key)
    executor.do(Action("type", text=text, target=target), (100, 200))
    assert log[:5] == [("click", 100, 200, "click"), (0x11, 0, 0), (ord("A"), 0, 0),
                       (ord("A"), 0, executor.KEY_UP), (0x11, 0, executor.KEY_UP)]
    assert log[5:-2] == [(0, ord(c), flags) for c in text
                         for flags in (executor.KEY_UNICODE, executor.KEY_UNICODE | executor.KEY_UP)]
    assert log[-2:] == [(0x0D, 0, 0), (0x0D, 0, executor.KEY_UP)]
    assert executor.injecting_until == 10.3
