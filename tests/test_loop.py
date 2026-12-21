import base64
import io
import json
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image, JpegImagePlugin

from localdive import tools
from localdive.agent import executor, uia
from localdive.agent.loop import REPEATED, SENT, STOPPED, STUCK, Agent
from localdive.agent.types import Action
from localdive.agent.uia import Element
from localdive.agent.world import Snapshot, WindowInfo
from localdive.config import Settings


def act(kind, **kw):
    d = {"thought": "t", "observation": "Same screen", "expectation": "Menu appears", "action": kind,
         "x": 0, "y": 0, "element": 0, "text": "", "keys": [], "target": ""}
    d.update(kw)
    return json.dumps(d)


class FakeLLM:
    def __init__(self, script, subgoals=("a", "b"), on_call=None):
        self.script, self.subgoals, self.on_call, self.calls = list(script), list(subgoals), on_call, 0
        self.messages = []
        self.verifications = []
        self.verification_results = []

    def chat(self, messages, schema=None, max_tokens=256, timeout=120):
        if schema and "subgoals" in schema.get("properties", {}):
            return json.dumps({"subgoals": self.subgoals}), {}
        if schema and "complete" in schema.get("properties", {}):
            self.verifications.append(messages)
            result = self.verification_results.pop(0) if self.verification_results else (True, "Tamamlandığı görünüyor")
            return json.dumps(dict(zip(("complete", "evidence"), result))), {}
        self.calls += 1
        self.messages.append(messages)
        if self.on_call:
            self.on_call(self.calls)
        return self.script.pop(0), {}


class FakeWorld:
    def __init__(self, size=(1920, 1080), elements=()):
        self.img = Image.new("RGB", size, (30, 30, 30))
        self.elements = list(elements)
        self.foreground = WindowInfo(1, "Notepad", "notepad.exe", (100, 100, 900, 700), 0, False, False, True)

    def snapshot(self):
        return Snapshot(frame=self.img, windows=[self.foreground], elements=self.elements, ts=time.time())


@pytest.fixture(autouse=True)
def offline_hit_test(monkeypatch):
    monkeypatch.setattr(uia, "element_at", lambda x, y: None)


class Sink:
    def __init__(self):
        self.events = []

    def emit(self, type, **p):
        self.events.append((type, p))

    def types(self):
        return [t for t, _ in self.events]


def settings(**kw):
    return Settings(model="qwen3-vl-8b", engine="classic", confirm_timeout_s=kw.get("confirm", 1))


def make(script, world=None, execute=None, subgoals=("a", "b"), on_call=None, dialog=False, confirm=1):
    calls = []
    sink = Sink()
    ex = execute or (lambda a, xy: calls.append((a, xy)))
    agent = Agent(FakeLLM(script, subgoals, on_call), settings(confirm=confirm), sink, world=world or FakeWorld(),
                  execute=ex, is_dialog=lambda: dialog, sleep=lambda s: None)
    return agent, sink, calls


def prompt(agent, step):
    return agent.llm.messages[step - 1][1]["content"][-1]["text"]


@pytest.mark.parametrize("video_visible", [True, False])
def test_run_75_grounds_click_away_from_google_one_ad(monkeypatch, video_visible):
    name = "1 A.M Study Session | [lofi hip hop]"
    video = Element(1, name, "Hyperlink", (300, 500, 800, 570))
    ad = Element(2, "Google One", "Hyperlink", (350, 300, 800, 430), ad=True,
                 parent_texts=("Sponsorlu",))
    world = FakeWorld(elements=[ad, *([video] if video_visible else [])])
    monkeypatch.setattr(uia, "element_at", lambda x, y: video if (x, y) == video.center else ad)
    click = act("click", x=264, y=314, text=name)
    agent, _, calls = make([click, act("done")], world=world, subgoals=())
    result = agent.run("YouTube'da lofi müzik ara ve en üstteki videoyu aç")
    assert "(ad)" in prompt(agent, 1)
    if video_visible:
        assert [xy for _, xy in calls] == [video.center]
        assert f'clicked "{name}" (Hyperlink)' in prompt(agent, 2)
    else:
        assert not calls and result.steps[0].status == "blocked"
        assert 'an ad: "Google One" (Hyperlink)' in prompt(agent, 2)


