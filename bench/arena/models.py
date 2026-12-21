"""One adapter per model: its own published prompt format in, a common list of actions out.

An action is a dict: kind (click, double_click, triple_click, right_click, move, drag, type, keys, scroll, wait,
done, fail), x/y (and x2/y2) as fractions of the screen, text, keys, amount (wheel notches, positive = up).
"""
from __future__ import annotations

import ast
import base64
import io
import json
import os
import re
import urllib.request

from .mage_prompt import MAGE_GUI_SYSTEM_PROMPT
from .venus_prompt import SYSTEM_PROMPT as VENUS_PROMPT

WINDOWS = "The computer runs Windows 11 with a Turkish interface."
MAI_PROMPT = "You are a GUI agent. Complete the task on the computer, one step at a time, looking at each new screenshot. " + WINDOWS
_POINT = {"type": "array", "items": {"type": "number"}}
MAI_TOOLS = [{"type": "function", "function": {
    "name": "computer_use", "description": "Use a mouse and keyboard to interact with a computer. The screen's resolution is 1000x1000.",
    "parameters": {"type": "object", "required": ["action"], "properties": {
        "action": {"type": "string", "enum": ["click", "double_click", "right_click", "type", "hotkey", "drag", "scroll", "wait", "terminate"]},
        "coordinate": {**_POINT, "description": "[x, y] in [0, 999] for click, double_click, right_click and scroll."},
        "start_coordinate": {**_POINT, "description": "Drag start."}, "end_coordinate": {**_POINT, "description": "Drag end."},
        "text": {"type": "string", "description": "Text to type, or the final answer for terminate. A newline presses Enter."},
        "keys": {"type": "array", "items": {"type": "string"}, "description": "Keys for hotkey, for example [\"ctrl\", \"c\"]."},
        "direction": {"type": "string", "enum": ["up", "down"]},
        "status": {"type": "string", "enum": ["success", "failed"]}}}}}]


def jpeg(img) -> str:
    if width := int(os.environ.get("ARENA_WIDTH", 0)):
        img = img.resize((width, round(width * img.size[1] / img.size[0])), 1)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=92, subsampling=0)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def _image(url):
    return {"type": "image_url", "image_url": {"url": url}}


def _text(text):
    return {"type": "text", "text": text}


def _xy(value):
    try:
        x, y = float(value[0]), float(value[1])
    except (TypeError, ValueError, IndexError, KeyError):
        return None
    return min(max(x / 999, 0), 1), min(max(y / 999, 0), 1)


def _tool_calls(raw: str) -> list[dict]:
    out = []
    for block in re.findall(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|$)", raw, re.S):
        try:
            call = json.loads(block[block.index("{"):block.rindex("}") + 1])
            out.append(call.get("arguments") if isinstance(call.get("arguments"), dict) else call)
            continue
        except ValueError:
            pass
        # Qwen 3.5 XML form: <function=computer_use><parameter=action>click</parameter>...
        params = dict(re.findall(r"<parameter=(\w+)>\s*(.*?)\s*</parameter>", block, re.S))
        if params:
            for k, v in params.items():
                try:
                    params[k] = json.loads(v) if k not in ("text", "action") else v
                except ValueError:
                    pass
            out.append(params)
    return out


def _json_actions(raw: str) -> list[dict]:
    acts = []
    for a in _tool_calls(raw):
        kind = str(a.get("action") or "").lower()
        p = _xy(a.get("coordinate") or a.get("start") or a.get("start_coordinate"))
        base = {"x": p[0], "y": p[1]} if p else {}
        button = str(a.get("button") or "left").lower()
        if kind in ("click", "left_click", "double_click", "triple_click", "right_click", "move", "mouse_move"):
            if not p:
                continue
            kind = {"left_click": "click", "mouse_move": "move"}.get(kind, kind)
            acts.append({"kind": "right_click" if button == "right" and kind == "click" else kind, **base})
        elif kind in ("drag", "left_click_drag"):
            end = _xy(a.get("end") or a.get("end_coordinate") or a.get("coordinate2"))
            if p and end:
                acts.append({"kind": "drag", **base, "x2": end[0], "y2": end[1]})
        elif kind == "type":
            acts.append({"kind": "type", "text": str(a.get("text") or "")})
        elif kind in ("keypress", "hotkey", "key", "press"):
            keys = a.get("keys") or a.get("key") or a.get("text") or []
            keys = re.split(r"[+\s]+", keys) if isinstance(keys, str) else keys
            acts.append({"kind": "keys", "keys": [str(k).lower() for k in keys]})
        elif kind in ("scroll", "swipe"):
            amount = a.get("scroll_y")
            if amount is None and a.get("pixels") is not None:
                amount = a["pixels"]
            notches = round(float(amount) / 100) if isinstance(amount, (int, float)) and amount else (
                5 if str(a.get("direction")).lower() == "up" else -5)
            acts.append({"kind": "scroll", "amount": notches or (1 if (amount or 0) > 0 else -1), **base})
        elif kind == "wait":
            acts.append({"kind": "wait"})
        elif kind in ("terminate", "answer", "done"):
            acts.append({"kind": "fail" if "fail" in str(a.get("status")).lower() else "done",
                         "text": str(a.get("msg_to_user") or a.get("text") or "")})
    return acts


