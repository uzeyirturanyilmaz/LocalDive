from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from websockets.sync.client import connect

from localdive import app, discover, remote
from localdive.config import Settings, load_settings, save_settings
from localdive.llm import LLM, LLMError
from localdive.remote import GatewayConnection, GatewayError, LOADING, OFFLINE, gateway_url
from localdive.server import Gateway, ModelHost
from localdive.service import Service
from localdive.speech import RemoteEngine, Speech, WhisperEngine
from localdive.tailscale import host_login
from tests.test_server import FakeLLM, FakeWhisper, serving


def wait_for(predicate, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.02)
    assert predicate()


def test_offline_service_and_mic_recover(monkeypatch, tmp_path):
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    token = tmp_path / "server_token"
    monkeypatch.setattr(remote, "TOKEN_PATH", token)
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(InputStream=lambda **kw: SimpleNamespace(
        start=lambda: None, stop=lambda: None, close=lambda: None)))
    class FakeVAD:
        def reset(self):
            pass

        def __call__(self, audio):
            return False

    monkeypatch.setattr("localdive.speech._SileroVAD", FakeVAD)

    settings = Settings(role="host", server_port=port)
    llm = LLM(settings, base_url=gateway_url(settings))
    service = Service(settings, llm, Speech, lambda ev: SimpleNamespace(stop=lambda: None),
                      gpu_probe=lambda: pytest.fail("remote service queried local GPU"), port=0,
                      status_interval=.05, metrics_path=tmp_path / "metrics.jsonl")
    assert isinstance(service.speech.engine, RemoteEngine)
    llm.start_background()
    try:
        service.start()
        with connect(f"ws://127.0.0.1:{service.port}") as ws:
            assert json.loads(ws.recv(timeout=2))["type"] == "state"
            assert json.loads(ws.recv(timeout=2))["server"] == "offline"
            ws.send(json.dumps({"type": "command", "text": "tarayıcıyı aç"}))
            deadline = time.monotonic() + 2
            while (event := json.loads(ws.recv(timeout=max(.001, deadline - time.monotonic()))))["type"] != "error":
                assert time.monotonic() < deadline
            assert event["message"] == OFFLINE
        with pytest.raises(LLMError, match="ulaşılamıyor"):
            llm.chat([])
        token.write_text("secret", encoding="utf-8")
        whisper = FakeWhisper()
        load_started, load_continue = threading.Event(), threading.Event()

        def slow_load():
            load_started.set()
            assert load_continue.wait(6)
            whisper.loaded = True

        whisper.load = slow_load
        host = ModelHost(settings, llm=FakeLLM(), whisper=whisper, gpu_probe=lambda: (512, 8192))
        host.sample_gpu()
        try:
            with serving(Gateway(host, "secret", port=port)):
                assert load_started.wait(6)
                try:
                    wait_for(lambda: service.status_msg()["server"] == "loading")
                    with pytest.raises(LLMError, match=LOADING):
                        llm.chat([])
                finally:
                    load_continue.set()
                wait_for(lambda: service.status_msg()["server"] == "ready")
                assert service.status_msg()["gpu_used_mb"] == 512
                assert service.speech.transcribe(np.ones(12, dtype=np.float32)) == ("İstanbul", "tr")
                sock = service.speech.engine._gateway.connection.sock
                settings.languages = ("en",)
                assert service.speech._quick(np.ones(12, dtype=np.float32)) == ("İstanbul", "en")
                assert service.speech.engine._gateway.connection.sock is sock
        finally:
            load_continue.set()
            host.close()
    finally:
        service.close()
        llm.stop()