@pytest.mark.parametrize("kind", ["click", "type"])
def test_scrolled_page_reports_unrelated_hit_without_acting(monkeypatch, kind):
    old = Element(17, "İleti oluştur", "Button", (400, 300, 610, 380))
    actual = Element(0, "Google AI Plus planına abone olun", "Button", (400, 300, 610, 380))
    monkeypatch.setattr(uia, "element_at", lambda *_: actual)
    agent, _, calls = make([act(kind, element=17, target='düğme "İleti oluştur"'), act("fail")],
                           world=FakeWorld(elements=[old]), subgoals=())
    result = agent.run("Yeni ileti")
    assert result.steps[0].status == "blocked" and not calls
    assert '"Google AI Plus planına abone olun" (Button), not "İleti oluştur"' in prompt(agent, 2)


def test_unlabeled_canvas_click_is_allowed(monkeypatch):
    monkeypatch.setattr(uia, "element_at", lambda *_: Element(0, "", "Pane", (0, 0, 1200, 900)))
    agent, _, calls = make([act("click", x=264, y=314, text="Sol üst köşe"), act("done")], subgoals=())
    result = agent.run("Tuvali seç")
    assert result.ok and calls and "clicked (unlabeled area)" in prompt(agent, 2)


def test_actual_subscription_button_requires_confirmation_with_generic_video_claim(monkeypatch):
    name = "Google AI Plus planına abone olun"
    monkeypatch.setattr(uia, "element_at", lambda *_: Element(0, name, "Button", (400, 300, 800, 380)))
    agent, sink, calls = make([act("click", x=264, y=314, target="video")], subgoals=(), confirm=0.01)
    result = agent.run("En üstteki videoyu aç")
    assert not calls and result.steps[0].status == "declined"
    assert [p["label"] for event, p in sink.events if event == "confirm"] == [f"Tıkla: {name}"]


def test_verification_failures_block_third_click_even_if_screen_changes(monkeypatch):
    world = FakeWorld()
    hit = Element(0, "Ara", "Button", (400, 300, 800, 380))
    monkeypatch.setattr(uia, "element_at", lambda *_: hit)
    clicked = []

    def execute(action, xy):
        clicked.append(xy)
        world.img = Image.new("RGB", world.img.size, "white" if len(clicked) == 1 else "black")

    click = act("click", x=264, y=314, target="Ara")
    observation = dict(previous_expectation_met=False)
    agent, _, _ = make([click, act("click", x=264, y=314, target="Ara", **observation),
                        act("click", x=264, y=314, target="Ara", **observation), act("fail")],
                       world=world, execute=execute, subgoals=())
    result = agent.run("Ara")
    assert len(clicked) == 2 and result.steps[2].status == "blocked"
    assert '"Ara" (Button)' in result.steps[2].reason


@pytest.mark.parametrize(("value", "address"), [
    ("https://mail.google.com/mail/u/0/#inbox", True), ("gmail.com\n", True), ("example.org", False),
])
def test_address_bar_type_navigates_in_place_only_for_browser_chrome(monkeypatch, value, address):
    world = FakeWorld()
    world.foreground.process = "chrome.exe"
    field = Element(17, "Adres ve arama çubuğu", "Edit", (200, 60, 1200, 110), in_document=not address)
    world.elements = [field]
    monkeypatch.setattr(uia, "element_at", lambda *_: field)
    opened = []

    def open_tool(name, args, ctx):
        opened.append((name, args))
        return tools.ToolResult(True, "Gmail ön planda")

    monkeypatch.setattr(tools, "run_tool", open_tool)
    script = [act("type", element=17, text=value)] + ([act("done")] if address else [])
    agent, sink, calls = make(script, world=world, subgoals=(), confirm=0.01)
    result = agent.run("Gmail'de taslak oluştur")
    if address:
        assert [a.keys for a, _ in calls] == [["ctrl", "l"]]  # same window: a private one stays private
        assert opened == [("type_text", {"text": value.strip()})]
        assert "confirm" not in sink.types() and result.ok
    else:
        assert not calls and not opened and result.steps[0].status == "declined"