class ToolCallModel:
    """computer_use tool calls (Mage and Qwen3-VL). Layout and windowing follow Mage's own agent."""

    def __init__(self, system, sampling, window=3, images=3):
        self.system, self.sampling, self.window, self.images = system, sampling, window, images

    def messages(self, task, history, shot):
        step = len(history) + 1
        first = max(1, step - self.window)
        shots = [h["shot"] for h in history] + [shot]
        done = "\n".join(f"Step {i}: {history[i - 1]['summary']}" for i in range(1, first)) or "None"

        def user(i):
            head = (f"\nPlease generate the next move according to the UI screenshot, instruction and previous actions."
                    f"\n\nInstruction: {task}\n\nPrevious actions:\n{done}") if i == first else None
            keep = i > step - self.images
            if head is not None:
                return [_image(shots[i - 1]), _text(head)] if keep else "[This screenshot has been collapsed.]" + head
            return ([_text("<tool_response>\n"), _image(shots[i - 1]), _text("\n</tool_response>")] if keep
                    else "<tool_response>\n[This screenshot has been collapsed.]\n</tool_response>")

        out = [{"role": "system", "content": self.system}, {"role": "user", "content": user(first)}]
        for i in range(first, step):
            out += [{"role": "assistant", "content": history[i - 1]["raw"]}, {"role": "user", "content": user(i + 1)}]
        return out

    def parse(self, raw):
        m = re.search(r"^\s*Action:\s*(.+)$", raw, re.M)
        return _json_actions(raw), (m[1].strip() if m else "")


