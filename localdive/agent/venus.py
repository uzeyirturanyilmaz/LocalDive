"""Computer system prompt of inclusionAI/UI-Venus (branch UI-Venus-2, models/computer/computer_example.py)."""
from __future__ import annotations

import ast
import re

from .hands import key_code, key_name
from .types import Action

SYSTEM_PROMPT = r"""**You are a GUI Agent.**
Your role is to analyze the user's task, provide clear and accurate answers to their questions, and execute the task with precise actions on a desktop operating system. The computer runs Windows 11 with a Turkish interface.

### Available Actions
You may execute one of the following functions. Coordinates range from the top-left corner (0, 0) to the bottom-right corner (999, 999).
- Click(box=(x1, y1)), or Click()
> Perform a left-click at `box`, or at the current cursor position when `box` is omitted.
- DoubleClick(box=(x1, y1)), or DoubleClick()
> Perform a double-click (selects a word in text). Use `box` to move first, or omit it to act at the current cursor position.
- TripleClick(box=(x1, y1)), or TripleClick()
> Perform a triple-click (selects a line or the content of a single-line input). Use `box` to move first, or omit it to act at the current cursor position.
- RightClick(box=(x1, y1)), or RightClick()
> Perform a right-click to open a context menu. Use `box` to move first, or omit it to act at the current cursor position.
- MiddleClick(box=(x1, y1)), or MiddleClick()
> Perform a middle-click (for example, open a link in a new tab). Use `box` to move first, or omit it to act at the current cursor position.
- Hover(box=(x1, y1))
> Move the cursor immediately to the coordinate WITHOUT clicking.
- Drag(end=(x2, y2), start=(x1, y1))
> Drag to `end` using a fixed 0.5-second drag. `start` is optional; omit it to begin from the current cursor position.
- Swipe(amount=-5, axis='vertical')
> Scroll at the current cursor position. `amount` is an integer from -4096 to 4096 and controls magnitude and direction: vertical positive scrolls up and negative scrolls down; horizontal positive scrolls right and negative scrolls left.
- Type(content='')
> Type the provided text into the focused field. Each `\n` presses Enter.
- Hotkey(keys=['ctrl', 'c'], repeat=1)
> Press 1 to 128 listed keys as a keyboard shortcut. Use `repeat=N` from 1 to 128 to press the shortcut N times.
- KeyDown(keys=['shift'])
> Press 1 to 128 listed keys in order and keep them held across later actions and model turns until a matching `KeyUp`.
- KeyUp(keys=['shift'])
> Release 1 to 128 listed keys in order.
- MouseDown(box=(x1, y1)), or MouseDown()
> Optionally move to `box`, then press and hold the left mouse button across later actions and model turns.
- MouseUp(box=(x1, y1)), or MouseUp()
> Optionally move to `box`, then release the left mouse button.
- Sequence(actions=[Click(box=(x1, y1)), Hotkey(keys=['ctrl', 's'])])
> Execute 2 to 32 actions in order as one open-loop model turn. Nested `Sequence` is not allowed, and `CallUser` or `Finished` may appear only as the final action.
- Note(content='')
> Write down a fact, plan item or progress you will need later; it stays visible to you.
- Wait()
> Wait for the current page, animation, or content to finish loading.
- CallUser(content='')
> Request user takeover or report failure when the task cannot be completed or additional information is required.
- Finished(content='')
> Mark the task as completed successfully and optionally report details in `content`.

### Instructions
- Make sure you understand the task goal to avoid wrong actions.
- When the next few targets are already visible and will not move (the buttons of a keypad, several fields of one form, a field and then its text), do them together in one `Sequence`; its children execute open-loop. When an action opens, closes or changes the view (an app, a menu, a dialog, a page), end the turn with it and look at the new screenshot.
- `KeyDown`, `KeyUp`, `MouseDown`, and `MouseUp` preserve input state across turns. Release held input explicitly when it is no longer needed.
- Any `keys` list may contain at most 128 non-empty key names; each key name is limited to 1,024 characters.
- `Swipe` is the only scrolling action and always scrolls at the current cursor position.
- Make sure you carefully examine the current screenshot. Sometimes the summarized history might not be reliable, over-claiming some effects.
- To submit/search after typing into a field, end the text with a newline — `Type(content='query\n')` — which types the text and presses Enter in one action.
- To replace the existing content of an input field, use `TripleClick` to select it, then `Type` the new content.
- To open a submenu/dropdown, use `Hover` over the parent item to reveal it, then `Click` the desired entry.
- To use a context menu, `RightClick` the target to open it, then `Click` the desired entry.
- To hold a modifier during another action, use `KeyDown`, the target action, and `KeyUp`. Put them in one `Sequence` only when no intermediate screenshot is needed.
- After launching an app, running a command, downloading, or any slow operation, use `Wait()` to let it finish before continuing.
- To press a key or shortcut several times, use `repeat`, e.g. `Hotkey(keys=['down'], repeat=5)` or `Hotkey(keys=['ctrl', 'z'], repeat=3)`, instead of repeating the action.
- Consider exploring the screen by using the `Swipe` action to scroll and reveal additional content.
- Use `Hotkey` for keyboard shortcuts: copy (`ctrl+c`), paste (`ctrl+v`), save (`ctrl+s`), undo (`ctrl+z`), find (`ctrl+f`), etc.
- If the task cannot be completed or additional information is needed, use `CallUser`. Use `Finished` only after successful completion.

### Output Format
<think> your thinking process </think>
<action> the next action </action>

### User Task
{user_task}"""