def test_reflection_and_block_after_two_unchanged_clicks():
    click = act("click", x=500, y=500, target="Ara")
    script = [click, click, click, act("hotkey", keys=["win"]), act("done"), act("click", x=100, y=100), act("done")]
    agent, sink, calls = make(script)
    command = "a aç ve b yap"
    res = agent.run(command, command)
    assert res.ok and res.reason == "Tamamlandı: Tamamlandığı görünüyor"
    assert [messages[0]["content"][-1]["text"].split(". Look")[0] for messages in agent.llm.verifications] == [
        "Task: a", f"Task: {command}"]
    assert [a.kind for a, _ in calls] == ["click", "click", "hotkey", "click"]
    assert res.steps[2].status == "blocked"
    assert "REFLECT" not in prompt(agent, 2)
    assert "REFLECT\nYour last actions did not achieve their expectation:" in prompt(agent, 3)
    assert ("step 1: clicked (unlabeled area) | expected: Menu appears | result: no visible change"
            " | model saw: Same screen") in prompt(agent, 3)
    assert "REFLECT" not in prompt(agent, 5)
    assert calls[0][1] == (960, 540)
    t = sink.types()
    assert t.index("plan") < t.index("step") < t.index("done") and t[-1] == "done"
    assert res.plan == ["a", "b"]


@pytest.mark.parametrize("element", [0, 1])
def test_dead_loop_hard_block(element):
    world = FakeWorld(elements=[Element(1, "Spotify", "Button", (100, 200, 300, 260))])
    click = act("click", element=element, x=500, y=500, target="Spotify")
    same_click = act("click", element=element, x=800 if element else 499, y=500, target="Spotify")
    script = [click, act("wait"), same_click, act("wait"), click, act("wait"), same_click, click, click, click,
              act("hotkey", keys=["win"]), act("done")]
    executed = []

    def execute(action, xy):
        if action.kind == "click":
            executed.append(xy)
            world.img = Image.new("RGB", world.img.size, "white" if len(executed) % 2 else "black")

    agent, _, _ = make(script, world=world, execute=execute, subgoals=())
    result = agent.run("Spotify aç")
    assert result.ok and len(executed) == 4
    assert result.steps[0].screen_changed and result.steps[2].screen_changed
    assert all(r.status == "executed" for r in result.steps[:7])
    assert all((r.status, r.reason) == ("blocked", REPEATED) for r in result.steps[7:10])
    assert REPEATED in prompt(agent, 9)


@pytest.mark.parametrize(("role", "mime", "format"), [
    ("local", "image/png", "PNG"),
    ("client", "image/jpeg", "JPEG"),
    ("host", "image/jpeg", "JPEG"),
])
def test_two_images_after_first_step(role, mime, format):
    world = FakeWorld()

    def execute(action, xy):
        world.img = Image.new("RGB", world.img.size, "white")

    agent, _, _ = make([act("click"), act("done")], world=world, execute=execute, subgoals=())
    agent.settings.role = role
    result = agent.run("x")
    first, second = [message[1]["content"] for message in agent.llm.messages]
    assert result.ok and result.steps[0].screen_changed
    assert [part["type"] for part in first] == ["text", "image_url", "text"]
    assert [part["type"] for part in second] == ["text", "image_url", "text", "image_url", "text"]
    assert first[0]["text"] == second[2]["text"] == "NOW"
    assert second[0]["text"] == "BEFORE your last action"
    assert second[1] == first[1] and second[3] != first[1]
    for part in (first[1], second[3], agent.llm.verifications[-1][0]["content"][1]):
        header, data = part["image_url"]["url"].split(",", 1)
        assert header == f"data:{mime};base64"
        with Image.open(io.BytesIO(base64.b64decode(data))) as decoded:
            assert decoded.format == format and decoded.size == SENT
            if format == "JPEG":
                assert JpegImagePlugin.get_sampling(decoded) == 0


