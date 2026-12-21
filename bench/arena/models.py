"""One adapter per model: its own published prompt format in, a common list of actions out.

An action is a dict: kind (click, double_click, triple_click, right_click, move, drag, type, keys, scroll, wait,
done, fail), x/y (and x2/y2) as fractions of the screen, text, keys, amount (wheel notches, positive = up).
"""
from __future__ import annotations

import ast
import base64
import io
import json
import re
import urllib.request

from .mage_prompt import MAGE_GUI_SYSTEM_PROMPT
from .venus_prompt import SYSTEM_PROMPT as VENUS_PROMPT

WINDOWS = "The computer runs Windows 11 with a Turkish interface."
MAI_PROMPT = """You are a GUI agent. You are given a task and your action history, with screenshots. You need to perform the next action to complete the task. """ + WINDOWS + """

## Output Format
For each function call, return the thinking process in <thinking> </thinking> tags, and a json object with function name and arguments within <tool_call></tool_call> XML tags. You may output several <tool_call> blocks when the actions can run in order without a new screenshot:
```
<thinking>
...
</thinking>
<tool_call>
{"name": "computer_use", "arguments": <args-json-object>}
</tool_call>
```

## Action Space (coordinates are in [0, 999])
{"action": "click", "coordinate": [x, y]}
{"action": "double_click", "coordinate": [x, y]}
{"action": "right_click", "coordinate": [x, y]}
{"action": "type", "text": ""}
{"action": "hotkey", "keys": ["ctrl", "c"]}
{"action": "scroll", "coordinate": [x, y], "direction": "up or down"}
{"action": "drag", "start_coordinate": [x1, y1], "end_coordinate": [x2, y2]}
{"action": "wait", "time": 1}
{"action": "terminate", "status": "success or failed", "text": "final answer"}

## Note
- Write a small plan and finally summarize your next action (with its target element) in one sentence in <thinking></thinking> part.
- You must follow the Action Space strictly."""


def jpeg(img) -> str:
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
    """MAI-Gym-9B. Its exact prompt is unpublished: format from the same team's MAI-UI repo, action names from the
    paper's Table 9 (GUI part only). History: the paper's windows of 10 steps with an overlap of 2."""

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


def ask(port, adapter, messages, max_tokens=1200, timeout=90):
    body = {"messages": messages, "max_tokens": max_tokens, "cache_prompt": True, "seed": 7,
            "reasoning_format": "none", **adapter.sampling}
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read())
    return data["choices"][0]["message"]["content"] or "", data.get("timings") or {}
