from bench.arena.models import MODELS, MaiModel, ToolCallModel, VenusModel


def test_tool_call_json_and_xml():
    m = MODELS["mage-4b"][2]()
    acts, summary = m.parse('<think>x</think>\n\nAction: Click save.\n\n<tool_call>\n{"name": "computer_use", "arguments": '
                            '{"action": "click", "coordinate": [999, 0]}}\n</tool_call>\n<tool_call>{"name":"computer_use",'
                            '"arguments":{"action":"keypress","keys":["ctrl","s"]}}</tool_call>')
    assert summary == "Click save." and acts == [{"kind": "click", "x": 1.0, "y": 0.0}, {"kind": "keys", "keys": ["ctrl", "s"]}]
    xml = "<tool_call><function=computer_use><parameter=action>click</parameter><parameter=coordinate>[500, 250]</parameter></function></tool_call>"
    assert MaiModel().parse(xml)[0][0]["kind"] == "click"


def test_venus_actions():
    acts, _ = VenusModel().parse("<think>a</think><action>Sequence(actions=[TripleClick(box=(100, 200)), Type(content='ğüş\\n')])</action>")
    assert [a["kind"] for a in acts] == ["triple_click", "type"] and acts[1]["text"] == "ğüş\n"
    assert VenusModel().parse("<action>__import__('os')</action>")[0] == []
    assert VenusModel().parse("<action>Finished(content='ok')</action>")[0][0]["kind"] == "done"


def test_history_windows_keep_images_bounded_and_end_with_the_new_screenshot():
    for model, limit in ((MODELS["simdiki"][2](), 3), (MaiModel(), 10), (VenusModel(), 3)):
        history = [{"shot": f"s{i}", "raw": f"r{i}", "summary": "a"} for i in range(25)]
        messages = model.messages("görev", history, "NOW")
        images = [p["image_url"]["url"] for m in messages if isinstance(m["content"], list) for p in m["content"]
                  if p["type"] == "image_url"]
        assert images[-1] == "NOW" and len(images) <= limit
        assert messages[0]["role"] == "system" and messages[-1]["role"] == "user"
        assert "görev" in str(messages)