def test_reflection_uses_model_observation_when_screen_changes():
    world = FakeWorld()

    def execute(action, xy):
        if action.kind == "click":
            color = "black" if world.img.getpixel((0, 0))[0] else "white"
            world.img = Image.new("RGB", world.img.size, color)

    click = act("click", previous_expectation_met=False, observation="The dialog still blocks the menu")
    script = [click, click, act("wait", previous_expectation_met=False, observation="The dialog is still open"),
              act("done")]
    agent, _, _ = make(script, world=world, execute=execute, subgoals=())
    result = agent.run("x")
    assert result.ok and all(r.screen_changed for r in result.steps[:2])
    assert "REFLECT" in prompt(agent, 4)
    assert "result: screen changed | model saw: The dialog is still open" in prompt(agent, 4)


def test_history_keeps_last_ten_steps():
    agent, _, _ = make([act("wait")] * 11 + [act("done")], subgoals=())
    assert agent.run("x").ok
    lines = [line for line in prompt(agent, 12).splitlines() if line.startswith("step ")]
    assert len(lines) == 10 and lines[0].startswith("step 2:") and lines[-1].startswith("step 11:")


def test_replan_emits_plan():
    plan = ["Başlat'ta ara", "Not Defteri'ni aç"]
    agent, sink, calls = make([act("done"), act("replan", plan=plan), act("hotkey", keys=["win"]),
                               act("done"), act("done")])
    result = agent.run("Başlat'ı aç ve Not Defteri'ni bul")
    assert result.ok and result.plan == plan and len(calls) == 1
    assert [(p["steps"], p["current"]) for t, p in sink.events if t == "plan"] == [
        (["a", "b"], 0), (["a", "b"], 1), (plan, 0), (plan, 1)]
    assert f'sub-goal 1/2: "{plan[0]}"' in prompt(agent, 3)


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
    assert "[1] Edit 'Ara'" in prompt(agent, 1) and "Notepad" in prompt(agent, 1)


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
    assert res.reason == "Onay verilmedi; durdum." and len(res.steps) == 1  # not asked again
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


def test_loop_three_unparseable_can_recover():
    agent, _, _ = make(["garbage"] * 3 + [act("done")], subgoals=())
    res = agent.run("x", "x")
    assert res.ok and [r.status for r in res.steps] == ["blocked", "blocked", "blocked", "executed"]


def test_loop_three_policy_blocks_end():
    agent, _, calls = make([act("click", x=-1)] * 3)
    res = agent.run("x", "x")
    assert not res.ok and "3" in res.reason and not calls
    assert [r.reason for r in res.steps] == ["coordinates out of range"] * 3


def test_loop_max_steps():
    s = settings()
    s.max_steps = 3
    sink = Sink()
    script = [act("scroll", direction="down"), act("hotkey", keys=["tab"]), act("click", x=5, y=5)]
    agent = Agent(FakeLLM(script), s, sink, world=FakeWorld(), execute=lambda a, xy: None, sleep=lambda s: None)
    res = agent.run("x", "x")
    assert not res.ok and "Adım" in res.reason


