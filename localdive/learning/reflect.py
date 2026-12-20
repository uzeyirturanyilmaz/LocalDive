"""Extract mistake signals and turn a correction into a short lesson."""
from dataclasses import dataclass, field

from localdive.agent.types import Action, StepRecord


@dataclass
class Mistake:
    kind: str
    app: str = ""
    site: str = ""
    steps: list[StepRecord] = field(default_factory=list)


def _signature(action: Action) -> tuple:
    return (action.kind, action.x, action.y, action.text, tuple(action.keys),
            action.direction, action.element)


def find_mistakes(steps: list[StepRecord]) -> list[Mistake]:
    mistakes = []
    previous = None
    for step in steps:
        action = step.action
        reason = step.reason.casefold()
        if step.status == "blocked":
            mistakes.append(Mistake("blocked", steps=[step]))
        if step.screen_changed is False:
            mistakes.append(Mistake("no_change", steps=[step]))
        if (step.status in {"stopped", "user_stop"} or "kullanıcı durdurdu" in reason
                or "user stopped" in reason):
            mistakes.append(Mistake("user_stop", steps=[step]))
        adjacent = previous is not None and previous.subgoal == step.subgoal and previous.action is not None
        if "same action repeated" in reason:
            mistakes.append(Mistake("repeated_action", steps=[step]))
        elif (adjacent and action and action.kind not in {"wait", "done", "fail"}
              and _signature(action) == _signature(previous.action)):
            mistakes.append(Mistake("repeated_action", steps=[previous, step]))
        if adjacent and action and action.kind == "hotkey":
            keys = {key.casefold() for key in action.keys}
            if (keys in ({"alt", "left"}, {"ctrl", "z"}, {"backspace"}, {"browserback"})
                    and previous.action.kind in {"click", "double_click", "right_click"}
                    and previous.status in {"executed", "confirmed"}):
                mistakes.append(Mistake("undo_after_click", steps=[previous, step]))
        previous = step
    return mistakes


def write_lesson(llm, mistake: Mistake, fix) -> str:
    scope = " / ".join(part for part in (mistake.app, mistake.site) if part)
    content, _ = llm.chat([{
        "role": "user",
        "content": (
            f"En fazla 25 kelimelik bir Türkçe ders yaz. Uygulama/site: {scope}. "
            f"Hata: {mistake.kind}. Adımlar: {mistake.steps}. Düzeltme: {fix}"
        ),
    }], max_tokens=96)
    words = content.split()
    missing = [part for part in (mistake.app, mistake.site) if part and part.casefold() not in
               " ".join(words[:25]).casefold()]
    return " ".join((" ".join(missing).split() + words)[:25])

