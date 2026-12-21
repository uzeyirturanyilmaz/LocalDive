import base64
import io
import threading
from dataclasses import replace
from itertools import repeat

import pytest
from PIL import Image

from localdive.agent.pilot import DECLINED, Pilot
from localdive.agent.uia import Element
from localdive.agent.venus import parse
from localdive.agent.world import Snapshot, WindowInfo
from localdive.config import Settings


class World:
    def __init__(self):
        self.frame = Image.new("RGB", (321, 181), "black")
        self.window = WindowInfo(1, "Tarayıcı", "chrome.exe", (0, 0, 321, 181), 0, False, False, True)

    def snapshot(self):
        return Snapshot(self.frame, windows=[self.window])

    def window_at(self, x, y):
        return self.window


class Input:
    def __init__(self):
        self.actions = []
        self.held_keys = set()
        self.releases = 0
        self.on_action = lambda: None

    def execute(self, action, point, end, **kwargs):
        self.actions.append((action, point, end))
        if action.kind == "key_down":
            self.held_keys.update(action.keys)
        self.on_action()

    def release(self):
        self.releases += 1
        self.held_keys.clear()


class Model:
    def __init__(self, script):
        self.script = iter(script)
        self.looks, self.verdicts = [], []
        self.prompts = []

    def chat(self, messages, **kwargs):
        if "Everything that was really done" in messages[-1]["content"][-1]["text"]:
            self.looks.append(messages)
            return self.verdicts.pop(0) if self.verdicts else ('{"complete": true, "why": ""}', {})
        self.prompts.append(messages)
        return next(self.script), {}

    def feedback(self, index=-1):
        return self.prompts[index][-1]["content"][-1]["text"]


class Events:
    def __init__(self):
        self.events = []
        self.answer = None

    def emit(self, event_type, **data):
        self.events.append((event_type, data))
        if event_type == "confirm" and self.answer is not None:
            self.answer(data["id"])


def pilot(script, **kwargs):
    device, world, events = Input(), World(), Events()
    agent = Pilot(Model(script), Settings(max_steps=12), events, world, input_device=device,
                  hit_test=kwargs.pop("hit_test", lambda *point: None), focused=lambda: None,
                  is_dialog=lambda: False, cursor_pos=lambda: (0, 0), **kwargs)
    agent._settle = lambda **kwargs: None
    return agent


@pytest.mark.parametrize("raw", [
    "os.system(command='whoami')", "__import__('os')", "Click(box=(1000, 0))",
    "Click(box=(True, 0))", "Click(box=(0, 0), box=(1, 1))", "Click(**{})",
    "Click((0, 0))", "Sequence(actions=[Click(), Unknown()])", "Swipe(amount=1.5)",
    "Sequence(actions=[Finished(), Click()])", "Click(); Click()", "<action>Click()",
])
def test_invalid_parse_is_atomic(raw):
    assert parse(raw) == []


def test_parse_sequence_and_normalize_keys():
    action, key, note = parse(
        "<think>Bir plan</think><action>Sequence(actions=[Drag(end=(999, 0)), "
        "Hotkey(keys=['Control_L', 'a'], repeat=2), Note(content='İstanbul')])</action>")
    assert action.end == (999, 0) and key.keys == ["ctrl", "a"] and key.repeat == 2
    assert note.text == "İstanbul"
    assert parse("Önce aç.\n</think>\n<action>Click()</action>")[0].kind == "click"


def test_sequence_refusal_reaches_model_and_stops_remaining_children():
    agent = pilot(["Sequence(actions=[Click(box=(999, 999)), Hotkey(keys=['win','r']), Click()])",
                   "Finished()", "CallUser(content='Başka bir yol gerekiyor.')"])
    result = agent.run("Bir görev")
    assert not result.ok and result.reason == "Başka bir yol gerekiyor."
    assert len(agent.hands.actions) == 1 and agent.hands.actions[0][1] == (320, 180)
    assert [s.status for s in result.steps] == ["executed", "blocked"]
    assert "Yasak kısayol" in agent.llm.feedback(1)
    assert "reddedildi" in agent.llm.feedback(2)
    assert agent.events.events[-1][1]["reason"] == result.reason