def test_done_verification_failure_allows_recovery_with_new_frame():
    world = FakeWorld()

    def execute(action, xy):
        world.img = Image.new("RGB", world.img.size, "white")

    agent, _, _ = make([act("done"), act("type", text="merhaba", target="Not Defteri"), act("done")],
                       world=world, execute=execute, subgoals=())
    agent.llm.verification_results = [(False, "Boş belge"), (True, "Belgede merhaba yazıyor")]
    result = agent.run("Not Defteri'ne merhaba yaz")
    assert result.ok and result.reason == "Tamamlandı: Belgede merhaba yazıyor"
    assert [r.status for r in result.steps] == ["blocked", "executed", "executed"]
    assert "Verification failed: Boş belge" in prompt(agent, 2)
    before, after = (m[0]["content"] for m in agent.llm.verifications)
    assert before[0]["text"] == after[0]["text"] == "NOW" and before[1] != after[1]


def test_unverified_subgoal_stays_current_and_counts_toward_step_limit():
    agent, sink, _ = make([act("done"), act("done")])
    agent.settings.max_steps = 2
    agent.llm.verification_results = [(False, "Eksik"), ("true", "Geçersiz yanıt")]
    result = agent.run("a aç ve b yap")
    assert not result.ok and result.reason == "Adım sınırı aşıldı"
    assert [r.subgoal for r in result.steps] == [0, 0]
    assert [p["current"] for t, p in sink.events if t == "plan"] == [0]
    assert [m[0]["content"][-1]["text"].split(". Look")[0] for m in agent.llm.verifications] == [
        "Task: a", "Task: a"]


def test_wrong_app_is_rechecked_after_model_call_and_reported_to_model():
    world = FakeWorld()

    def switch_foreground(n):
        if n == 1:
            world.foreground = WindowInfo(2, "Claude", "claude.exe", (0, 0, 1920, 1080), 0, False, True, True)

    agent, _, calls = make([act("type", text="merhaba", target="Not Defteri"), act("fail")],
                           world=world, on_call=switch_foreground, subgoals=())
    result = agent.run("Not Defteri'ne merhaba yaz")
    assert not result.ok and not calls
    assert result.steps[0].reason in prompt(agent, 2)
    assert "Foreground window: Claude (claude.exe), rect (0, 0, 1920, 1080)" in prompt(agent, 2)


@pytest.mark.parametrize("model_x, screen_x", [(988, 1897), (1000, 1919)])
def test_close_hit_at_mapped_screen_point_requires_confirmation(monkeypatch, model_x, screen_x):
    world = FakeWorld()
    points = []

    def hit(x, y):
        points.append((x, y))
        return Element(0, "Kapat", "Button", (1880, 0, 1920, 40), window=world.foreground)

    monkeypatch.setattr(uia, "element_at", hit)
    agent, sink, calls = make([act("click", x=model_x, y=19, target="düğme"), act("fail")],
                              world=world, confirm=0.01, subgoals=())
    result = agent.run("ara")
    assert points == [(screen_x, 21)] and not calls
    assert result.steps[0].status == "declined"
    assert [p["label"] for t, p in sink.events if t == "confirm"] == ["Pencereyi kapat: Notepad"]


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


def test_single_command_skips_planner(monkeypatch):
    from localdive.agent import planner

    monkeypatch.setattr(planner, "plan", lambda *_: pytest.fail("single goal called the planner"))
    agent, sink, _ = make([act("done")])
    command = "Not Defteri'ni aç"
    assert agent.run(command).plan == [command]
    assert sink.events[0] == ("plan", {"steps": [command], "current": 0})


