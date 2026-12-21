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
PILOT_SCHEMA = {
    "type": "object",
    "properties": {
        **{key: SCHEMA["properties"][key] for key in
           ("intent", "confidence", "lang", "creative", "task_text")},
        "clarify_question": {"type": "string"},
        "reply": SCHEMA["properties"]["reply"],
    },
    "required": ["intent", "confidence"],  # every written field costs time before the task starts
    "additionalProperties": False,
}


def _route_pilot(text, llm, context, lang) -> Route:
    raw, _ = llm.chat([
        {"role": "system", "content": (
            "Classify the utterance as chat, question, task, clarify, or stop. "
            "Chat is small talk. A question asks for information or writing in the conversation. "
            "A task requests an action on the computer. Stop means an explicit request to stop the assistant. "
            "Set creative only if the user asks for original writing. Use recent commands and the foreground "
            "to resolve references. In task_text give a hint only if speech recognition may have misheard "
            "the request. For an unclear request use clarify and ask one short clarify_question. "
            "Use the user's language for the reply, question or task_text. "
            "Leave out every field that has nothing to say: a clear task needs only intent and confidence."
        )},
        {"role": "user", "content": json.dumps({
            key: context[key] for key in ("foreground_title", "foreground_app", "previous_command", "recent")
            if key in context
        } | {"text": text}, ensure_ascii=False)},
    ], schema=PILOT_SCHEMA)
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    lang = value["lang"] if value.get("lang") in ("tr", "en") else lang
    confidence = value.get("confidence")
    confidence = float(confidence) if type(confidence) in (int, float) and 0 <= confidence <= 1 else 0.0
    intent = value.get("intent")
    if confidence < 0.6 or intent not in INTENTS or intent == "clarify" or normalize(text) == "iptal":
        question = value.get("clarify_question")
        if not (intent == "clarify" and isinstance(question, str)
                and len(question) <= 100 and question.endswith("?") and question.count("?") == 1):
            question = "Ne yapmamı istersin?" if lang == "tr" else "What would you like me to do?"
        return Route("clarify", question, [], False, "", False, confidence, lang)
    reply, hint = value.get("reply"), value.get("task_text")
    return Route(intent, reply.strip() or None if isinstance(reply, str) else None, [], intent == "task",
                 hint.strip() if isinstance(hint, str) else "", value.get("creative") is True, confidence, lang)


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
             "the a an to on in at for please me my and now "
             "adres adresi adresine adresini site sitesi sitesine sitesini web".split())
# Case endings left over after an apostrophe ("Spotify'dan" -> "spotify", "dan").
SUFFIXES = set("dan den tan ten nda nde ndan nden yi yu ya ye nin nun yla yle la le dir dur".split())
# Words a bare playback/volume request is made of; anything else ("üçüncü") needs the screen.
MEDIA_WORDS = set("ses sesi sesini muzik muzigi muzigin sarki sarkiyi sarkiya sonraki onceki biraz kis kis "
                  "artir azalt yukselt alcalt durdur duraklat devam ettir et gec kapat ac tamamen "
                  "stop pause resume continue next previous skip music song track volume up down mute unmute "
                  "turn louder quieter".split())


NOUN_SUFFIX = re.compile(r"(?:masini|mesini|masina|mesine|masi|mesi|ma|me)$")


def _is_action(word: str) -> bool:
    """A verb, or its noun form ("araması", "aramasını", "açma")."""
    if ACTION.fullmatch(word):
        return True
    stem = NOUN_SUFFIX.sub("", word)
    return stem != word and bool(ACTION.fullmatch(stem))


_SPOTIFY_VERB = re.compile(r"\b(?:ara\w*|arat\w*|cal\w*|oynat\w*|dinle\w*|search|play|listen)\b")
_SPOTIFY_DROP = re.compile(
    r"^(?:spotify\w*|uygulama\w*|app|ara\w*|arat\w*|arama\w*|cal\w*|oynat\w*|dinle\w*|play|search|listen|"
    r"for|on|in|the|and|to|a|ve|bir|en|ustteki|ilk|sarki\w*|parca\w*|muzik\w*|icin|ile|yap|ac|acip|sonra|then|"
    r"song|songs|music|top|first|by|one|of|his|her|their|onun|birini|bi)$")


def spotify_query(text: str) -> str:
    """What to search for in "Spotify uygulamasında Billie Eilish ara ve bir şarkısını çal" -> "Billie Eilish"."""
    kept = []
    for word in re.findall(r"[^\s,.!?;:]+", text):
        head = (normalize(word).split() or [""])[0]
        if head and not _SPOTIFY_DROP.match(head):
            kept.append(re.split(r"['’]", word)[0])
    return " ".join(kept).strip()


