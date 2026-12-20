"""Text-only intent routing and conversational answers."""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass


@dataclass
class Route:
    intent: str
    reply: str | None
    tool_calls: list[dict]
    needs_vision: bool
    task_text: str
    creative: bool
    confidence: float
    lang: str


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.casefold().replace("ı", "i"))
    return " ".join(re.findall(r"[^\W_]+", "".join(c for c in text if not unicodedata.combining(c))))


CHAT = {
    "duyuyor musun": ("tr", "Evet, seni duyuyorum."),
    "beni duyuyor musun": ("tr", "Evet, seni duyuyorum."),
    "orada misin": ("tr", "Evet, buradayım."),
    "merhaba": ("tr", "Merhaba!"),
    "tesekkurler": ("tr", "Rica ederim."),
    "nasilsin": ("tr", "İyiyim, teşekkürler."),
    "can you hear me": ("en", "Yes, I can hear you."),
    "are you there": ("en", "Yes, I'm here."),
    "hello": ("en", "Hello!"),
    "thanks": ("en", "You're welcome."),
}
STOP_WORDS = {"dur", "durdur", "stop"}
TURKISH_WORDS = set("nedir kimdir ne zaman nasil neden nicin nerede hangi kac bir yazar misin bana sence"
                    " ac dur durdur iptal defteri siir yaz bugun merhaba tesekkurler evet hayir".split())
QUESTION = re.compile(r"\b(?:nedir|kimdir|ne zaman|what is|who is|how)\b")
ACTION = re.compile(
    r"\b(?:(?:ac|kapat|tikla|yaz|ara|gonder|sil|ode|paylas|goster|indir|oynat|degistir|kaydet|"
    r"bas|yap|olustur|ekle|gec|sec|git|cal)(?:[ae]?bilir|[aeıiuü]r|[ae]?r)?|"
    r"open|launch|close|click|type|write|search|send|delete|pay|post|show|"
    r"download|play|change|save|press|create|add|go|visit|switch)\b"
)
INTENTS = ["chat", "question", "task", "stop", "clarify"]
SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"enum": INTENTS},
        "tool_calls": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "args": {"type": "object", "additionalProperties": True}},
                "required": ["name", "args"],
                "additionalProperties": False,
            },
        },
        "needs_vision": {"type": "boolean"},
        "task_text": {"type": "string"},
        "creative": {"type": "boolean"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "lang": {"enum": ["tr", "en"]},
        "reply": {"type": "string"},
    },
    "required": ["intent", "tool_calls", "needs_vision", "task_text", "creative", "confidence", "lang"],
    "additionalProperties": False,
}


def detect_language(text: str) -> str:
    words = set(normalize(text).split())
    if re.search(r"[çğıöşüÇĞİÖŞÜ]", text) or words & TURKISH_WORDS:
        return "tr"
    return "en"


def stop_requested(text: str, task_running: bool = False) -> bool:
    words = normalize(text)
    for wake in ("hey local dive ", "hey localdive ", "local dive ", "localdive ", "lokal dive "):
        if words.startswith(wake):
            words = words.removeprefix(wake)
            break
    return words in STOP_WORDS or (task_running and words == "iptal")


PLAY = re.compile(r"(?:cal|oynat|dinle|play)\w*")
FILLER = set("bir bu su o ve ile da de ta te icin lutfen bana beni misin musun mi mu simdi hemen "
             "the a an to on in at for please me my and now".split())


def covers(text: str, tool_calls: list[dict]) -> bool:
    """True when the tool calls carry every content word of the request, so running them finishes it.

    "Spotify'ı aç" + open_app(Spotify) is covered; "Spotify'dan Ahmet Kaya çal" + open_app(Spotify) is
    not ("ahmet", "kaya" and the play request are missing), so the vision agent has to continue."""
    arg_words: set[str] = set()
    for call in tool_calls:
        for value in (call.get("args") or {}).values():
            for item in value if isinstance(value, list) else [value]:
                if isinstance(item, str):
                    arg_words.update(w for w in normalize(item).split() if len(w) >= 3)
    names = {call.get("name") for call in tool_calls}
    if names == {"media"}:
        return True  # playback / volume keys are the whole request
    for word in normalize(text).split():
        if PLAY.fullmatch(word):
            if "media" not in names:
                return False
            continue
        if len(word) < 3 or word in FILLER or ACTION.fullmatch(word):
            continue
        if not any(word.startswith(a) or a.startswith(word) for a in arg_words):
            return False
    return True