@pytest.mark.parametrize("outcome", ["ok", "failed", "stopped"])
def test_run_tools_sequence_and_early_exit(monkeypatch, outcome):
    agent, sink, _ = make([])
    seen = []

    def run_tool(name, args, ctx):
        seen.append((name, ctx.said_text))
        if name == "open_app" and outcome == "stopped":
            agent.stop()
        if name == "open_app" and outcome == "failed":
            return tools.ToolResult(False, "Pencere bulunamadı.")
        return tools.ToolResult(True, "Tamamlandı")

    monkeypatch.setattr(tools, "run_tool", run_tool)
    result = agent.run_tools([{"name": "open_app", "args": {"name": "Not Defteri"}},
                              {"name": "type_text", "args": {"text": "merhaba"}}], "merhaba yaz")
    steps = [p["label"] for t, p in sink.events if t == "step"]
    assert steps[0] == "Aç: Not Defteri" and seen[0] == ("open_app", "merhaba yaz")
    if outcome == "ok":
        assert result.ok and steps[1:] == ["Yaz: merhaba"] and len(seen) == 2
    else:
        assert not result.ok and len(steps) == len(seen) == 1
        assert result.reason == (STOPPED if outcome == "stopped" else "Pencere bulunamadı.")
    assert len(result.steps) == len(steps)


@pytest.mark.parametrize("approved", [False, True])
def test_run_tools_generated_text_uses_confirmation(monkeypatch, approved):
    from localdive.tools import keyboard

    agent, sink, _ = make([])
    events = sink.emit

    def emit(event_type, **payload):
        events(event_type, **payload)
        if event_type == "confirm":
            agent.answer_confirm(payload["id"], approved)

    sink.emit = emit
    written = []
    monkeypatch.setattr(tools, "_focused_id", lambda: (1,))
    monkeypatch.setattr(keyboard, "type_text",
                        lambda text, _: (written.append(text) is None, "Metin yazıldı.", {"verified": True}))
    result = agent.run_tools([{"name": "type_text", "args": {"text": "Oluşturulan metin"}}], "Bir şey yaz")
    assert result.ok is approved
    assert written == (["Oluşturulan metin"] if approved else [])
    confirm, = [p for t, p in sink.events if t == "confirm"]
    assert confirm["kind"] == "text" and confirm["text"] == "Oluşturulan metin"


@pytest.mark.parametrize("tool_ok", [False, True])
def test_vision_dispatches_tools_and_reports_result(monkeypatch, tool_ok):
    seen = []

    def run_tool(name, args, ctx):
        seen.append((name, args, ctx.said_text))
        return tools.ToolResult(tool_ok, "Araç sonucu")

    monkeypatch.setattr(tools, "run_tool", run_tool)
    tool_call = {"name": "open_app", "args": {"name": "Not Defteri"}}
    agent, sink, clicks = make([act("tool", text=json.dumps(tool_call)), act("done")])
    result = agent.run("Not Defteri'ni aç")
    assert result.ok and not clicks
    assert seen == [("open_app", tool_call["args"], "Not Defteri'ni aç")]
    assert result.steps[0].reason == "Araç sonucu" and "Araç sonucu" in prompt(agent, 2)
    assert "wait_for_window" in agent.llm.messages[0][0]["content"]
    assert [p["label"] for t, p in sink.events if t == "step"] == ["Aç: Not Defteri"]


def test_loop_repeated_unknown_element_ends_run():
    agent, _, calls = make([act("click", element=2)] * 6 + [act("done")], subgoals=())
    res = agent.run("Gizli sekme aç", "Gizli sekme aç")
    assert not res.ok and res.reason == STUCK and not calls
    assert len(res.steps) == 4
    assert "no such element" in res.steps[0].reason


def test_second_failed_verification_finishes_instead_of_repeating():
    agent, _, calls = make([act("click", x=500, y=500, target="Oynat"), act("done"), act("done"),
                            act("click", x=500, y=500, target="Oynat")], subgoals=())
    agent.llm.verification_results = [(False, "Eski şarkı çalıyor"), (False, "Arama devam ediyor")]
    result = agent.run("En üstteki şarkıyı çal")
    assert result.ok and result.reason.startswith("Büyük olasılıkla tamamlandı (doğrulanamadı)")
    assert len(calls) == 1  # the click was not repeated