def _spotify_search(text: str, calls: list[dict], needs_vision: bool) -> tuple[list[dict], bool]:
    """Spotify search/play requests always search through the app's own search URI. The 8B model could
    not find Spotify's search box (it clicked the album list 16 times), and the router often only
    opened the app."""
    normalized = normalize(text)
    if "spotify" not in normalized or not _SPOTIFY_VERB.search(normalized):
        return calls, needs_vision
    if any(c["name"] == "web_search" and c["args"].get("site") == "spotify" for c in calls):
        return calls, needs_vision
    query = spotify_query(text)
    if not query:
        return calls, needs_vision
    calls = [c for c in calls if c["name"] not in ("open_app", "web_search", "type_text", "press")]
    return [*calls, {"name": "web_search", "args": {"query": query, "site": "spotify"}}], needs_vision


def _names_a_target(text: str) -> bool:
    """True when the request names where to act: an app/site/proper noun after the first word
    ("ChatGPT'ye", "Not Defteri'ne", "Spotify") or a word with a case ending after an apostrophe."""
    words = re.findall(r"[^\s,.!?;:]+", text)
    return any("'" in w or "’" in w or (i > 0 and w[:1].isupper()) for i, w in enumerate(words))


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
                    if host := re.match(r"https?://(?:www\.)?([^/:?#]+)", item):
                        arg_words.update((host[1], host[1].split(".")[0]))
        if call.get("name") == "open_private":
            arg_words.update("gizli incognito inprivate private sekme pencere mod tab window tarayici browser "
                             "chrome brave edge firefox opera".split())
    names = {call.get("name") for call in tool_calls}
    if names == {"compose_email"}:
        # The filled draft is the whole request, unless the user also wants it sent (the agent then clicks
        # Send, which asks for a confirmation).
        return not SEND.search(normalize(text)) and "@" in text
    words = normalize(text).split()
    if names == {"media"}:
        # Playback/volume keys are the whole request only when nothing else is asked ("sesi kıs");
        # "üçüncü şarkısını çal" was "finished" by pressing next.
        return all(w in MEDIA_WORDS or w in FILLER or w in SUFFIXES or len(w) < 3 or _is_action(w)
                   for w in words)
    for word in words:
        if PLAY.fullmatch(word):
            if "media" not in names:
                return False
            continue
        if len(word) < 3 or word in FILLER or word in SUFFIXES or _is_action(word):
            continue
        if not any(word.startswith(a) or a.startswith(word) for a in arg_words):
            return False
    return True


SEND = re.compile(r"\b(?:gonder(?!me)\w*|yolla(?!ma)\w*|send|mail at(?!ma)\w*)\b")


_PRIVATE = re.compile(r"\b(?:gizli|incognito|inprivate|private)\w*\s+(?:sekme|pencere|mod|tarayici|tab|window|brows)\w*")


def _private_window(text: str, calls: list[dict]) -> list[dict]:
    """"Gizli sekme aç" goes through the browser's own private-window switch, together with the site when one
    is named; opening the browser first and pressing keys loaded the site in the normal window."""
    normalized = normalize(text)
    if not _PRIVATE.search(normalized) or re.search(r"\b(?:kapat|close|cik)\w*", normalized):
        return calls
    from .tools import search_url
    url = ""
    for c in calls:
        if c["name"] in ("open_url", "open_private") and c["args"].get("url"):
            url = c["args"]["url"]
        elif c["name"] == "web_search" and c["args"].get("query") and c["args"].get("site") != "spotify":
            url = search_url(c["args"]["query"], c["args"].get("site") or "google")
    rest = [c for c in calls if c["name"] not in ("open_app", "open_url", "open_private", "web_search", "press",
                                                  "wait_for_window", "focus_window")]
    return [{"name": "open_private", "args": {"url": url} if url else {}}, *rest]


def _plain_key(args: dict) -> bool:
    keys = args.get("keys", args.get("key", []))
    keys = re.split(r"[+\s]+", keys) if isinstance(keys, str) else keys
    return isinstance(keys, list) and not any(str(k).casefold() in ("ctrl", "control", "alt", "win", "shift")
                                              or re.fullmatch(r"f\d+", str(k).casefold()) for k in keys)


