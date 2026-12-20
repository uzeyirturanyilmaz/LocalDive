import json

import pytest

from localdive.agent.actions import SCHEMA, map_point, parse_action, parse_step


def response(kind, **fields):
    return json.dumps({"action": kind, "observation": "Menü kapalı", "expectation": "Menü açılır", **fields})


def test_parse_json_basic():
    a, observation, expectation, met = parse_step(response("wait", thought="Bekle", previous_expectation_met=False),
                                                  "qwen3_rel1000")
    assert a.kind == "wait"
    assert a.thought == "Bekle"
    assert (observation, expectation, met) == ("Menü kapalı", "Menü açılır", False)


@pytest.mark.parametrize("field", ["observation", "expectation"])
def test_observe_and_expect_are_required_strings(field):
    prop = SCHEMA["properties"][field]
    assert field in SCHEMA["required"] and prop["type"] == "string"
    assert 0 < prop["maxLength"] <= 200  # keeps each step short: unbounded fields cost ~2.5 s per step
    assert parse_action(response("wait", **{field: 1}), "qwen3_rel1000") is None
    step = json.loads(response("wait"))
    del step[field]
    assert parse_action(json.dumps(step), "qwen3_rel1000") is None


def test_schema_and_parse_replan():
    assert "replan" in SCHEMA["properties"]["action"]["enum"]
    assert SCHEMA["properties"]["plan"]["items"] == {"type": "string"}
    plan = ["Başlat'ı aç", "Not Defteri'ni bul"]
    a = parse_action(response("replan", plan=plan), "qwen3_rel1000")
    assert a.kind == "replan" and json.loads(a.text) == plan
    for invalid in (None, [], "open Start", [1], [" "]):
        assert parse_action(response("replan", plan=invalid), "qwen3_rel1000") is None


def test_parse_json_click_needs_coords_or_element():
    assert parse_action(response("click"), "qwen3_rel1000") is None
    a = parse_action(response("click", x=10, y=20, target="Ara"), "qwen3_rel1000")
    assert (a.x, a.y, a.target) == (10, 20, "Ara")
    b = parse_action(response("click", x=0, y=0, element=7), "qwen3_rel1000")
    assert b.element == 7
    assert parse_action(response("click", x=5, y=5, element=0), "qwen3_rel1000").element is None


def test_parse_keys_string_and_garbage():
    a = parse_action(f'noise {response("hotkey", keys="Ctrl+L")} tail', "qwen3_rel1000")
    assert a.keys == ["ctrl", "l"]
    assert parse_action("nonsense", "qwen3_rel1000") is None
    assert parse_action(response("explode"), "qwen3_rel1000") is None


def test_parse_uitars():
    assert parse_action("Action: click(start_box='(640,360)')", "uitars15").x == 640
    assert parse_action("(640,360)", "uitars15").y == 360
    assert parse_action("Thought: x\nAction: finished()", "uitars15").kind == "done"
    assert parse_action("Action: type(content='hi')", "uitars15").text == "hi"


def test_map_point_uitars_and_rel1000():
    assert map_point(640, 360, "uitars15") == (960, 540)
    assert map_point(500, 500, "qwen3_rel1000", screen=(1920, 1080)) == (960, 540)


def test_map_point_dpi():
    assert map_point(500, 500, "qwen3_rel1000", screen=(2560, 1440)) == (1280, 720)
    assert map_point(500, 500, "qwen3_rel1000", screen=(1920, 1080)) == (960, 540)


def test_schema_has_element():
    assert "element" in SCHEMA["properties"]