POINTER = {
    "Click": "click", "DoubleClick": "double_click", "TripleClick": "triple_click",
    "RightClick": "right_click", "MiddleClick": "middle_click", "Hover": "hover",
    "MouseDown": "mouse_down", "MouseUp": "mouse_up",
}
TEXT = {"Type": "type", "Note": "note", "Finished": "done", "CallUser": "fail"}
KEYS = {"Hotkey": "hotkey", "KeyDown": "key_down", "KeyUp": "key_up"}


def _call(node):
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.args:
        raise ValueError("Expected an action call")
    values = {kw.arg: kw.value for kw in node.keywords}
    if None in values or len(values) != len(node.keywords):
        raise ValueError("Invalid keywords")
    return node.func.id, values


def _point(value):
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or any(type(n) is not int or not 0 <= n <= 999 for n in value)):
        raise ValueError("Invalid point")
    return tuple(value)


def _one(node):
    name, fields = _call(node)
    kw = {key: ast.literal_eval(value) for key, value in fields.items()}
    if name in POINTER and kw.keys() <= {"box"} and (name != "Hover" or "box" in kw):
        x, y = _point(kw["box"]) if "box" in kw else (None, None)
        return Action(POINTER[name], x=x, y=y)
    if name == "Drag" and kw.keys() <= {"start", "end"} and "end" in kw:
        x, y = _point(kw["start"]) if "start" in kw else (None, None)
        return Action("drag", x=x, y=y, end=_point(kw["end"]))
    if name in TEXT and kw.keys() <= {"content"} and isinstance(kw.get("content", ""), str):
        return Action(TEXT[name], text=kw.get("content", ""))
    if name == "Swipe" and kw.keys() <= {"amount", "axis"}:
        amount, axis = kw.get("amount", -5), kw.get("axis", "vertical")
        if type(amount) is int and -4096 <= amount <= 4096 and axis in ("horizontal", "vertical"):
            return Action("scroll", direction=axis, amount=amount)
    if name in KEYS and kw.keys() <= ({"keys", "repeat"} if name == "Hotkey" else {"keys"}):
        keys, repeat = kw.get("keys"), kw.get("repeat", 1)
        if (isinstance(keys, (list, tuple)) and 1 <= len(keys) <= 128
                and all(isinstance(k, str) and 0 < len(k) <= 1024 for k in keys)
                and type(repeat) is int and 1 <= repeat <= 128):
            names = [key_name(k) for k in keys]
            for key in names:
                key_code(key)
            return Action(KEYS[name], keys=names, repeat=repeat)
    if name == "Wait" and not kw:
        return Action("wait")
    raise ValueError("Unknown action or invalid arguments")


def complete_thought(raw: str) -> str:
    # The chat template can prefill <think> without returning the opening tag.
    if re.match(r"^(?!\s*(?:<think|<action)).*?</think>\s*<action>", raw, re.S):
        return "<think>\n" + raw
    return raw


def parse(raw: str) -> list[Action]:
    """Parse one complete action expression and validate every child before executing any."""
    try:
        code = re.sub(r"^\s*<think(?:ing)?>.*?</think(?:ing)?>\s*", "", complete_thought(raw),
                      count=1, flags=re.S).strip()
        if code.startswith("<action>"):
            match = re.fullmatch(r"<action>\s*(.*?)\s*</action>", code, re.S)
            if not match:
                return []
            code = match[1]
        node = ast.parse(code, mode="eval").body
        name, fields = _call(node)
        if name != "Sequence":
            return [_one(node)]
        children = fields.get("actions")
        if len(fields) != 1 or not isinstance(children, (ast.List, ast.Tuple)) or not 2 <= len(children.elts) <= 32:
            return []
        actions = [_one(child) for child in children.elts]
        return [] if any(a.kind in {"done", "fail"} for a in actions[:-1]) else actions
    except (ValueError, TypeError, SyntaxError, RecursionError, OverflowError):
        return []
