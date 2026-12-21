"""Only the changed part of a screenshot travels; the gateway rebuilds the whole picture."""
import json

import numpy as np
import pytest
from PIL import Image, ImageDraw

from localdive import wire
from localdive.server import CHAT
from tests.test_image_refs import remote  # noqa: F401
from tests.test_server import TOKEN, hit


def screen(n=0):
    frame = Image.effect_noise((640, 360), 30).convert("RGB") if n == 0 else BASE.copy()
    for i in range(n):
        ImageDraw.Draw(frame).rectangle((40 + 90 * i, 50 + 60 * i, 80 + 90 * i, 75 + 60 * i), "red")
    return frame


BASE = screen()


def ask(llm, *frames, **options):
    return llm.chat([{"role": "user", "content": [llm.picture(f) for f in frames]}], **options)[1]


def test_parts_cover_every_changed_pixel():
    old, new = BASE, screen(3)
    parts = wire.changed_parts(old, new)
    assert 1 <= len(parts) <= 4
    patched = old.copy()
    for box in parts:
        patched.paste(new.crop(box), box[:2])
    assert patched.tobytes() == new.tobytes()
    assert wire.changed_parts(old, old) == []
    assert wire.changed_parts(old, Image.new("RGB", (640, 360))) is None
    assert wire.changed_parts(old, Image.new("RGB", (64, 36))) is None


@pytest.mark.parametrize("stream", [False, True])
def test_second_screenshot_travels_as_a_change(remote, stream):  # noqa: F811
    host, llm, payloads, _ = remote
    llm.settings.role = "client"
    llm._gateway, gateway = lambda: gateway(), llm._gateway
    llm._chat_gateway.local_token = True
    options = {"on_text": lambda text: None} if stream else {}
    first = ask(llm, BASE, **options)["sent_kb"]
    second = ask(llm, BASE, screen(2), **options)["sent_kb"]
    third = ask(llm, BASE, screen(2), **options)["sent_kb"]
    assert first > 50 and second < first / 5 and third < 2
    urls = [p["image_url"]["url"] for p in json.loads(payloads[1])["messages"][0]["content"]]
    assert all(url.startswith("data:image/jpeg;base64,") for url in urls)
    assert json.loads(payloads[0])["messages"][0]["content"][0]["image_url"]["url"] == urls[0]
    assert payloads[1] == payloads[2]
    rebuilt = next(reversed(host.images._frames.values()))
    assert np.abs(np.asarray(rebuilt, int) - np.asarray(screen(2), int)).mean() < 6
    host.images.clear()
    assert ask(llm, BASE, screen(2), **options)["sent_kb"] > first and len(payloads) == 4


def test_malformed_bodies(remote):  # noqa: F811
    _, _, payloads, port = remote
    chat = {"messages": [{"role": "user", "content": "x"}]}
    good = wire.pack_frame(wire.frame_key(BASE), BASE, None)
    head = good[0]
    cases = [b"", b"\0\0\0\5abc", wire.pack(chat, [good])[:-5], wire.pack(chat, [good]) + b"x",
             wire.pack(chat, [({**head, "key": "x"}, good[1])]), wire.pack(chat, [({**head, "size": [10, 10]}, good[1])]),
             wire.pack(chat, [({**head, "size": [10**6, 10**6]}, good[1])]),
             wire.pack(chat, [({**head, "parts": [[0, 0, 3]]}, [b"abc"])])]
    headers = {**TOKEN, "Content-Type": wire.CONTENT_TYPE}
    for body in cases:
        assert hit(port, CHAT, method="POST", body=body, headers=headers)[0] == 400, body[:20]
    base = wire.pack(chat, [({**head, "base": "0" * 64}, good[1])])
    assert hit(port, CHAT, method="POST", body=base, headers=headers)[0] == 409
    assert hit(port, CHAT, method="POST", body=wire.pack(chat, [good]), headers={"Content-Type": wire.CONTENT_TYPE})[0] == 401
    assert payloads == []