def test_sequence_truncates_on_foreground_change():
    agent = pilot(["Sequence(actions=[Click(), Type(content='metin')])", "CallUser(content='Pencere değişti.')"])
    agent.hands.on_action = lambda: setattr(agent.world, "window", replace(agent.world.window, hwnd=2))
    assert not agent.run("metin").ok
    assert len(agent.hands.actions) == 1 and "pencere değişti" in agent.llm.feedback(1)


def test_last_click_can_change_window():
    agent = pilot(["Sequence(actions=[Note(content='plan'), Click()])", "Finished(content='Açıldı.')"])
    agent.hands.on_action = lambda: setattr(agent.world, "window", replace(agent.world.window, hwnd=2))
    assert agent.run("Aç").ok


def test_notes_first_context_and_history_images():
    script = ["Note(content='Önce arama')", "Click()", "Note(content='Sonuç bulundu')",
              "Click()", "Finished()"]
    agent = pilot(script)
    result = agent.run("Bir görev", extra_context="Oturum dersi")
    assert result.ok and result.steps[0].action.text == "Önce arama"
    assert "Oturum dersi" in agent.llm.feedback(0) and "Oturum dersi" not in agent.llm.feedback()
    assert "Önce arama" in agent.llm.feedback() and "Sonuç bulundu" in agent.llm.feedback()
    assert [m["content"] for m in agent.llm.prompts[-1] if m["role"] == "assistant"] == script[:-1]
    pictures = [part["image_url"]["url"] for msg in agent.llm.prompts[-1]
                if isinstance(msg["content"], list) for part in msg["content"] if part["type"] == "image_url"]
    assert len(pictures) == 5
    assert all(Image.open(io.BytesIO(base64.b64decode(pic.split(",")[1]))).size == (321, 181) for pic in pictures)


def test_stuck_and_invalid_limits():
    agent = pilot(repeat("Click()"))
    result = agent.run("Tıkla")
    assert not result.ok and len(result.steps) == 5
    assert "Farklı bir yol dene" in agent.llm.feedback(3)
    agent = pilot(repeat("nonsense"))
    assert not agent.run("Tıkla").ok and len(agent.llm.prompts) == 3


def test_finished_without_execution_retries_only_once():
    agent = pilot(repeat("Finished()"))
    assert not agent.run("Tıkla").ok
    assert len(agent.llm.prompts) == 2


@pytest.mark.parametrize("accept", [True, False])
def test_confirmation_acceptance_decline_and_real_target(accept):
    hit = Element(1, "Gönder", "Button", (10, 10, 40, 40))
    agent = pilot(["Click()", "Finished()"], hit_test=lambda *_: hit, confirm_timeout=0.1)
    agent.events.answer = lambda rid: agent.answer_confirm(rid, accept)
    result = agent.run("Mesajı gönder")
    assert result.ok is accept
    assert result.steps[0].status == ("confirmed" if accept else "declined")
    assert result.steps[0].action.target == "Gönder"
    if accept:
        assert "Gönder" in agent.llm.feedback()
    else:
        assert result.reason == DECLINED and not agent.hands.actions


def test_stop_cancels_model_and_releases_held_keys():
    agent = pilot(["KeyDown(keys=['shift'])"])
    entered, cancelled = threading.Event(), threading.Event()
    chat = agent.llm.chat

    def slow(messages, *, cancel, **kwargs):
        if not agent.llm.prompts:
            return chat(messages)
        entered.set()
        if cancel.wait(2):
            cancelled.set()
        return "Finished()", {}

    agent.llm.chat = slow
    result = []
    thread = threading.Thread(target=lambda: result.append(agent.run("Tuşu basılı tut")))
    thread.start()
    assert entered.wait(2) and agent.hands.held_keys == {"shift"}
    agent.stop()
    assert not agent.hands.held_keys and cancelled.wait(1)
    thread.join(1)
    assert result[0].reason == "Kullanıcı durdurdu"


