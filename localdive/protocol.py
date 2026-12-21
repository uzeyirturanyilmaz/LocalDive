"""WebSocket message names and states (service <-> UI). JSON, one object per message."""
from __future__ import annotations

import json

# states
BOSTA, DINLIYOR, DUSUNUYOR, UYGULUYOR, ONAY, DURAKLATILDI, GIZLI = (
    "bosta", "dinliyor", "dusunuyor", "uyguluyor", "onay", "duraklatildi", "gizli")
STATES = (BOSTA, DINLIYOR, DUSUNUYOR, UYGULUYOR, ONAY, DURAKLATILDI, GIZLI)

# service -> UI
STATE, TRANSCRIPT, PLAN, STEP, CONFIRM, STATUS, ERROR, QUEUED, LESSONS = (
    "state", "transcript", "plan", "step", "confirm", "status", "error", "queued", "lessons")
INTENT, REPLY = "intent", "reply"
GAZE, RING = "gaze", "ring"
# UI -> service
COMMAND, CONFIRM_ANSWER, STOP, PAUSE, RESUME, SET_MODEL = (
    "command", "confirm_answer", "stop", "pause", "resume", "set_model")

STOP_PHRASES = ("dur", "localdive dur", "lokal dive dur", "hey localdive dur", "stop")


# joins the user's own words and what the router thinks they meant (service -> agent)
HINT = "\n(Possible meaning, in case speech recognition misheard a word: "


def dumps(msg: dict) -> str:
    return json.dumps(msg, ensure_ascii=False)


def loads(raw) -> dict | None:
    try:
        d = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return d if isinstance(d, dict) and isinstance(d.get("type"), str) else None
