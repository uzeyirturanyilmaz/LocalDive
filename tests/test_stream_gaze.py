import json
import select
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from localdive.config import Settings
from localdive.llm import LLM, LLMError
from localdive.server import Gateway, ModelHost
from tests.test_pilot import pilot
from tests.test_server import FakeLLM, FakeWhisper, serving


def record(data):
    return b"data: " + json.dumps(data, ensure_ascii=False).encode("utf-8") + b"\r\n\r\n"


def delta(**fields):
    return record({"choices": [{"delta": fields}]})


DONE = b"data: [DONE]\r\n\r\n"
USAGE = {"prompt_tokens": 15, "completion_tokens": 9, "total_tokens": 24}
TIMINGS = {"predicted_ms": 34.0}


def upstream(produce, requests):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.connection, request))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()

            def send(chunk):
                self.wfile.write(b"%x\r\n" % len(chunk) + chunk + b"\r\n")

            try:
                produce(send, self.connection)
                self.wfile.write(b"0\r\n\r\n")
            except (ConnectionError, OSError):
                self.close_connection = True

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


@contextmanager
def streaming_client(upstream_port, via_gateway, monkeypatch, tmp_path):
    if not via_gateway:
        llm = LLM(Settings(), base_url=f"http://127.0.0.1:{upstream_port}")
        try:
            yield llm
        finally:
            llm.stop()
        return
    token = tmp_path / "token"
    token.write_text("secret", encoding="utf-8")
    monkeypatch.setattr("localdive.remote.TOKEN_PATH", token)
    settings = Settings(role="host", llm_port=upstream_port)
    host = ModelHost(settings, llm=FakeLLM(), whisper=FakeWhisper(), gpu_probe=lambda: (0, 0))
    try:
        with serving(Gateway(host, "secret", port=0)) as gateway:
            llm = LLM(settings, base_url=f"http://127.0.0.1:{gateway}")
            with host.request():
                llm._update_health(host.health())
            try:
                yield llm
            finally:
                llm.stop()
    finally:
        host.close()


@pytest.mark.parametrize("via_gateway", [False, True])
def test_streaming_chat_split_utf8_usage_done_and_keepalive(via_gateway, monkeypatch, tmp_path):
    requests = []

    def produce(send, sock):
        data = delta(reasoning_content="İşaret (432, 282)") + delta(content="<action>") + delta(
            content="Wait()</action>") + record({"choices": [], "usage": USAGE, "timings": TIMINGS})
        for offset in range(0, len(data), 7):
            send(data[offset:offset + 7])
        send(DONE + b"event: error\n\n")

    with serving(upstream(produce, requests)) as port:
        with streaming_client(port, via_gateway, monkeypatch, tmp_path) as llm:
            for attempt in range(2):
                seen = []
                content, timings = llm.chat([], on_text=seen.append)
                assert content == "<think>\nİşaret (432, 282)\n</think>\n\n<action>Wait()</action>"
                assert seen == ["<think>\nİşaret (432, 282)",
                                "<think>\nİşaret (432, 282)\n</think>\n\n<action>", content]
                assert timings.pop("wall_ms") > 0
                assert timings.pop("first_s") >= 0
                timings.pop("sent_kb", None)  # remote only
                assert timings == {**TIMINGS, "usage": USAGE}
                current = llm._chat_gateway.connection.sock
                if attempt == 0:
                    sock = current
                else:
                    assert current is sock and current is not None
            assert all(body["stream"] is True and body["stream_options"] == {"include_usage": True}
                       for _, body in requests)
        if not via_gateway:
            assert requests[0][0] is requests[1][0]


