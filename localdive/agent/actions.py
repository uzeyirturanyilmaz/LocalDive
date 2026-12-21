"""Action parsing, coordinate mapping and the JSON schema the model answers with."""
from __future__ import annotations

import json
import re

from .types import Action

KINDS = ["click", "double_click", "right_click", "type", "hotkey", "scroll", "wait", "replan", "done", "fail"]
POINTER = ("click", "double_click", "right_click")

SCHEMA = {
    "type": "object",
    "properties": {
        # Length caps keep each step to roughly 100 generated tokens: unbounded fields made the 8B model
        # write ~230 tokens (2.5 s) per step.
        "thought": {"type": "string", "maxLength": 120},
        "observation": {"type": "string", "maxLength": 90},
        "expectation": {"type": "string", "maxLength": 60},
        "previous_expectation_met": {"type": "boolean"},
        "action": {"type": "string", "enum": KINDS},
        "plan": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "x": {"type": "integer"}, "y": {"type": "integer"},
        "element": {"type": "integer"},
        "text": {"type": "string"},
        "keys": {"type": "array", "items": {"type": "string"}},
        "direction": {"type": "string", "enum": ["up", "down"]},
        "target": {"type": "string", "maxLength": 60},
    },
    "required": ["thought", "observation", "expectation", "action", "x", "y", "element", "text", "keys", "target"],
}


def _int(v) -> int | None:
    return int(round(v)) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _parse_uitars(raw: str) -> Action | None:
    t = re.search(r"Thought:\s*(.*?)(?=\nAction:|$)", raw, re.I | re.S)
    thought = t.group(1).strip() if t else ""
    m = re.search(r"Action:\s*(.*)", raw, re.I | re.S)
    line = m.group(1).strip() if m else raw.strip()
    if re.search(r"finished\s*\(\)", line, re.I):
        return Action("done", thought=thought)
    for pat in (r"click\s*\(\s*start_box\s*=\s*['\"]\((\d+)\s*,\s*(\d+)\)['\"]", r"^\s*\((\d+)\s*,\s*(\d+)\)"):
        q = re.search(pat, line, re.I)
        if q:
            return Action("click", x=int(q[1]), y=int(q[2]), thought=thought)
    for kind, pat in (("type", r"type\s*\(content=['\"](.*?)['\"]\)"),
                      ("hotkey", r"hotkey\s*\(key=['\"](.*?)['\"]\)"),
                      ("wait", r"wait\s*\(\)"),
                      ("scroll", r"scroll\s*\(.*?direction=['\"](up|down)['\"]")):
        q = re.search(pat, line, re.I | re.S)
        if q:
            return Action(kind, text=q[1] if kind == "type" else "",
                          keys=q[1].lower().split() if kind == "hotkey" else [],
                          direction=q[1] if kind == "scroll" else "", thought=thought)
    return None


def parse_action(raw: str, profile: str) -> Action | None:
    return parse_step(raw, profile)[0]


def parse_step(raw: str, profile: str) -> tuple[Action | None, str, str, bool | None]:
    if profile == "uitars15":
        return _parse_uitars(raw), "", "", None
    try:
        a = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
    except json.JSONDecodeError:
        return None, "", "", None
    if not isinstance(a, dict) or not all(isinstance(a.get(key), str) for key in ("observation", "expectation")):
        return None, "", "", None
    met = a.get("previous_expectation_met")
    feedback = (a["observation"], a["expectation"], met if isinstance(met, bool) else None)
    kind = a.get("action")
    if kind not in KINDS:
        return (None, *feedback)
    action = _json_action(a, kind)
    return (action, *feedback)


def _plan_in_text(text: str):
    """The model sometimes puts the plan into `text` as JSON instead of the plan field."""
    try:
        value = json.loads(text)
    except ValueError:
        return None
    if isinstance(value, dict):
        args = value.get("args")
        value = value.get("plan") or (args.get("plan") if isinstance(args, dict) else None)
    return value


def _json_action(a: dict, kind: str) -> Action | None:
    text = str(a.get("text") or "")
    if kind == "replan":
        plan = a.get("plan") or _plan_in_text(text)
        if not isinstance(plan, list) or not plan or not all(isinstance(g, str) and g.strip() for g in plan):
            return None
        return Action(kind, text=json.dumps([g.strip() for g in plan], ensure_ascii=False),
                      thought=str(a.get("thought") or ""))
    keys = a.get("keys") or []
    if isinstance(keys, str):
        keys = re.split(r"[+\s]+", keys)
    if not isinstance(keys, list):
        return None
    keys = [str(k).strip().lower() for k in keys if str(k).strip()]
    x, y, el = _int(a.get("x")), _int(a.get("y")), _int(a.get("element"))
    if el is not None and el <= 0:
        el = None
    if kind in POINTER and el is None and (x is None or y is None):
        return None
    return Action(kind=kind, x=x, y=y, text=text, keys=keys,
                  direction=str(a.get("direction") or ""), target=str(a.get("target") or ""),
                  thought=str(a.get("thought") or ""), element=el)


def map_point(x: int, y: int, profile: str, sent: tuple[int, int] = (1280, 720),
              screen: tuple[int, int] = (1920, 1080)) -> tuple[int, int]:
    """Model coordinates -> screen pixels. qwen3_rel1000 answers 0-1000, others in `sent` pixels."""
    if profile == "qwen3_rel1000":
        return round(x * screen[0] / 1000), round(y * screen[1] / 1000)
    return round(x * screen[0] / sent[0]), round(y * screen[1] / sent[1])