def route(text: str, llm, context: dict) -> Route:
    normalized = normalize(text)
    lang = detect_language(text)
    if stop_requested(text, bool(context.get("task_running"))):
        return Route("stop", None, [], False, text, False, 1.0, lang)
    if normalized in CHAT:
        lang, reply = CHAT[normalized]
        return Route("chat", reply, [], False, text, False, 1.0, lang)
    if context.get("engine") == "pilot":
        return _route_pilot(text, llm, context, lang)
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
            "Stopping or pausing music is media play_pause, not mute. 'recent' lists this session's latest commands and their results: use it for references ('üçüncü şarkı' = the third result of the last search, 'onu', 'aynısını'). A browser request without a name ('tarayıcı', 'browser') means default_browser. "
            "Select only listed tools with {name, args}. Set needs_vision if tools alone cannot "
            "finish the whole task. If the user wants newly composed text written into an app, "
            "use task with creative=true, and leave the text argument of type_text empty. "
            "For a conversational creative request set creative=true. Use stop only for an "
            "explicit stop request for the assistant. 'İptal' only stops an ongoing task. "
            "For unclear requests use clarify and ask "
            "one short question. Any reply must be short and in the user's language. "
            "The text comes from speech recognition and may contain a misheard word (for example "
            "'aromasi' for 'araması', 'search'): read it by meaning together with the foreground app and the "
            "previous command, and write the intended request in task_text. Use creative only when the user "
            "explicitly asks for new text to be written or composed. If the user is working in an app "
            "(foreground_app or previous_command, for example Spotify) and asks to search or play something "
            "without naming a place, do it in that app. Do not use type_text to type the user's command; "
            "typing is left to the agent that sees the screen. "
            "For writing, drafting or sending an e-mail use compose_email alone (not open_app or open_url), with only "
            "the recipient, subject and message the user gave."
        )},
        {"role": "user", "content": json.dumps(
            {"text": text, "foreground_title": context.get("foreground_title", ""),
             "foreground_app": context.get("foreground_app", ""),
             "previous_command": context.get("previous_command", ""), "default_browser": context.get("default_browser"),
             "recent": context.get("recent", []), "tools": TOOL_SPECS},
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
    named = _names_a_target(text)
    if intent in ("chat", "question") and ACTION.search(normalized) and named and not text.rstrip().endswith("?"):
        # "ChatGPT'ye merhaba, benim adım LocalDive mesajını gönder" was taken as a greeting.
        intent, value = "task", {**value, "tool_calls": [], "needs_vision": True}
    elif intent == "task" and value.get("creative") is True and not named:
        # "Bana kısa bir şiir yaz": nowhere to type it, so answer it on screen.
        return Route("question", None, [], False, text, True, confidence, lang)
    if intent in ("chat", "question") and len(normalized.split()) == 1:
        # One stray word ("though.") is usually misheard speech: ask instead of answering at length.
        prompt = "Anlayamadım, tekrar söyler misin?" if lang == "tr" else "Sorry, I didn't catch that. Say it again?"
        return Route("clarify", prompt, [], False, text, False, confidence, lang)
    calls = value.get("tool_calls")
    valid_calls = isinstance(calls, list) and all(
        isinstance(call, dict) and isinstance(call.get("name"), str) and call["name"].strip()
        and isinstance(call.get("args"), dict) for call in calls
    )
    task = value.get("task_text")
    creative = value.get("creative") is True
    needs_vision = value.get("needs_vision") is not False or not valid_calls
    if valid_calls and context.get("default_browser"):
        # The 8B model sometimes copies the field name instead of its value.
        calls = [{**c, "args": {k: context["default_browser"] if v == "default_browser" else v
                                for k, v in c["args"].items()}} for c in calls]
    if intent == "task" and valid_calls and not creative and any(c["name"] == "type_text" for c in calls):
        # Typing chosen blind put the command itself into Chrome ("Gizli sekme aç.") and mixed text
        # into ChatGPT; the vision agent types after it has seen where the field is.
        calls = [c for c in calls if c["name"] != "type_text"]
        needs_vision = True
    if intent == "task" and valid_calls and not re.search(r"\b(?:enter|tab|bosluk|space|esc)\b", normalized):
        # A bare Enter/Tab/Space chosen before seeing the screen activates whatever has the focus
        # (Gmail draft: the router pressed Enter twice right after opening the page).
        seen_only = [c for c in calls if c["name"] == "press" and _plain_key(c["args"])]
        if seen_only:
            calls = [c for c in calls if c not in seen_only]
            needs_vision = True
    if intent == "task" and valid_calls and any(c["name"] == "compose_email" for c in calls):
        calls = [c for c in calls if c["name"] not in ("open_app", "open_url")]  # the draft opens Gmail itself
    if intent == "task" and valid_calls and any(c["name"] == "media" for c in calls) and len(calls) > 1:
        calls = [c for c in calls if c["name"] != "media"]
        needs_vision = True
    if intent == "task" and valid_calls:
        calls, needs_vision = _spotify_search(text, calls, needs_vision)
        calls = _private_window(text, calls)
    return Route(intent, reply, calls if intent == "task" and valid_calls else [],
                 needs_vision,
                 task.strip() if isinstance(task, str) and task.strip() else text,
                 creative, confidence, lang)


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
