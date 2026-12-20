from localdive.agent.actions import SCHEMA, map_point, parse_action


def test_parse_json_basic():
    a = parse_action('{"action":"wait"}', "qwen3_rel1000")
    assert a.kind == "wait"


def test_parse_json_click_needs_coords_or_element():
    assert parse_action('{"action":"click"}', "qwen3_rel1000") is None
    a = parse_action('{"action":"click","x":10,"y":20,"target":"Ara"}', "qwen3_rel1000")
    assert (a.x, a.y, a.target) == (10, 20, "Ara")
    b = parse_action('{"action":"click","x":0,"y":0,"element":7}', "qwen3_rel1000")
    assert b.element == 7
    assert parse_action('{"action":"click","x":5,"y":5,"element":0}', "qwen3_rel1000").element is None


def test_parse_keys_string_and_garbage():
    a = parse_action('noise {"action":"hotkey","keys":"Ctrl+L"} tail', "qwen3_rel1000")
    assert a.keys == ["ctrl", "l"]
    assert parse_action("nonsense", "qwen3_rel1000") is None
    assert parse_action('{"action":"explode"}', "qwen3_rel1000") is None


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