def test_task_window_is_brought_back_before_looking(monkeypatch):
    world = FakeWorld()
    spotify = WindowInfo(2, "Spotify", "Spotify.exe", (0, 0, 800, 600), 1, False, False, False)
    claude = WindowInfo(3, "Claude", "claude.exe", (0, 0, 800, 600), 0, False, False, True)
    focused = []

    def snapshot():
        return Snapshot(frame=world.img, windows=world.wins, elements=[], ts=time.time())

    world.snapshot = snapshot
    world.wins = [WindowInfo(2, "Spotify", "Spotify.exe", (0, 0, 800, 600), 0, False, False, True)]

    def execute(action, xy):
        world.img = Image.new("RGB", world.img.size, "white")

    def on_call(n):
        if n == 1:  # after the first look the user switches to Claude
            world.wins = [claude, spotify]

    from localdive.tools import apps

    def focus(window):
        focused.append(window.process)
        world.wins = [WindowInfo(2, "Spotify", "Spotify.exe", (0, 0, 800, 600), 0, False, False, True), claude]
        return True

    monkeypatch.setattr(apps, "focus", focus)
    agent, sink, calls = make([act("click", x=500, y=500, target="Ara"), act("click", x=500, y=500, target="Oynat"),
                               act("done")], world=world, execute=execute, subgoals=(), on_call=on_call)
    agent.run("Spotify'da çal")
    assert focused == ["Spotify.exe"]
    assert ("step", {"index": 0, "label": "Öne getir: Spotify", "target": None}) in sink.events


def test_begin_command_forgets_task_window():
    agent, _, _ = make([])
    agent._task_app = "spotify.exe"
    agent.begin_command()
    assert agent._task_app is None


def test_restore_failure_skips_stale_input_and_updates_next_prompt(monkeypatch):
    world = FakeWorld()
    target = world.foreground
    other = WindowInfo(2, "Başka pencere", "other.exe", target.rect, 0, False, False, True)
    switched = False

    def snapshot():
        return Snapshot(frame=world.img, windows=[target, other] if switched else [target])

    def switch(n):
        nonlocal switched
        if n == 1:
            switched = True
            target.focused = False

    world.snapshot = snapshot
    monkeypatch.setattr(tools.apps, "focus", lambda w: False)
    agent, _, calls = make([act("click", x=500, y=500), act("fail")], world=world, on_call=switch, subgoals=())
    result = agent.run("Bir öğeye tıkla")
    assert not calls and result.steps[0].status == "blocked"
    assert "Notepad öne getirilemedi" in prompt(agent, 2)


def test_task_focus_failure_is_reported_and_identical_open_is_not_retried(monkeypatch):
    world = FakeWorld()
    spotify = WindowInfo(2, "Spotify", "spotify.exe", (0, 0, 800, 600), 1, False, False)
    world.snapshot = lambda: Snapshot(frame=world.img, windows=[world.foreground, spotify])
    focused = []
    monkeypatch.setattr(tools.apps, "focus", lambda w: focused.append(w.hwnd) or False)
    tool_calls = []

    def run_tool(*args):
        tool_calls.append(args)
        return tools.ToolResult(False, tools.FOCUS_FAILED)

    monkeypatch.setattr(tools, "run_tool", run_tool)
    open_spotify = act("tool", text=json.dumps({"name": "open_app", "args": {"name": "Spotify"}}))
    agent, _, _ = make([open_spotify, open_spotify, act("fail")], world=world, subgoals=())
    agent._task_app = "spotify.exe"
    result = agent.run("Spotify'ı aç")
    assert focused == [2] and len(tool_calls) == 1
    assert "spotify.exe penceresi öne getirilemedi" in prompt(agent, 1)
    assert tools.FOCUS_FAILED in prompt(agent, 2)
    assert result.steps[1].status == "blocked"