class MaiModel(ToolCallModel):
    """MAI-Gym-9B. Its exact prompt is unpublished. The model's own chat-template tool format, with the GUI actions of
    the paper's Table 9, hit 13 of 18 click samples; the MAI-UI text format hit 9. History: windows of 10 steps,
    overlap 2, as in the paper."""
    tools = MAI_TOOLS

    def __init__(self):
        super().__init__(MAI_PROMPT, {"temperature": 0.0})

    def messages(self, task, history, shot):
        step = len(history)
        start = 0 if step < 10 else 8 + ((step - 10) // 8) * 8
        out = [{"role": "system", "content": self.system}]
        for i in range(step + 1):
            url = shot if i == step else history[i]["shot"]
            content = [_image(url)] if i >= start else "[screenshot omitted]"
            if i == 0:
                content = ([*content, _text(f"Task: {task}")] if isinstance(content, list)
                           else f"{content}\nTask: {task}")
            out.append({"role": "user", "content": content})
            if i < step:
                out.append({"role": "assistant", "content": history[i]["raw"]})
        return out

    def parse(self, raw):
        m = re.search(r"([^.\n]+[.\n]?)\s*(?:</think(?:ing)?>|<tool_call>)", raw)
        return _json_actions(raw), (m[1].strip() if m else "")


class VenusModel:
    def __init__(self):
        self.sampling = {"temperature": 0.0, "top_p": 0.7}  # defaults of the published computer agent

    def messages(self, task, history, shot):
        system = VENUS_PROMPT.replace("The password of the computer is {sudo_password}.", WINDOWS)
        out = [{"role": "system", "content": system.replace("{user_task}", task)}]
        for i, h in enumerate(history):
            content = [_text("History Screenshot:\n"), _image(h["shot"])] if i >= len(history) - 2 else ""
            out += [{"role": "user", "content": content}, {"role": "assistant", "content": h["raw"]}]
        return out + [{"role": "user", "content": [_text("Current Screenshot:\n"), _image(shot)]}]

    def parse(self, raw):
        m = re.search(r"<action>\s*(.*?)\s*(?:</action>|$)", raw, re.S)
        code = m[1] if m else raw.split("</think>")[-1].strip()
        try:
            call = ast.parse(code, mode="eval").body
            calls = [call]
            if call.func.id == "Sequence":
                calls = next(k.value for k in call.keywords if k.arg == "actions").elts
            return [a for c in calls for a in self._one(c.func.id, {k.arg: ast.literal_eval(k.value) for k in c.keywords})], code[:120]
        except (SyntaxError, ValueError, AttributeError, StopIteration):
            return [], ""

    @staticmethod
    def _one(name, kw):
        p = _xy(kw["box"]) if kw.get("box") else None
        base = {"x": p[0], "y": p[1]} if p else {}
        clicks = {"Click": "click", "DoubleClick": "double_click", "TripleClick": "triple_click",
                  "RightClick": "right_click", "Hover": "move"}
        if name in clicks:
            return [{"kind": clicks[name], **base}]
        if name == "Drag":
            s, e = _xy(kw.get("start")), _xy(kw.get("end"))
            return [{"kind": "drag", "x": s[0], "y": s[1], "x2": e[0], "y2": e[1]}] if s and e else []
        if name == "Swipe":
            return [{"kind": "scroll", "amount": int(kw.get("amount", -5))}]
        if name == "Type":
            return [{"kind": "type", "text": kw.get("content", "")}]
        if name == "Hotkey":
            return [{"kind": "keys", "keys": [k.lower() for k in kw["keys"]]}] * min(int(kw.get("repeat", 1)), 20)
        return {"Wait": [{"kind": "wait"}], "Finished": [{"kind": "done", "text": kw.get("content", "")}],
                "CallUser": [{"kind": "fail", "text": kw.get("content", "")}]}.get(name, [])


MODELS = {
    "simdiki": ("qwen3-vl-8b/Qwen3VL-8B-Instruct-Q4_K_M.gguf", "qwen3-vl-8b/mmproj-Qwen3VL-8B-Instruct-F16.gguf",
                lambda: ToolCallModel(MAGE_GUI_SYSTEM_PROMPT, {"temperature": 0.0})),
    "mage-4b": ("mage-vl-cowork-4b/Mage-VL-Cowork-Q8_0.gguf", "mage-vl-cowork-4b/mmproj-Mage-VL-Cowork-BF16.gguf",
                lambda: ToolCallModel(MAGE_GUI_SYSTEM_PROMPT, {"temperature": 0.7, "top_p": 0.8})),
    "mai-gym-9b": ("mai-gym-9b/MAI-Gym-9B.Q4_K_M.gguf", "mai-gym-9b/MAI-Gym-9B.mmproj-f16.gguf", MaiModel),
    "ui-venus-9b": ("ui-venus-2-9b/UI-Venus-2-9B-Q4_K_M.gguf", "ui-venus-2-9b/mmproj-UI-Venus-2-9B-f16.gguf", VenusModel),
}


def ask(port, adapter, messages, max_tokens=2000, timeout=90):
    body = {"messages": messages, "max_tokens": max_tokens, "cache_prompt": True, "seed": 7,
            **adapter.sampling}
    if getattr(adapter, "tools", None):
        body["tools"], body["parallel_tool_calls"] = adapter.tools, True
    else:
        body["reasoning_format"] = "none"
    if os.environ.get("ARENA_THINK"):  # "0"/"1": the chat template's extra thinking mode
        body["chat_template_kwargs"] = {"enable_thinking": os.environ["ARENA_THINK"] == "1"}
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read())
    message = data["choices"][0]["message"]
    raw = message.get("content") or ""
    if message.get("reasoning_content"):
        raw = f"<think>\n{message['reasoning_content'].strip()}\n</think>\n\n{raw}"
    for call in message.get("tool_calls") or []:  # back to the text the model wrote, for the history
        args = json.loads(call["function"]["arguments"] or "{}")
        body = "".join(f"<parameter={k}>\n{v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}\n</parameter>\n"
                       for k, v in args.items())
        raw += f"<tool_call>\n<function={call['function']['name']}>\n{body}</function>\n</tool_call>"
    return raw, data.get("timings") or {}
