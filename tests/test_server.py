import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
from contextlib import contextmanager

import numpy as np
import pytest

from localdive.agent.loop import Agent, _Stopped
from localdive.config import Settings
from localdive.llm import LLM
from localdive.remote import gateway_url
from localdive.server import CHAT, Gateway, ModelHost


class FakeLLM:
    def __init__(self):
        self.loaded = False
        self.switched = []

    def start(self):
        self.loaded = True

    def stop(self):
        self.loaded = False

    def switch_model(self, name):
        self.switched.append(name)
        self.start()


class FakeWhisper:
    def __init__(self):
        self.loaded = False

    def load(self):
        self.loaded = True

    def unload(self):
        self.loaded = False

    def transcribe(self, audio, languages):
        assert self.loaded and audio.dtype == np.float32
        assert np.any(audio)
        return "İstanbul", languages[0]

    def quick(self, audio, languages):
        return self.transcribe(audio, languages)


@contextmanager
def serving(server):
    with server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join(3)


def hit(port, path="/health", *, method="GET", body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        with conn.getresponse() as response:
            return response.status, json.loads(response.read())
    finally:
        conn.close()


TOKEN = {"X-LocalDive-Token": "secret"}
LOGIN = {"Tailscale-User-Login": "host@example.com"}
CHAT_BODY = b'{"messages":[{"role":"user","content":"test"}]}'


@pytest.fixture
def host():
    value = ModelHost(Settings(),
                      llm=FakeLLM(), whisper=FakeWhisper(), gpu_probe=lambda: (512, 8192))
    yield value
    value.close()


def test_auth(host):
    trusted = False
    with serving(Gateway(host, "secret", port=0, login_lookup=lambda: "host@example.com",
                         trusted_peer=lambda sock: trusted)) as port:
        assert hit(port)[0] == 401
        assert hit(port, headers={"X-LocalDive-Token": "wrong"})[0] == 401
        assert hit(port, headers=LOGIN)[0] == 401
        code, health = hit(port, headers=TOKEN)
        assert code == 200
        assert health["model"] == "ui-venus-2-9b"
        assert health["available"] == ["ui-venus-2-9b", "qwen3-vl-8b"]
        assert hit(port, headers={**TOKEN, "Origin": "null"})[0] == 403
        trusted = True
        assert hit(port, headers={"Tailscale-User-Login": "other@example.com"})[0] == 401
        assert hit(port, headers=LOGIN)[0] == 200


def test_idle_and_active(host):
    now = 0
    host.clock = lambda: now
    with host.request():
        now = 601
        assert not host.unload_if_idle()
        assert host.llm.loaded and host.whisper.loaded
    now += 599
    assert not host.unload_if_idle()
    now += 1
    assert host.unload_if_idle()
    assert not host.llm.loaded and not host.whisper.loaded
    assert host.health()["models"] == "unloaded"
    with host.request():
        assert host.health()["models"] == "ready"


def test_load_waits_for_both_models_and_switch_serializes(host):
    entering, release = threading.Event(), threading.Event()
    load = host.whisper.load

    def slow_load():
        entering.set()
        assert release.wait(3)
        load()

    host.whisper.load = slow_load
    with serving(Gateway(host, "secret", port=0)) as port:
        assert hit(port, "/wake", method="POST", headers=TOKEN)[1]["models"] == "loading"
        assert entering.wait(1)
        results = []
        worker = threading.Thread(target=lambda: results.append(hit(
            port, "/asr?mode=final&languages=tr", method="POST", body=b"\x00\x01", headers=TOKEN)))
        worker.start()
        try:
            worker.join(.05)
            assert worker.is_alive()
        finally:
            release.set()
            worker.join(3)
        assert results == [(200, {"text": "İstanbul", "lang": "tr"})]
        with host.request():
            assert hit(port, "/model", method="POST", body=b'{"name":"qwen3-vl-8b"}', headers=TOKEN)[0] == 200
            assert host.llm.switched == []
        with host.request():
            assert host.llm.switched == ["qwen3-vl-8b"]


def test_final_overtakes_queued_quick(host):
    order = []
    busy, release = threading.Event(), threading.Event()
    audio = np.ones(100)

    def quick(audio, languages):
        order.append(languages[0])
        if languages == ("first",):
            busy.set()
            assert release.wait(3)

    host.whisper.quick = quick
    host.whisper.transcribe = lambda audio, languages: order.append("final")
    workers = [threading.Thread(target=host.asr, args=(audio, (label,), final))
               for label, final in (("first", False), ("second", False), ("tr", True))]
    workers[0].start()
    try:
        assert busy.wait(1)
        workers[1].start()
        workers[2].start()
        deadline = time.monotonic() + 2
        while not host._finals_waiting and time.monotonic() < deadline:
            time.sleep(.01)
        assert host._finals_waiting
    finally:
        release.set()
        for worker in workers:
            if worker.ident is not None:
                worker.join(3)
    assert order == ["first", "final", "second"]


def test_proxy_keepalive_and_agent_disconnect(host, monkeypatch, tmp_path):
    received, cancelled = threading.Event(), threading.Event()
    payloads = []

    class Upstream(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.path == CHAT
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            payloads.append(body)
            if body["messages"][0]["content"] == "test":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"choices":[{"message":{"content":"pong"}}]}')
            else:
                received.set()
                self.connection.settimeout(3)
                if not self.connection.recv(1):
                    cancelled.set()

    with serving(ThreadingHTTPServer(("127.0.0.1", 0), Upstream)) as upstream:
        host.settings.llm_port = upstream
        gateway = Gateway(host, "secret", port=0)
        assert gateway.RequestHandlerClass.timeout == 120
        with serving(gateway) as port:
            assert hit(port, CHAT, method="POST", body=CHAT_BODY, headers=TOKEN)[1]["choices"]
            token = tmp_path / "server_token"
            token.write_text("secret", encoding="utf-8")
            monkeypatch.setattr("localdive.remote.TOKEN_PATH", token)
            settings = Settings(role="host", server_port=port, models=host.settings.models)
            llm = LLM(settings, base_url=gateway_url(settings), start_timeout=3)
            try:
                llm.start()
                message = [{"role": "user", "content": "test"}]
                assert llm.chat(message)[0] == "pong"
                assert payloads[-1]["reasoning_format"] == "none"
                assert payloads[-1]["chat_template_kwargs"] == {"enable_thinking": False}
                chat_socket = llm._chat_gateway.connection.sock
                assert llm.chat(message, thinking=True)[0] == "pong"
                assert payloads[-1]["chat_template_kwargs"] == {"enable_thinking": True}
                assert llm.chat(message, thinking=None)[0] == "pong"
                assert "chat_template_kwargs" not in payloads[-1]
                assert llm._chat_gateway.connection.sock is chat_socket

                agent = Agent(llm, settings, None)

                def stop_agent():
                    if received.wait(3):
                        agent.stop()

                stopper = threading.Thread(target=stop_agent)
                stopper.start()
                try:
                    with pytest.raises(_Stopped):
                        agent._chat([{"role": "user", "content": "wait"}], timeout=3)
                    assert llm.chat(message, timeout=2)[0] == "pong"
                    assert llm._chat_gateway.connection.sock is not chat_socket
                    assert cancelled.wait(2)
                finally:
                    stopper.join(3)
                llm.switch_model("qwen3-vl-8b")
                assert llm.remote_health()["model"] == "qwen3-vl-8b"
            finally:
                llm.stop()


@pytest.mark.parametrize(("path", "body", "headers"), [
    (CHAT, b"{", TOKEN),
    (CHAT, b"", {**TOKEN, "Content-Length": str(64 * 1024**2 + 1)}),
    ("/asr?mode=final", b"", {**TOKEN, "Content-Length": str(4 * 1024**2 + 1)}),
    ("/asr?mode=final", b"x", TOKEN),
    ("/asr?mode=other", b"xx", TOKEN),
    ("/model", b'{"name":[]}', TOKEN),
])
def test_malformed_returns_json(host, path, body, headers):
    with serving(Gateway(host, "secret", port=0)) as port:
        code, response = hit(port, path, method="POST", body=body, headers=headers)
        assert code == 400 and response["error"]