@pytest.mark.parametrize("partial_response", [False, True])
def test_transport_retries_only_before_response_bytes(partial_response):
    attempts = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            attempts.append(self.path)
            if len(attempts) == 1:
                if partial_response:
                    self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n{")
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

    with serving(ThreadingHTTPServer(("127.0.0.1", 0), Handler)) as port:
        client = GatewayConnection(f"http://127.0.0.1:{port}")
        try:
            if partial_response:
                with pytest.raises(GatewayError):
                    client.request("/health")
                assert len(attempts) == 1
            else:
                assert client.request("/health") == {"ok": True}
                assert len(attempts) == 2
        finally:
            client.close()


def test_transport_reconnects_after_stale_keepalive():
    connections = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            connections.append(self.connection)
            body = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            if len(connections) == 1:
                self.close_connection = True  # Idle peer closes without a Connection header.

    with serving(ThreadingHTTPServer(("127.0.0.1", 0), Handler)) as port:
        client = GatewayConnection(f"http://127.0.0.1:{port}")
        try:
            assert client.request("/health") == {"ok": True}
            assert client.request("/health") == {"ok": True}
            assert len(connections) == 2 and connections[0] is not connections[1]
        finally:
            client.close()


@pytest.mark.parametrize(("errors", "online"), [
    ([TimeoutError, TimeoutError, TimeoutError], [True, True, False]),
    ([ConnectionRefusedError, ConnectionRefusedError], [True, False]),
    ([socket.gaierror, socket.gaierror], [True, False]),
    ([ConnectionRefusedError, TimeoutError, ConnectionRefusedError], [True, True, False]),
    ([TimeoutError, None, TimeoutError, TimeoutError], [True, True, True, True]),
])
def test_poll_failure_threshold_and_chat_state(monkeypatch, errors, online):
    llm = LLM(Settings(role="client"), base_url="http://example.test:8770")
    health = {"app": "LocalDive", "models": "ready"}
    responses = iter([None, *errors, None])
    states = iter([True, *online, True])

    def poll(path, *, timeout, **kwargs):
        assert timeout == 5
        if error := next(responses):
            raise GatewayError(OFFLINE) from error()
        return health

    def chat(path, **kwargs):
        assert path == "/v1/chat/completions"
        return {"choices": [{"message": {"content": "pong"}}]}

    def fail_chat(path, **kwargs):
        raise GatewayError(OFFLINE)

    def tick(interval):
        assert interval == 2
        expected = next(states)
        assert bool(llm.remote_health()) is expected
        if expected:
            monkeypatch.setattr(llm._chat_gateway, "request", chat)
            assert llm.chat([])[0] == "pong"
            monkeypatch.setattr(llm._chat_gateway, "request", fail_chat)
            with pytest.raises(LLMError, match=OFFLINE):
                llm.chat([])
            assert llm.remote_health() == health
        finished = len(observed) == len(errors) + 1
        if finished:
            llm._monitor_stop.set()
        observed.append(expected)
        return finished

    observed = []
    monkeypatch.setattr(llm, "_gateway", lambda: SimpleNamespace(request=poll, close=lambda: None))
    monkeypatch.setattr(llm._monitor_stop, "wait", tick)
    llm._monitor_gateway()
    assert observed == [True, *online, True]


def test_role_settings_and_launcher(monkeypatch, tmp_path):
    settings = load_settings(tmp_path / "missing.json")
    assert (settings.role, settings.server_url, settings.server_port) == ("local", "", 8770)
    assert isinstance(Speech(settings, None, None, None).engine, WhisperEngine)
    assert not LLM(settings).external
    settings.role, settings.server_url, settings.server_port = "client", "http://gpu.example.ts.net:8770", 8877
    path = tmp_path / "settings.json"
    save_settings(settings, path)
    settings = load_settings(path)
    assert gateway_url(settings) == settings.server_url
    assert settings.server_port == 8877
    assert isinstance(Speech(settings, None, None, None).engine, RemoteEngine)
    spawned = []
    monkeypatch.setattr(app.subprocess, "Popen", lambda args, **kw: spawned.append((args, kw)))
    monkeypatch.setattr(app, "single_instance", lambda name: None)
    app.start_gateway(settings, {})
    settings.role = "local"
    app.start_gateway(settings, {})
    settings.role = "host"
    app.start_gateway(settings, {})
    assert spawned == []
    monkeypatch.setattr(app, "single_instance", lambda name: 1)
    monkeypatch.setattr(app.ctypes, "windll", SimpleNamespace(
        kernel32=SimpleNamespace(CloseHandle=lambda handle: None)))
    app.start_gateway(settings, {})
    args, kw = spawned.pop()
    assert args[-2:] == ["-m", "localdive.server"]
    assert kw["creationflags"] & app.CREATE_BREAKAWAY_FROM_JOB
    assert kw["creationflags"] & app.DETACHED_PROCESS
    assert gateway_url(settings) == "http://127.0.0.1:8877"


def test_leftovers_preserve_gateway_tree():
    root = app.ROOT
    llama = str(root / "tools" / "llama.cpp" / "llama-server.exe")
    assert not app.is_leftover(["pythonw", "-m", "localdive.server"], "pythonw", str(root))
    assert not app.is_leftover([llama], llama, str(root), gateway_child=True)
    assert app.is_leftover([llama], llama, str(root))


def test_discovery_parsing_and_probe(monkeypatch):
    data = {
        "Self": {"DNSName": "LAPTOP.tail.ts.net.", "UserID": 41},
        "User": {"41": {"LoginName": "a@example.com"}},
        "Peer": {"a": {"DNSName": "gpu.tail.ts.net.", "Online": True},
                 "b": {"DNSName": "other.tail.ts.net.", "Online": False},
                 "c": {"DNSName": "100.12.2.4", "Online": True}},
    }
    urls = ["http://laptop.tail.ts.net:8770", "http://gpu.tail.ts.net:8770"]
    assert host_login(data) == "a@example.com"
    assert host_login({}) is None
    assert discover.candidates(data) == urls
    monkeypatch.setattr(discover, "probe", lambda url: url == urls[1])
    assert discover.discover(data) == urls[1]
    assert discover.discover({}) is None
