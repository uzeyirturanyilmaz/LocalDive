"""Splits a spoken command into short ordered sub-goals."""
from __future__ import annotations

import json

PLAN_SCHEMA = {"type": "object", "properties": {
    "subgoals": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 8}},
    "required": ["subgoals"]}

PROMPT = (
    "Split this computer command into short, ordered sub-goals a Windows desktop agent can do one at a time "
    "(use the apps the user names; do not add verification-only steps). Write each sub-goal in English, at most "
    "10 words, no repetition. Anything the user wants typed, searched or sent must stay in the user's original "
    "words and language, in single quotes (e.g. search 'the last of us gameplay', type 'merhaba'). "
    "Reply as JSON {\"subgoals\":[...]}.\nCommand: ")


def plan(llm, command: str) -> list[str]:
    try:
        content, _ = llm.chat([{"role": "user", "content": PROMPT + command}], schema=PLAN_SCHEMA,
                              max_tokens=500, timeout=60)
        goals = json.loads(content)["subgoals"]
        return [str(g).strip() for g in goals if str(g).strip()][:8]
    except Exception:
        return []
