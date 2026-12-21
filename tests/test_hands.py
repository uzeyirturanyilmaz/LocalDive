import threading
from contextlib import contextmanager

from localdive.agent import hands
from localdive.agent.types import Action


def fake_input(monkeypatch):
    calls = []
    marked = False

    @contextmanager
    def mark():
        nonlocal marked
        marked = True
        try:
            yield
        finally:
            marked = False

    def key(vk=0, scan=0, flags=0):
        assert marked
        calls.append(("key", vk, scan, flags))

    monkeypatch.setattr(hands, "cursor", lambda: (60, 40))
    monkeypatch.setattr(hands.ex.screen, "size", lambda: (101, 101))
    monkeypatch.setattr(hands.ex, "mouse", lambda *args: calls.append(("mouse", *args)))
    monkeypatch.setattr(hands.ex, "key", key)
    monkeypatch.setattr(hands.ex, "marking_injected_keys", mark)
    stop = threading.Event()
    return hands.Hands(stop), stop, calls


def test_glide_from_cursor_and_snap_for_each_press(monkeypatch):
    device, _, calls = fake_input(monkeypatch)
    device.execute(Action("triple_click"), (20, 80))
    moves = [c for c in calls if c[3] == hands.ex.MOVE_ABS]
    assert 38000 < moves[0][1] < 40000
    assert moves[-1][1:3] == (13107, 52428)
    presses = [c for c in calls if c[3] == hands.ex.MOVE_ABS | hands.ex.LEFT_DOWN]
    assert presses == [("mouse", 13107, 52428, hands.ex.MOVE_ABS | hands.ex.LEFT_DOWN)] * 3


def test_release_held_inputs_after_stop(monkeypatch):
    device, stop, calls = fake_input(monkeypatch)
    device.execute(Action("key_down", keys=["shift"]))
    device.execute(Action("mouse_down"), (20, 80))
    stop.set()
    device.release()
    assert calls[-2:] == [("key", hands.ex.VK["shift"], 0, hands.ex.KEY_UP),
                         ("mouse", 0, 0, hands.ex.LEFT_UP)]
    assert not device.held_keys
    device.release()
    assert calls.count(("mouse", 0, 0, hands.ex.LEFT_UP)) == 1


def test_type_unicode_and_crlf(monkeypatch):
    device, _, calls = fake_input(monkeypatch)
    device.execute(Action("type", text="ış😊\r\n"))
    assert [scan for _, vk, scan, flags in calls if flags == hands.ex.KEY_UNICODE] == [
        ord("ı"), ord("ş"), 0xD83D, 0xDE0A,
    ]
    assert [vk for _, vk, _, flags in calls if flags == 0] == [hands.ex.VK["enter"]]


def test_input_is_cancelled_if_foreground_changes_during_glide(monkeypatch):
    device, _, calls = fake_input(monkeypatch)
    assert device.execute(Action("click"), (20, 80), same_window=lambda: False) is False
    assert calls and all(call[3] == hands.ex.MOVE_ABS for call in calls)
