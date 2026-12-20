import json
from types import SimpleNamespace

from localdive.agent import planner


def test_plan_sends_done_and_returns_empty_on_bad_json():
    seen = []

    def chat(messages, **kwargs):
        seen.append(messages[0]["content"])
        return "bad", {}

    assert planner.plan(SimpleNamespace(chat=chat), "Spotify aç, Billie Eilish ara ve çal",
                        "Ara: Spotify — Billie Eilish") == []
    assert "Ara: Spotify — Billie Eilish" in seen[0]
    assert "Never add unasked steps" in seen[0]


def test_plan_returns_subgoals():
    llm = SimpleNamespace(chat=lambda *a, **k: (json.dumps({"subgoals": ["En üstteki şarkıyı çal"]}), {}))
    assert planner.plan(llm, "En üstteki şarkıyı çal") == ["En üstteki şarkıyı çal"]
