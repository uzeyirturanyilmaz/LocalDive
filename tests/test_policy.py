import pytest

from localdive.agent.policy import PolicyContext, check
from localdive.agent.types import Action
from localdive.agent.uia import Element
from localdive.agent.world import WindowInfo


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


CHROME = WindowInfo(1, "Chrome", "chrome.exe", (0, 0, 1920, 1040), 0, False, True, True)


@pytest.mark.parametrize("name", [
    "Google AI Plus planına abone olun", "Üye olun", "Satın alın", "Ücretsiz deneyin",
    "Ödemeyi tamamla", "Yükseltin", "Sipariş verin", "Place order", "Purchase", "Free trial",
])
def test_actual_risky_buttons_include_turkish_suffixes(name):
    hit = Element(0, name, "SplitButton", (20, 100, 120, 130))
    verdict = check(Action("click", x=500, y=500, target="video"), PolicyContext(hit=hit))
    assert (verdict.kind, verdict.reason) == ("confirm", name)


@pytest.mark.parametrize("name", [
    "How to delete files", "Five tips you can use to delete files",
    "Newspaper", "Replay", "Sepete ekle", "Add to cart",
])
def test_informational_links_and_word_boundaries(name):
    hit = Element(0, name, "Hyperlink", (20, 100, 120, 130))
    assert check(Action("click", x=500, y=500, target=name), PolicyContext(hit=hit)).kind == "allow"


def test_accept_on_checkout_and_explicit_channel_subscription():
    click = Action("click", x=500, y=500, target="düğme")
    hit = Element(0, "Kabul et", "Button", (20, 100, 120, 130), parent_texts=("Ödeme bilgileri",))
    assert check(click, PolicyContext(hit=hit)).kind == "confirm"
    hit.parent_texts = ()
    assert check(click, PolicyContext(hit=hit)).kind == "allow"
    youtube = WindowInfo(2, "Kanal - YouTube", "chrome.exe", (0, 0, 800, 600), 0, False, False, True)
    hit.name = "Abone ol"
    assert check(click, PolicyContext(hit=hit, foreground=youtube)).kind == "confirm"
    assert check(click, PolicyContext(hit=hit, foreground=youtube, said_text="Kanala abone ol")).kind == "allow"


@pytest.mark.parametrize("name, automation_id", [("Close", ""), ('"Kapat"', ""), ("", "TitleBarCloseButton")])
def test_close_button_hit_needs_confirmation(name, automation_id):
    hit = Element(0, name, "Button", (100, 90, 110, 105), automation_id, CHROME)
    verdict = check(Action("click", x=500, y=500, target="Not Defteri"), PolicyContext(hit=hit))
    assert (verdict.kind, verdict.reason) == ("confirm", "Pencereyi kapat: Chrome")


def test_caption_fallback_and_client_area():
    action = Action("click", x=500, y=500)
    assert check(action, PolicyContext(point=(1897, 20), point_window=CHROME)).kind == "confirm"
    assert check(action, PolicyContext(point=(1897, 70), point_window=CHROME)).kind == "allow"
    hit = Element(0, "Simge Durumuna Küçült", "Button", (1770, 0, 1820, 45), window=CHROME)
    assert check(action, PolicyContext(hit=hit, point=(1800, 20))).kind == "allow"


@pytest.mark.parametrize("action", [
    Action("type", text="merhaba", target="Not Defteri"),
    Action("type", text="merhaba", thought="Not Defteri'ne yazıyorum"),
    Action("click", x=400, y=400, target="mesaj kutusu"),
])
def test_typing_requires_the_named_app(action):
    claude = WindowInfo(2, "Claude", "claude.exe", (0, 0, 1200, 900), 0, False, False, True)
    notepad = WindowInfo(3, "Not Defteri", "notepad.exe", (0, 0, 1200, 900), 0, False, False, True)
    subgoal = "Not Defterine merhaba yaz"
    verdict = check(action, PolicyContext(said_text="merhaba", foreground=claude, subgoal=subgoal))
    assert verdict.kind == "block"
    assert verdict.reason == ("Ön plandaki pencere 'Claude' (claude.exe); 'not defteri' değil. "
                              "Önce doğru pencereyi aç.")
    assert check(action, PolicyContext(said_text="merhaba", foreground=notepad, subgoal=subgoal)).kind == "allow"


@pytest.mark.parametrize("target", ["Hesap oluştur", "Create account", "Sign up", "Kaydol"])
def test_account_creation_needs_confirmation(target):
    from localdive.agent import policy as pol
    assert pol.RISKY.search(target)


@pytest.mark.parametrize("name,kind", [("İzin ver", "confirm"), ("Allow", "confirm"), ("Oluştur", "allow")])
def test_granting_a_permission_asks_first(name, kind):
    from localdive.agent.uia import Element
    hit = Element(0, name, "Button", (0, 0, 50, 20))
    assert check(Action("click", x=10, y=10, target=""), PolicyContext(said_text="taslak oluştur", hit=hit)).kind == kind


def test_menu_items_near_the_top_right_of_a_flyout_are_not_close_buttons():
    from localdive.agent.uia import Element
    popup = WindowInfo(5, "PopupHost", "explorer.exe", (60, 130, 300, 420), 0, False, False, True)
    folder = Element(0, "Klasör", "MenuItem", (70, 160, 290, 195), window=popup)
    action = Action("click", x=52, y=171, target="Klasör")
    assert check(action, PolicyContext(hit=folder, point=(180, 168), foreground=popup)).kind == "allow"
    bare = Element(0, "", "Pane", (60, 130, 300, 420), window=popup)
    assert check(action, PolicyContext(hit=bare, point=(180, 168), foreground=popup)).kind == "allow"
    window = WindowInfo(6, "Yaris", "explorer.exe", (0, 0, 1000, 700), 0, False, False, True)
    close = Element(0, "", "Pane", (0, 0, 1000, 700), window=window)
    assert check(action, PolicyContext(hit=close, point=(985, 15), foreground=window)).kind == "confirm"
