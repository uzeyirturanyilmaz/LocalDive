"""Splits a spoken command into short ordered sub-goals."""
from __future__ import annotations

import json
import re

_QUOTED = re.compile(r'''"[^"]*"|“[^”]*”|(?<!\w)'[^']*'(?!\w)|‘[^’]*’''')
_CONNECTOR = re.compile(r"\b(?:ve|and|sonra|then)\b|,")
_VERB = re.compile(
    r"\b(?:open|launch|start|focus|switch|find|search|play|pause|type|write|press|click|close|"
    r"save|send|delete|show|read|copy|paste|select|wait|scroll|move|minimize|maximize|"
    r"create|rename|download|upload|enter|visit|go|check|tell|put|choose|"
    r"aç(?:ıp|ın|ar|sana|abilir misin)?|ara(?:yıp|t|yın)?|bul(?:up|un)?|"
    r"yaz(?:ıp|ın)?|tıkla(?:yıp|yın)?|bas(?:ıp|ın)?|kapat(?:ıp|ın)?|"
    r"oynat|çal|duraklat|durdur|kaydet|gönder|sil|paylaş|onayla|"
    r"seç|bekle|kaydır|kopyala|yapıştır|göster|oku|indir|yükle|"
    r"git|geç|getir|gir|ekle|oluştur|taşı|değiştir|küçült|büyüt|yap)\b"
)


def needs_plan(command: str) -> bool:
    """Identify connected clauses with separate action verbs."""
    clauses = _CONNECTOR.split(_QUOTED.sub(" ", command.lower().replace("i\u0307", "i")))
    return sum(bool(_VERB.search(clause)) for clause in clauses) >= 2

PLAN_SCHEMA = {"type": "object", "properties": {
    "subgoals": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 8}},
    "required": ["subgoals"]}

PROMPT = (
    "Create sub-goals only for actions the user explicitly asked, in order. Never add unasked steps such as check, pause, play, open page, verify, or follow the state. Do not repeat actions listed as done. If one action remains, return one sub-goal. "
    "Use the apps the user names and omit verification-only steps. Write each sub-goal in Turkish, at most "
    "10 words, no repetition. Anything the user wants typed, searched or sent must stay in the user's original "
    "words and language, in single quotes (e.g. search 'the last of us gameplay', type 'merhaba'). "
    "Reply as JSON {\"subgoals\":[...]}.\nCommand: ")


def plan(llm, command: str, done: str = "") -> list[str]:
    try:
        content, _ = llm.chat([{"role": "user", "content": PROMPT + command + "\nDone: " + done}], schema=PLAN_SCHEMA,
                              max_tokens=500, timeout=60)
        goals = json.loads(content)["subgoals"]
        return [str(g).strip() for g in goals if str(g).strip()][:8]
    except Exception:
        return []
