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
    first = Control("Group", children=[Control("Hyperlink", "1 A.M Study Session | [lofi hip hop]")])
    second = Control("Hyperlink", "Second video")
    document = Control("Document", "YouTube", [sponsors, first, second])
    toolbar = Control("ToolBar", "Toolbar", [Control("Button", str(i)) for i in range(90)])
    root = Control("Window", children=[toolbar, Control("Pane", children=[document])])
    fake_uia(monkeypatch, root, hit)
    page = uia.focused_elements(80)
    assert len(page) == 80
    assert [(e.name, e.ad) for e in page[:3]] == [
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
