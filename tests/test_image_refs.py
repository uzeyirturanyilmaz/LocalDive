"""Screenshots cross the network once; the model still receives the same request."""
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json

import pytest

from localdive.config import Settings
from localdive.llm import LLM
from localdive.remote import IMAGE_REF, gateway_url, image_key
from localdive.server import CHAT, Gateway, ImageCache, MissingImages, ModelHost, RequestError
from tests.test_server import FakeLLM, FakeWhisper, TOKEN, hit, serving


def picture(n):
    return f"data:image/jpeg;base64,{n}" + "A" * 50_000


def turn(url, text="bak"):
    return {"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}, {"type": "text", "text": text}]}


@pytest.fixture
def remote(monkeypatch, tmp_path):
    payloads = []

    class Upstream(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            payloads.append(raw)
            self.send_response(200)
            if json.loads(raw).get("stream"):
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b'data: {"choices":[{"delta":{"content":"pong"}}]}\n\ndata: [DONE]\n\n')
            else:
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"choices":[{"message":{"content":"pong"}}]}')

    host = ModelHost(Settings(), llm=FakeLLM(), whisper=FakeWhisper(), gpu_probe=lambda: (0, 0))
    token = tmp_path / "server_token"
    token.write_text("secret", encoding="utf-8")
    monkeypatch.setattr("localdive.remote.TOKEN_PATH", token)
    with serving(ThreadingHTTPServer(("127.0.0.1", 0), Upstream)) as upstream:
        host.settings.llm_port = upstream
        with serving(Gateway(host, "secret", port=0)) as port:
            settings = Settings(role="host", server_port=port, models=host.settings.models)
            llm = LLM(settings, base_url=gateway_url(settings), start_timeout=3)
            llm.start()
            try:
                yield host, llm, payloads, port
            finally:
                llm.stop()
    host.close()


@pytest.mark.parametrize("stream", [False, True])
def test_image_is_sent_once_and_model_gets_the_same_request(remote, stream):
    host, llm, payloads, _ = remote
    options = {"on_text": lambda text: None} if stream else {}
    messages = [turn(picture(1)), {"role": "assistant", "content": "ğ"}, turn(picture(2))]
    before = copy.deepcopy(messages)
    _, first = llm.chat(messages, **options)
    raw, second = llm.chat(messages, **options)
    assert raw == "pong" and messages == before
    assert first["sent_kb"] > 90 and second["sent_kb"] < 2
    assert payloads[0] == payloads[1]
    assert json.loads(payloads[1])["messages"] == messages
    assert ("first_s" in second) is stream


@pytest.mark.parametrize("stream", [False, True])
def test_forgetful_gateway_gets_the_images_again(remote, stream):
    host, llm, payloads, _ = remote
    options = {"on_text": lambda text: None} if stream else {}
    messages = [turn(picture(1)), turn(picture(2))]
    llm.chat(messages, **options)
    host.images.clear()
    raw, timings = llm.chat(messages, **options)
    assert raw == "pong" and timings["sent_kb"] > 90
    assert len(payloads) == 2 and payloads[0] == payloads[1]
    assert llm.chat(messages, **options)[1]["sent_kb"] < 2


def test_old_gateway_always_gets_full_images(remote):
    _, llm, payloads, _ = remote
    llm._monitor_stop.set()  # no background poll that would restore the flag
    if llm._monitor is not None:
        llm._monitor.join(6)
    llm._health = {k: v for k, v in llm._health.items() if k != "image_refs"}
    for _ in range(2):
        assert llm.chat([turn(picture(1))])[1]["sent_kb"] > 45
    assert payloads[0] == payloads[1]


def test_references_need_authorization_and_valid_form(remote):
    host, _, payloads, port = remote
    body = json.dumps({"messages": [turn(picture(1))]})
    assert hit(port, CHAT, method="POST", body=body)[0] == 401
    ref = json.dumps({"messages": [turn(IMAGE_REF + image_key(picture(1)))]})
    assert hit(port, CHAT, method="POST", body=ref)[0] == 401
    code, answer = hit(port, CHAT, method="POST", body=ref, headers=TOKEN)
    assert code == 409 and answer["missing_images"] is True
    bad = json.dumps({"messages": [turn(IMAGE_REF + "../x")]})
    assert hit(port, CHAT, method="POST", body=bad, headers=TOKEN)[0] == 400
    assert payloads == []


def test_cache_limits_and_order():
    cache = ImageCache(count=2, size=120_000)
    ref = lambda n: IMAGE_REF + image_key(picture(n))
    cache.expand([turn(picture(1)), turn(picture(2))])
    cache.expand([turn(ref(1))])  # used again: 2 is now the oldest
    cache.expand([turn(picture(3))])
    assert cache.expand([turn(ref(1)), turn(ref(3))])[1:] == (0, 2)
    with pytest.raises(MissingImages):
        cache.expand([turn(ref(2))])
    with pytest.raises(RequestError):
        cache.expand([turn(IMAGE_REF + "x")])
    small = ImageCache(count=5, size=60_000)
    small.expand([turn(picture(1)), turn(picture(2))])
    assert len(small._images) == 1


def test_idle_unload_forgets_images(remote):
    host, llm, _, _ = remote
    llm.chat([turn(picture(1))])
    assert host.images._images
    host._unload()
    assert not host.images._images