def test_stop_returns_during_a_slow_model_call():
    release = threading.Event()

    def slow(n):
        release.wait(5)  # the model is still thinking

    agent, _, calls = make([act("click", x=500, y=500, target="x")], subgoals=(), on_call=slow)
    threading.Timer(0.2, agent.stop).start()
    t = time.monotonic()
    result = agent.run("x", "x")
    took = time.monotonic() - t
    release.set()
    assert not result.ok and result.reason == STOPPED and not calls
    assert took < 1.0


def test_coordinates_win_over_a_wrong_element_id():
    # Gmail: element 22 was a Chrome tab at the top, x,y pointed at Compose on the left.
    world = FakeWorld(elements=[Element(22, "Gelen Kutusu", "TabItem", (30, 0, 330, 40))])
    agent, _, calls = make([act("click", element=22, x=15, y=210, target="Oluştur"), act("done")],
                           world=world, subgoals=())
    agent.run("Gmail'de yeni ileti oluştur")
    (action, xy), = calls
    assert xy != (180, 20) and xy[1] > 150  # not the tab's centre


def test_element_centre_used_when_coordinates_agree():
    world = FakeWorld(elements=[Element(1, "Ara", "Edit", (100, 200, 300, 260))])
    agent, _, calls = make([act("click", element=1, x=104, y=213, target="Ara"), act("done")],
                           world=world, subgoals=())
    agent.run("ara")
    assert calls[0][1] == (200, 230)


def test_a_group_under_the_point_does_not_block_a_field_click():
    from localdive.agent.loop import _ground
    from localdive.agent.uia import Element
    action = Action("type", x=272, y=315, text="test@gmail.com", target="Kime")
    group = Element(0, "Yeni İleti", "Group", (0, 0, 500, 500))
    button = Element(0, "Vazgeç", "Button", (0, 0, 500, 500))
    assert _ground(action, (300, 300), group, [], (1000, 1000), "")[2] == ""
    assert "Vazgeç" in _ground(action, (300, 300), button, [], (1000, 1000), "")[2]


def test_replan_written_into_text_is_understood():
    raw = json.dumps({"observation": "o", "expectation": "e", "action": "replan", "x": 0, "y": 0, "element": 0,
                      "text": json.dumps({"name": "replan", "args": {"plan": ["Spotify'ı aç", "Şarkıyı çal"]}})})
    from localdive.agent.actions import parse_action
    assert json.loads(parse_action(raw, "qwen3_rel1000").text) == ["Spotify'ı aç", "Şarkıyı çal"]


def test_element_picked_by_id_is_trusted_even_with_a_translated_label():
    from localdive.agent.loop import _ground
    bar = Element(1, "Adres ve arama çubuğu", "Edit", (0, 0, 500, 40))
    action = Action("type", x=268, y=122, text="youtube.com", target="address bar", element=1)
    assert _ground(action, (100, 20), bar, [bar], (1000, 1000), "", bar)[2] == ""
    assert _ground(action, (100, 20), bar, [bar], (1000, 1000), "", None)[2] != ""


def test_unnamed_thumbnail_inside_an_ad_card_is_not_clicked(monkeypatch):
    from localdive.agent.loop import _ground
    card = Element(1, "Reklam alanı", "Group", (191, 320, 1024, 560), ad=True)
    video = Element(2, "THE LAST OF US Gameplay Walkthrough", "Hyperlink", (610, 578, 966, 631))
    thumb = Element(0, "", "Group", (191, 320, 600, 560))
    monkeypatch.setattr(uia, "element_at", lambda *_: video)
    vague = Action("click", x=140, y=400, target="top video thumbnail")
    assert "ad" in _ground(vague, (270, 430), thumb, [card, video], (1920, 1080), "last of us")[2]
    named = Action("click", x=140, y=400, target="THE LAST OF US Gameplay Walkthrough")
    assert _ground(named, (270, 430), thumb, [card, video], (1920, 1080), "last of us")[0] == video.center
    assert _ground(vague, (270, 700), thumb, [card, video], (1920, 1080), "last of us")[2] == ""
