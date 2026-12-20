from localdive.agent.policy import PolicyContext, check
from localdive.agent.types import Action


def test_browser_new_tab_hotkey_allowed():
    assert check(Action("hotkey", keys=["ctrl", "t"]), PolicyContext()).kind == "allow"

CTX = PolicyContext(said_text="YouTube'da lofi aç ve merhaba yaz")


def test_policy_thought_not_checked():
    a = Action("click", x=500, y=500, target="Gizli sekme", thought="then I will send a hello")
    assert check(a, CTX).kind == "allow"


def test_policy_confirm_send():
    assert check(Action("click", x=1, y=1, target="Send button"), CTX).kind == "confirm"
    assert check(Action("click", x=1, y=1, target="Gönder"), CTX).kind == "confirm"


def test_policy_generated_text():
    ctx = PolicyContext(said_text="Ahmet Kaya hakkında yaz")
    assert check(Action("type", text="Ahmet Kaya 1957'de doğdu", target="editor"), ctx).kind == "confirm_text"
    assert check(Action("type", text="Ahmet Kaya", target="editor"), ctx).kind == "allow"


def test_policy_said_url_allowed():
    ctx = PolicyContext(said_text="youtube aç")
    assert check(Action("type", text="youtube.com\n", target="adres"), ctx).kind == "allow"


def test_policy_dialog_ok():
    a = Action("click", x=500, y=500, target="Tamam")
    assert check(a, PolicyContext(foreground_is_dialog=True)).kind == "confirm"
    assert check(a, PolicyContext(foreground_is_dialog=False)).kind == "allow"


def test_policy_out_of_range():
    assert check(Action("click", x=-1, y=-1), CTX).kind == "block"
    assert check(Action("click", x=1001, y=10), CTX).kind == "block"
    assert check(Action("click", x=0, y=1000), CTX).kind == "allow"


def test_policy_element_skips_range():
    assert check(Action("click", element=3, target="Ara"), CTX).kind == "allow"


def test_policy_hotkeys():
    assert check(Action("hotkey", keys=["ctrl", "enter"]), CTX).kind == "block"
    assert check(Action("hotkey", keys=["alt", "f4"]), CTX).kind == "block"
    assert check(Action("hotkey", keys=["win", "r"]), CTX).kind == "block"
    assert check(Action("hotkey", keys=["ctrl", "l"]), CTX).kind == "allow"
    assert check(Action("hotkey", keys=["win"]), CTX).kind == "allow"