def route(text: str, llm, context: dict) -> Route:
    normalized = normalize(text)
    lang = detect_language(text)
    if stop_requested(text, bool(context.get("task_running"))):
        return Route("stop", None, [], False, text, False, 1.0, lang)
    if normalized in CHAT:
        lang, reply = CHAT[normalized]
        return Route("chat", reply, [], False, text, False, 1.0, lang)
    if (QUESTION.search(normalized) or text.rstrip().endswith("?")) and not ACTION.search(normalized):
        return Route("question", None, [], False, text, False, 1.0, lang)

    try:
        from .tools import TOOL_SPECS
    except ImportError:
        TOOL_SPECS = []
    raw, _ = llm.chat([
        {"role": "system", "content": (
            "Classify this Turkish or English utterance. Chat is small talk; question is information "
            "or creative writing for the conversation; task requests an action on the computer. "
            "For tasks preserve the original goal and literal wording in task_text. "
            "Select only listed tools with {name, args}. Set needs_vision if tools alone cannot "
            "finish the whole task. If the user wants newly composed text written into an app, "
            "use task with creative=true, and leave the text argument of type_text empty. "
            "For a conversational creative request set creative=true. Use stop only for an "
            "explicit stop request for the assistant. 'İptal' only stops an ongoing task. "
            "For unclear requests use clarify and ask "
            "one short question. Any reply must be short and in the user's language."
        )},
        {"role": "user", "content": json.dumps(
            {"text": text, "foreground_title": context.get("foreground_title", ""), "tools": TOOL_SPECS},
            ensure_ascii=False,
        )},
    ], schema=SCHEMA)
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    confidence = value.get("confidence")
    confidence = float(confidence) if type(confidence) in (int, float) and 0 <= confidence <= 1 else 0.0
    lang = value["lang"] if value.get("lang") in ("tr", "en") else lang
    intent = value.get("intent")
    reply = value.get("reply")
    reply = reply.strip() if isinstance(reply, str) and reply.strip() else None
    if confidence < 0.6 or intent not in INTENTS or intent == "clarify" or normalized == "iptal":
        prompt = "Ne yapmamı istersin?" if lang == "tr" else "What would you like me to do?"
        if intent == "clarify" and reply and len(reply) <= 100 and reply.endswith("?") and reply.count("?") == 1:
            prompt = reply
        return Route("clarify", prompt, [], False, text, False, confidence, lang)
    calls = value.get("tool_calls")
    valid_calls = isinstance(calls, list) and all(
        isinstance(call, dict) and isinstance(call.get("name"), str) and call["name"].strip()
        and isinstance(call.get("args"), dict) for call in calls
    )
    task = value.get("task_text")
    return Route(intent, reply, calls if intent == "task" and valid_calls else [],
                 value.get("needs_vision") is not False or not valid_calls,
                 task.strip() if isinstance(task, str) and task.strip() else text,
                 value.get("creative") is True, confidence, lang)


def answer(llm, text: str, history: list[dict], creative: bool) -> str:
    instruction = (
        "Respond in the user's language (Turkish or English). "
        "For creative requests, return just the requested content, ready to use. "
        "For other requests, give a short answer natural to say aloud. "
        "If you rely on your own knowledge for a factual answer, briefly say so."
    )
    reply, _ = llm.chat(
        [{"role": "system", "content": instruction}, *history[-12:], {"role": "user", "content": text}],
        max_tokens=512 if creative else 256, temperature=0.7 if creative else 0.3,
    )
    return reply.strip()
