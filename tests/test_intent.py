import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from localdive.intent import answer, covers, route


@pytest.mark.parametrize(("text", "expected", "lang"), [
    ("Can you hear me?", "chat", "en"),
    ("ARE YOU THERE?", "chat", "en"),
    ("Hello!", "chat", "en"),
    ("Thanks.", "chat", "en"),
    ("Duyuyor musun?", "chat", "tr"),
    ("ORADA MISIN?", "chat", "tr"),
    ("TEŞEKKÜRLER!", "chat", "tr"),
    ("Nasılsın?", "chat", "tr"),
    ("DURDUR.", "stop", "tr"),
    ("Stop!", "stop", "en"),
    ("İPTAL!", "stop", "tr"),
    ("Kuantum nedir", "question", "tr"),
    ("Turing kimdir?", "question", "tr"),
    ("Toplantı ne zaman", "question", "tr"),
    ("What is lightning", "question", "en"),
    ("How far away is Mars", "question", "en"),
    ("Is it raining?", "question", "en"),
])
def test_rules(text, expected, lang):
    llm = Mock()
    result = route(text, llm, {"task_running": True})
    assert (result.intent, result.lang) == (expected, lang)
    assert result.tool_calls == []
    assert bool(result.reply) == (expected == "chat")
    llm.chat.assert_not_called()


def test_tool_route_and_context(monkeypatch):
    tools = [{"name": "open_app", "description": "Open an app", "args": {"type": "object"}}]
    monkeypatch.setitem(sys.modules, "localdive.tools", SimpleNamespace(TOOL_SPECS=tools))
    calls = [{"name": "open_app", "args": {"name": "Notepad"}}]
    llm = Mock()
    llm.chat.return_value = (json.dumps({
        "intent": "task", "tool_calls": calls, "needs_vision": False, "task_text": "Open Notepad",
        "creative": False, "confidence": 0.98, "lang": "en",
    }), {})
    decision = route("Could you open Notepad?", llm, {"foreground_title": "Desktop"})
    assert decision.tool_calls == calls
    assert decision.intent == "task" and not decision.needs_vision
    llm.chat.assert_called_once()
    messages, = llm.chat.call_args.args
    assert all(isinstance(m["content"], str) for m in messages)
    assert json.loads(messages[-1]["content"])["foreground_title"] == "Desktop"
    assert json.loads(messages[-1]["content"])["tools"] == tools
    assert "tool_calls" in llm.chat.call_args.kwargs["schema"]["required"]


@pytest.mark.parametrize("raw", ['{"intent":"task","confidence":0.3,"lang":"tr"}', "invalid", "[]"])
def test_unreliable_route_clarifies(raw):
    llm = Mock()
    llm.chat.return_value = raw, {}
    result = route("Bir şey yap", llm, {})
    assert result.intent == "clarify"
    assert result.reply == "Ne yapmamı istersin?"
    assert not result.tool_calls


@pytest.mark.parametrize(("creative", "temperature"), [(True, 0.7), (False, 0.3)])
def test_answer_uses_recent_history_and_temperature(creative, temperature):
    llm = Mock()
    llm.chat.return_value = " A short answer. ", {}
    history = [{"role": role, "content": str(i)} for i in range(8) for role in ("user", "assistant")]
    assert answer(llm, "Tell me more", history, creative) == "A short answer."
    messages, = llm.chat.call_args.args
    assert messages[1:-1] == history[-12:]
    assert messages[-1] == {"role": "user", "content": "Tell me more"}
    assert llm.chat.call_args.kwargs["temperature"] == temperature


@pytest.mark.parametrize(("text", "calls", "expected"), [
    ("Spotify'ı aç", [{"name": "open_app", "args": {"name": "Spotify"}}], True),
    ("Open Notepad", [{"name": "open_app", "args": {"name": "Notepad"}}], True),
    ("Spotify'dan Ahmet Kaya çal", [{"name": "open_app", "args": {"name": "Spotify"}}], False),
    ("Spotify'da Ahmet Kaya ara", [{"name": "web_search", "args": {"query": "Ahmet Kaya", "site": "spotify"}}], True),
    ("YouTube'da lofi müzik ara", [{"name": "web_search", "args": {"query": "lofi müzik", "site": "youtube"}}], True),
    ("gizli sekme aç", [{"name": "press", "args": {"keys": ["ctrl", "shift", "n"]}}], False),
    ("sesi kıs", [{"name": "media", "args": {"action": "volume_down"}}], True),
])
def test_covers(text, calls, expected):
    assert covers(text, calls) is expected


