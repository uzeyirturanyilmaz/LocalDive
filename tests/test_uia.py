import sys
from contextlib import nullcontext
from types import SimpleNamespace

from localdive.agent import uia, world


class Control:
    def __init__(self, kind, name="", children=(), rect=(10, 100, 300, 200)):
        self.ControlTypeName = kind + "Control"
        self.Name = name
        self.AutomationId = ""
        self.IsOffscreen = False
        self.BoundingRectangle = SimpleNamespace(**dict(zip(("left", "top", "right", "bottom"), rect)))
        self.children, self.parent = list(children), None
        for child in children:
            child.parent = self

    def GetChildren(self):
        return self.children

    def GetParentControl(self):
        return self.parent


def fake_uia(monkeypatch, root, hit):
    monkeypatch.setitem(sys.modules, "uiautomation", SimpleNamespace(
        GetForegroundControl=lambda: root, ControlFromPoint=lambda *_: hit,
        UIAutomationInitializerInThread=nullcontext,
    ))
    monkeypatch.setattr(uia.screen, "dpi_aware", lambda: None)
    monkeypatch.setattr(uia.screen, "size", lambda: (1000, 800))
    monkeypatch.setattr(world, "window_at_point", lambda *_: None)


def test_document_order_and_ad_names_with_many_browser_controls(monkeypatch):
    hit = Control("Image")
    ad = Control("Hyperlink", "Google One", [hit])
    sponsors = Control("Group", children=[Control("Text", "Sponsorlu"), ad])
    first = Control("Group", children=[Control("Hyperlink", "1 A.M Study Session | [lofi hip hop]", rect=(10, 300, 300, 400))],
                    rect=(10, 300, 300, 400))
    second = Control("Hyperlink", "Second video", rect=(10, 500, 300, 600))
    document = Control("Document", "YouTube", [sponsors, first, second])
    toolbar = Control("ToolBar", "Toolbar", [Control("Button", str(i)) for i in range(90)])
    root = Control("Window", children=[toolbar, Control("Pane", children=[document])])
    fake_uia(monkeypatch, root, hit)
    page = uia.focused_elements(80)
    assert len(page) == 80
    assert [(e.name, e.ad) for e in page[:4]] == [
        ("Reklam alanı", True),
        ("Google One", True), ("1 A.M Study Session | [lofi hip hop]", False), ("Second video", False),
    ]
    actual = uia.element_at(100, 150)
    assert (actual.name, actual.control_type, actual.ad) == ("Google One", "Hyperlink", True)
    assert "Sponsorlu" in actual.parent_texts


def test_unnamed_hit_uses_named_descendant_containing_point(monkeypatch):
    child = Control("Button", "Ödemeyi tamamla", rect=(110, 100, 200, 160))
    other = Control("Button", "Vazgeç", rect=(210, 100, 300, 160))
    canvas = Control("Pane", children=[other, child])
    root = Control("Window", children=[canvas])
    fake_uia(monkeypatch, root, canvas)
    assert uia.element_at(115, 120).name == child.Name
    assert uia.element_at(40, 130).name == ""


def test_real_page_is_read_when_the_frame_has_empty_document_shells(monkeypatch):
    # Chrome: WebView/side-panel Documents without content come before the page in the tree.
    shell = Control("Document", "", [Control("Pane")])
    page = Control("Document", "Gelen Kutusu", [Control("Button", "Oluştur"), Control("Edit", "Postalarda arayın")])
    address = Control("Edit", "Adres ve arama çubuğu", rect=(10, 10, 300, 40))
    root = Control("Window", children=[Control("Pane", children=[shell]), Control("Pane", children=[page]),
                                       *(Control("Button", f"b{i}") for i in range(35)), address])
    fake_uia(monkeypatch, root, None)
    monkeypatch.setattr(uia, "_page_document", lambda auto: page)
    names = [e.name for e in uia.focused_elements(40)]
    assert names[:3] == ["Oluştur", "Postalarda arayın", "Adres ve arama çubuğu"]
    assert len(names) == 38


def test_a_row_and_its_checkbox_with_one_name_are_listed_once(monkeypatch):
    rows = [Control("DataItem", "Steam, indirim"), Control("CheckBox", "Steam, indirim"),
            Control("DataItem", "Steam, indirim", rect=(10, 300, 300, 340))]
    fake_uia(monkeypatch, Control("Window", children=[Control("Document", "x", rows)]), None)
    assert len(uia.focused_elements(80)) == 2


def test_the_whole_sponsored_card_is_an_ad(monkeypatch):
    # YouTube: "Sponsorlu" sits several levels below the card; the thumbnail has no name.
    mark = Control("Text", "Sponsorlu", rect=(620, 430, 700, 450))
    info = Control("Group", children=[Control("Group", children=[mark], rect=(610, 420, 900, 455))], rect=(610, 320, 1020, 460))
    title = Control("Hyperlink", "Steam Oyunlarında Dev İndirim!", rect=(618, 330, 980, 378))
    card = Control("Group", children=[title, info], rect=(191, 320, 1024, 560))
    video = Control("Hyperlink", "THE LAST OF US Gameplay Walkthrough", rect=(610, 578, 966, 631))
    page = Control("Group", children=[card, video], rect=(191, 320, 1024, 1500))
    fake_uia(monkeypatch, Control("Window", children=[Control("Document", "YouTube", [page])]), None)
    monkeypatch.setattr(uia.screen, "size", lambda: (1920, 1080))
    found = {e.name: e for e in uia.focused_elements(80)}
    assert found["Reklam alanı"].rect == (191, 320, 1024, 560)
    assert found["Steam Oyunlarında Dev İndirim!"].ad and not found["THE LAST OF US Gameplay Walkthrough"].ad


def test_turkish_name_column_is_not_an_advertisement(monkeypatch):
    header = Control("SplitButton", "Ad")
    item = Control("Edit", "Ad", rect=(100, 250, 300, 270))
    row = Control("ListItem", "taslak.txt", [item], rect=(100, 250, 900, 270))
    fake_uia(monkeypatch, Control("Window", children=[Control("List", "Öğe Görünümü", [header, row])]), item)
    assert not uia.element_at(150, 260).ad
    assert not any(e.ad for e in uia.focused_elements(80))
    assert uia.AD_LABEL.fullmatch("Ad · Google One") and uia.AD_LABEL.fullmatch("Sponsorlu")