@pytest.mark.parametrize(("failure", "via_gateway"), [
    ("cancel", False), ("cancel_async", False), ("cancel_async", True),
    ("timeout", False), ("error", False), ("truncated", False),
])
def test_stream_failure_after_first_chunk_is_never_retried(failure, via_gateway, monkeypatch, tmp_path):
    requests, seen = [], []
    disconnected = threading.Event()
    cancel = threading.Event()
    canceller = threading.Timer(0.15, cancel.set)

    def produce(send, sock):
        send(delta(content="Başladı"))
        if failure in {"cancel", "cancel_async", "timeout"}:
            if select.select([sock], [], [], 3)[0] and not sock.recv(1):
                disconnected.set()
        elif failure == "error":
            send(b"event: error\ndata: {}\n\n")

    def on_text(text):
        seen.append(text)
        if failure == "cancel":
            cancel.set()
        elif failure == "cancel_async":
            canceller.start()

    with serving(upstream(produce, requests)) as port:
        with streaming_client(port, via_gateway, monkeypatch, tmp_path) as client:
            started = time.monotonic()
            try:
                with pytest.raises(LLMError):
                    client.chat([], on_text=on_text, cancel=cancel, timeout=0.4 if failure == "timeout" else 2)
            finally:
                canceller.cancel()
            assert time.monotonic() - started < 1.5
            assert seen == ["Başladı"] and len(requests) == 1
            if failure in {"cancel", "cancel_async", "timeout"}:
                assert disconnected.wait(1)


def test_stream_retries_once_after_disconnect_before_response():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(self.rfile.read(int(self.headers["Content-Length"])))
            if len(requests) == 1:
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(delta(content="Hazır") + DONE)

    with serving(ThreadingHTTPServer(("127.0.0.1", 0), Handler)) as port:
        client = LLM(Settings(), base_url=f"http://127.0.0.1:{port}")
        try:
            assert client.chat([], on_text=lambda text: None)[0] == "Hazır"
            assert len(requests) == 2 and requests[0] == requests[1]
        finally:
            client.stop()


def test_gaze_extraction():
    from localdive.agent.pilot import _gaze_point

    assert _gaze_point("Saat 12:30, 2.000 TL, 21/12/2026") == (None, "think")
    assert _gaze_point("<think>(432, 282), [12, 34], x=9, y=999") == ((9, 999), "think")
    assert _gaze_point("(0, 999) [1000, 10] [-12, 0] [1, 2) x=2, y=3.5") == ((0, 999), "think")
    assert _gaze_point("x=432, y=2", partial=True) == (None, "think")
    assert _gaze_point("<think>[13, 50]</think>") == ((13, 50), "think")
    assert _gaze_point("<action>Click(box=(432, 282)") == ((432, 282), "act")
    assert _gaze_point("<action>Sequence(actions=[Click(box=[0, 999]), Ty") == ((0, 999), "act")
    assert _gaze_point("<action>Type(content='Click(box=(51, 34))')") == (None, "act")


def test_gaze_lifecycle_rate_and_certain_target_precede_step(monkeypatch):
    from types import SimpleNamespace

    now = [5.0]
    agent = pilot(["Finished()"])
    monkeypatch.setattr("localdive.agent.pilot.time", SimpleNamespace(monotonic=lambda: now[0]))
    agent._wait = lambda delay: now.__setitem__(0, now[0] + delay)
    gazes = []
    emit = agent.events.emit

    def capture(kind, **payload):
        emit(kind, **payload)
        if kind == "gaze":
            gazes.append((now[0], payload))
            if len(gazes) == 2:
                raise RuntimeError("listener failed")

    def chat(messages, *, on_text, **kwargs):
        agent.llm.chat = lambda *args, **kw: ("<action>Finished()</action>", {})
        on_text("<think>[111, 120]")
        now[0] += .11
        on_text("<think>[111, 120] [121, 123]")
        now[0] += .11
        on_text("<think>[111, 120] [121, 123] (124, 124)")
        on_text("<think>[111, 120] [121, 123] (220, 220)")
        now[0] += .01
        on_text("<think>[111, 120] [121, 123] (220, 220) (420, 400)")
        raw = "<think>[111, 120] [121, 123] (220, 220) (420, 400)</think><action>Click(box=(432, 282))</action>"
        on_text(raw)
        return raw, {}

    agent.llm.chat = chat
    agent.events.emit = capture
    assert agent.run("Tıkla").ok
    events = agent.events.events
    step = next(i for i, (kind, _) in enumerate(events) if kind == "step")
    assert events[step - 1] == ("gaze", {"x": 138, "y": 51, "phase": "act", "certain": True})
    assert events[step + 1][0] == "ring"
    assert events[-2][1]["phase"] == "rest"
    moving = [(t, g) for t, g in gazes if g["phase"] != "rest"]
    assert all(two[0] - one[0] >= .1 - 1e-9 for one, two in zip(moving, moving[1:]))
    assert [(g["x"], g["y"]) for _, g in moving[:3]] == [(0, 0), (39, 22), (70, 40)]