def test_router_never_types_the_command_blind():
    llm = SimpleNamespace(chat=lambda *a, **k: (json.dumps(dict(
        intent="task", confidence=0.9, lang="tr", creative=False, needs_vision=False, task_text="Gizli sekme aç",
        tool_calls=[{"name": "focus_window", "args": {"title": "Chrome"}},
                    {"name": "type_text", "args": {"text": "Gizli sekme aç."}}])), {}))
    decision = route("Gizli sekme aç.", llm, {})
    assert [c["name"] for c in decision.tool_calls] == ["open_private"]
    assert decision.needs_vision


def test_router_gets_context():
    seen = {}

    def chat(messages, **kwargs):
        seen.update(json.loads(messages[1]["content"]))
        return json.dumps(dict(intent="task", confidence=0.9, lang="tr", creative=False, needs_vision=True,
                               task_text="x", tool_calls=[])), {}
    route("Billie Eilish araması yap", SimpleNamespace(chat=chat),
          {"foreground_app": "Spotify.exe", "previous_command": "Spotify aç"})
    assert seen["foreground_app"] == "Spotify.exe" and seen["previous_command"] == "Spotify aç"


@pytest.mark.parametrize("text", ["Billie Eilish araması yap.", "Billie Eilish aramasını yap"])
def test_covers_noun_form_of_search(text):
    assert covers(text, [{"name": "web_search", "args": {"query": "Billie Eilish", "site": "spotify"}}])


def test_media_is_dropped_when_combined_with_other_tools():
    llm = SimpleNamespace(chat=lambda *a, **k: (json.dumps(dict(
        intent="task", confidence=0.9, lang="tr", creative=False, needs_vision=False, task_text="x",
        tool_calls=[{"name": "web_search", "args": {"query": "Billie Eilish", "site": "spotify"}},
                    {"name": "media", "args": {"action": "play_pause"}}])), {}))
    decision = route("Spotify'da Billie Eilish ara ve en üstteki şarkıyı çal", llm, {})
    assert [c["name"] for c in decision.tool_calls] == ["web_search"] and decision.needs_vision


def test_bare_media_request_keeps_media():
    llm = SimpleNamespace(chat=lambda *a, **k: (json.dumps(dict(
        intent="task", confidence=0.9, lang="en", creative=False, needs_vision=False, task_text="x",
        tool_calls=[{"name": "media", "args": {"action": "play_pause"}}])), {}))
    assert [c["name"] for c in route("Stop the music.", llm, {}).tool_calls] == ["media"]


@pytest.mark.parametrize(("text", "calls", "expected"), [
    ("Spotify'dan Ahmet Kaya aramasını yap.", [{"name": "web_search", "args": {"query": "Ahmet Kaya", "site": "spotify"}}], True),
    ("Üçüncü şarkısını çal", [{"name": "media", "args": {"action": "next"}}], False),
    ("Stop the music.", [{"name": "media", "args": {"action": "play_pause"}}], True),
    ("Müziği durdur", [{"name": "media", "args": {"action": "play_pause"}}], True),
    ("Sonraki şarkıya geç", [{"name": "media", "args": {"action": "next"}}], True),
])
def test_covers_suffixes_and_media(text, calls, expected):
    assert covers(text, calls) is expected


def test_single_stray_word_gets_clarify_not_a_long_answer():
    llm = SimpleNamespace(chat=lambda *a, **k: (json.dumps(dict(
        intent="chat", confidence=0.9, lang="en", creative=False, needs_vision=False, task_text="though",
        tool_calls=[], reply="Yeah, I get it. You're probably thinking about something specific.")), {}))
    decision = route("though.", llm, {})
    assert decision.intent == "clarify" and decision.reply == "Sorry, I didn't catch that. Say it again?"


