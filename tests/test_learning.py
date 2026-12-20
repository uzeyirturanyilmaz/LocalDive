import json
import random
from dataclasses import replace
from pathlib import Path

import pytest

from localdive.agent.types import Action, RunResult, StepRecord
from localdive.learning import Store
from localdive.learning.reflect import find_mistakes, write_lesson
from localdive.learning.select import choose

FIXTURES = Path(__file__).parent / "fixtures"
SCOPE = {"app": "Chrome", "site": "youtube.com"}


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "data" / "learning.db")
    yield store
    store.close()


def _steps(name):
    steps = []
    for line in (FIXTURES / name).read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        action = row["action"]
        if action is not None:
            action["kind"] = action.pop("action")
            action = Action(**action)
        steps.append(StepRecord(row["step"], row["raw"], action, row["status"].lower(),
                                row["reason"] or "", row["latency_ms"],
                                row.get("screen_changed"), row.get("subgoal", 0)))
    return steps


def _step(index, kind, *, status="executed", reason="", changed=None, **action):
    return StepRecord(index, "", Action(kind, **action), status, reason, 0, changed, 0)


def _run(store, ok=True, count=10, assignment=None, command="YouTube'u aç"):
    if assignment is not None:
        store.record_selection(assignment)
    return store.record_run(command, RunResult(ok, "", command, [_step(1, "wait")] * count, [], 0))


def _lesson(store, id):
    return next(lesson for lesson in store.list_lessons() if lesson.id == id)


def test_find_mistakes_signals():
    repeated = _steps("repeated_steps.jsonl")
    signals = find_mistakes(repeated)
    assert sum(item.kind == "repeated_action" and "same action repeated" in item.steps[-1].reason
               for item in signals) >= 2
    assert "blocked" in {item.kind for item in signals}
    assert not find_mistakes(_steps("success_steps.jsonl"))

    click = _step(1, "click", changed=False, element=1)
    back = _step(2, "hotkey", keys=["Alt", "Left"])
    stop = replace(_step(3, "wait"), status="stopped", reason="Kullanıcı durdurdu")
    signals = {item.kind: item.steps for item in find_mistakes([click, back, stop])}
    assert signals == {"no_change": [click], "undo_after_click": [click, back], "user_stop": [stop]}
    assert not find_mistakes([_step(1, "hotkey", keys=["ctrl", "l"]), back])
    assert not find_mistakes([_step(1, "click", element=2), _step(2, "click", element=3)])


def test_lesson_promotion(store):
    id = store.add_lesson("Adres çubuğunu kullan.", SCOPE, _run(store))
    for _ in range(5):
        _run(store, assignment={id: True}, count=11)
    for _ in range(3):
        _run(store, assignment={id: False})
    assert _lesson(store, id).status == "deneme"
    _run(store, assignment={id: False})
    promoted = _lesson(store, id)
    assert (promoted.status, promoted.wins, promoted.losses, promoted.mean_steps) == ("aktif", 5, 0, 11)

    slower = store.add_lesson("Sayfanın açılmasını bekle.", SCOPE, _run(store))
    for _ in range(4):
        _run(store, assignment={slower: False})
    for _ in range(3):
        _run(store, assignment={slower: True}, count=11)
    assert _lesson(store, slower).status == "deneme"
    _run(store, assignment={slower: True}, count=12)
    assert _lesson(store, slower).status == "deneme"


@pytest.mark.parametrize("wins,steps,expected", [
    (17, 10, "deneme"),  # Exactly 0.15 less successful
    (16, 10, "emekli"),
    (20, 13, "deneme"),  # Exactly 1.3 times as many steps
    (20, 14, "emekli"),
])
def test_lesson_retirement_and_version(store, wins, steps, expected):
    id = store.add_lesson("Eski ders.", SCOPE, _run(store))
    for n in range(20):
        source = _run(store, ok=n < wins, count=steps, assignment={id: True})
    assert _lesson(store, id).status == "deneme"
    for _ in range(20):
        _run(store, assignment={id: False})
    assert _lesson(store, id).status == expected
    if expected == "emekli":
        class FakeLLM:
            def chat(self, messages, schema=None, max_tokens=256, timeout=120):
                assert "Chrome / youtube.com" in messages[0]["content"]
                return " ".join(["Bekle"] * 30), {}

        mistake = replace(find_mistakes(_steps("repeated_steps.jsonl"))[0], **SCOPE)
        text = write_lesson(FakeLLM(), mistake, "Sayfanın yüklenmesini bekle.")
        assert len(text.split()) == 25
        assert all(value in text for value in SCOPE.values())
        revised = store.revise_lesson(id, text, source)
        lesson = _lesson(store, revised)
        assert (lesson.version, lesson.status, lesson.wins, lesson.losses) == (2, "deneme", 0, 0)
        assert store.revise_lesson(id, text, source) is None
        assert _lesson(store, id).status == "emekli"
        assert [item.id for item in store.lessons_for(**SCOPE)] == [revised]


def test_choose_ab_includes_probation_half(store):
    source = _run(store)
    active = store.add_lesson("Etkin ders.", SCOPE, source)
    trial = store.add_lesson("Deneme dersi.", SCOPE, source)
    disabled = store.add_lesson("Kapalı ders.", SCOPE, source)
    store.set_enabled(disabled, False)
    for _ in range(4):
        _run(store, assignment={active: False})
        _run(store, assignment={active: True})
    state = random.getstate()
    assignments = []
    try:
        random.seed(42)
        for _ in range(8):
            chosen = {lesson.id for lesson in choose(store, **SCOPE)}
            assert active in chosen and disabled not in chosen
            run = _run(store)
            assignments.append(trial in chosen)
            row = store.db.execute("SELECT included FROM outcomes WHERE lesson=? AND run=?",
                                   (trial, run)).fetchone()
            assert bool(row["included"]) == assignments[-1]
    finally:
        random.setstate(state)
    assert assignments == [False, True, True, True, False, False, False, True]


def test_recipe_creation_and_disable(store):
    subgoal = "YouTube videosunu aç"
    actions = _steps("success_steps.jsonl")

    def record(steps=actions, goal=subgoal, ok=True):
        return store.record_run("YouTube", RunResult(ok, "", "YouTube", steps, [goal], 0))

    for _ in range(3):
        record(actions[:1])
    assert not store.recipes_for(subgoal)
    record()
    record(goal="YouTube ana sayfasını aç")
    record(actions[:-1])
    record(ok=False)
    record()
    assert not store.recipes_for(subgoal)

    next_goal = "Sekmeyi kapat"
    for _ in range(3):
        boundary = replace(_step(5, "done"), subgoal=1)
        failure = replace(_step(6, "fail"), subgoal=1)
        store.record_run("YouTube", RunResult(False, "", "YouTube", actions + [boundary, failure],
                                              ["Videoyu başlat", next_goal], 0))
    assert len(store.recipes_for("Videoyu başlat")) == 1
    assert not store.recipes_for(next_goal)

    record([replace(step, action=replace(step.action, thought="Başka açıklama")) for step in actions])
    recipe, = store.recipes_for(subgoal)
    assert recipe.wins == 3
    assert [action.kind for action in recipe.actions] == [step.action.kind for step in actions]
    record(ok=False)
    assert store.recipes_for(subgoal)[0].failures == 1
    store.record_recipe_outcome(recipe.id, True)
    assert store.recipes_for(subgoal)[0].failures == 0
    store.record_recipe_outcome(recipe.id, False)
    assert store.recipes_for(subgoal)
    record(ok=False)
    assert not store.recipes_for(subgoal)
    record()
    assert not store.recipes_for(subgoal)