def test_fresh_second_look_sends_the_model_back_once():
    hit = Element(1, "taslak.txt", "ListItem", (10, 10, 40, 40))
    agent = pilot(["RightClick()", "Finished()", "Click()", "Finished()"], hit_test=lambda *_: hit)
    agent.llm.verdicts = [('<think>menu open</think>{"complete": false, "why": "Bağlam menüsü açık, ad değişmedi."}', {})]
    assert agent.run("adını final yap").ok
    assert len(agent.llm.looks) == 1  # never argues for ever
    look = agent.llm.looks[0][-1]["content"][-1]["text"]
    assert "Sağ tıkla · taslak.txt" in look and len(agent.llm.looks[0]) == 1
    assert "ad değişmedi" in agent.llm.feedback(2)
    assert "click" in str(agent.hands.actions[-1])


def test_unusable_second_look_does_not_block_the_end():
    agent = pilot(["Click()", "Finished()"])
    agent.llm.verdicts = [("hmm", {})]
    assert agent.run("Tıkla").ok


def test_technical_element_names_are_left_out():
    from localdive.agent.pilot import _plain_name
    assert [_plain_name(n) for n in ("DesktopWindowXamlSource", "CoreInput", "PopupHost")] == ["", "", ""]
    assert all(_plain_name(n) == n for n in ("Yeni", "Hesap Makinesi", "YouTube Ana Sayfası", "KARTAL-472", "taslak.txt", "OK"))


def test_conversation_only_grows_until_old_pictures_leave_together():
    agent = pilot(["Click()"] * 9 + ["Finished()"])
    colours = iter(range(1, 200))
    agent.hands.on_action = lambda: setattr(agent.world, "frame", Image.new("RGB", (321, 181), (next(colours) * 97 % 256,) * 3))
    assert agent.run("Bir görev\n(Possible meaning, in case speech recognition misheard a word: Do it)").ok
    prompts = agent.llm.prompts
    grown = [prompts[i + 1][:len(prompts[i])] == prompts[i] for i in range(len(prompts) - 1)]
    assert grown.count(False) == 1  # one clean-up in ten steps, otherwise an exact continuation

    def pictures(messages):
        return sum(part["type"] == "image_url" for m in messages if isinstance(m["content"], list) for part in m["content"])
    assert max(map(pictures, prompts)) == 6 and min(map(pictures, prompts[2:])) == 3
    assert "Do it" not in prompts[0][0]["content"] and "Do it" in prompts[0][2]["content"][0]["text"]


def test_screen_that_changes_before_the_first_word_is_looked_at_again():
    agent = pilot(["Click()", "Finished()"])
    chat, looked = agent.llm.chat, []

    def late(messages, *, cancel=None, on_text=None, **kwargs):
        looked.append(messages)
        if len(looked) == 1:
            agent.world.frame = Image.new("RGB", (321, 181), "white")
            assert cancel.wait(2)
            raise RuntimeError("cancelled")
        return chat(messages, **kwargs)

    agent.llm.chat = late
    assert agent.run("Tıkla").ok
    assert len(agent.hands.actions) == 1 and len(agent.llm.prompts) == 2


def test_warm_start_uses_the_picture_the_server_has_already_read():
    agent = pilot(["Click()", "Finished()"])
    agent.llm.remote = True
    chat, warmed = agent.llm.chat, []

    def spy(messages, **kwargs):
        if kwargs.get("own_connection"):
            warmed.append(messages)
            return "", {}
        return chat(messages, **kwargs)

    agent.llm.chat = spy
    agent.warm("Tıkla")
    assert agent.run("Tıkla\n(Possible meaning, in case speech recognition misheard a word: Click)").ok
    assert agent.llm.prompts[0][:2] == warmed[0]
    agent.warm("Merhaba")
    cancel = agent._warm[2]
    agent.cool()
    assert cancel.is_set() and agent._warm is None