@pytest.mark.parametrize(("text", "llm_intent", "creative", "expected"), [
    ("ChatGPT'ye merhaba, benim adım LocalDive mesajını gönder.", "chat", False, "task"),
    ("Bana kısa bir şiir yaz.", "task", True, "question"),
    ("Not Defteri'ne kısa bir şiir yaz.", "task", True, "task"),
    ("Merhaba, nasılsın?", "chat", False, "question"),  # ends with ? -> answered on screen
])
def test_named_target_decides_task_or_reply(text, llm_intent, creative, expected):
    llm = SimpleNamespace(chat=lambda *a, **k: (json.dumps(dict(
        intent=llm_intent, confidence=0.9, lang="tr", creative=creative, needs_vision=True, task_text=text,
        tool_calls=[], reply="Merhaba!")), {}))
    assert route(text, llm, {}).intent == expected


@pytest.mark.parametrize(("text", "query"), [
    ("Spotify uygulamasında Billie Eilish ara ve bir şarkısını çal", "Billie Eilish"),
    ("Spotify'dan Ahmet Kaya çal", "Ahmet Kaya"),
    ("Spotify aç, Billie Eilish için arama yap ve en üstteki şarkıyı çal", "Billie Eilish"),
    ("play Arctic Monkeys on Spotify", "Arctic Monkeys"),
])
def test_spotify_requests_always_use_spotify_search(text, query):
    llm = SimpleNamespace(chat=lambda *a, **k: (json.dumps(dict(
        intent="task", confidence=0.9, lang="tr", creative=False, needs_vision=True, task_text=text,
        tool_calls=[{"name": "open_app", "args": {"name": "Spotify"}}])), {}))
    decision = route(text, llm, {})
    assert decision.tool_calls == [{"name": "web_search", "args": {"query": query, "site": "spotify"}}]


@pytest.mark.parametrize("text,keys,kept", [
    ("Gmail'de bir taslak oluştur", ["enter"], False),
    ("Enter tuşuna bas", ["enter"], True),
    ("Yeni sekme aç", ["ctrl", "t"], True),
])
def test_router_does_not_press_plain_keys_blind(text, keys, kept):
    reply = json.dumps({"intent": "task", "reply": None, "task_text": text, "needs_vision": False, "creative": False,
                        "confidence": 0.9, "lang": "tr", "tool_calls": [{"name": "press", "args": {"keys": keys}}]})
    result = route(text, SimpleNamespace(chat=lambda *a, **k: (reply, {})), {})
    assert bool(result.tool_calls) is kept
    assert kept or result.needs_vision


@pytest.mark.parametrize("text,done", [
    ("Gmail'de test@gmail.com adresine merhaba yazan bir taslak oluştur ama gönderme", True),
    ("Gmail'de test@gmail.com adresine merhaba yazan bir taslak oluştur", True),
    ("test@gmail.com adresine merhaba yaz ve gönder", False),
    ("Ayşe'ye yarın gelemiyorum diye mail yaz", False),
])
def test_a_filled_draft_finishes_the_request_unless_it_must_be_sent(text, done):
    assert covers(text, [{"name": "compose_email", "args": {"to": "test@gmail.com", "body": "merhaba"}}]) is done


@pytest.mark.parametrize("text,calls,args", [
    ("Chrome'da gizli pencere aç ve youtube.com adresine git",
     [{"name": "open_app", "args": {"name": "Chrome"}}, {"name": "open_url", "args": {"url": "https://www.youtube.com"}}],
     {"url": "https://www.youtube.com"}),
    ("Gizli sekme aç", [{"name": "press", "args": {"keys": ["ctrl", "shift", "n"]}}], {}),
])
def test_private_window_opens_in_one_call(text, calls, args):
    reply = json.dumps({"intent": "task", "reply": None, "task_text": text, "needs_vision": False, "creative": False,
                        "confidence": 0.9, "lang": "tr", "tool_calls": calls})
    result = route(text, SimpleNamespace(chat=lambda *a, **k: (reply, {})), {})
    assert result.tool_calls == [{"name": "open_private", "args": args}]
    assert covers(text, result.tool_calls) and not result.needs_vision
