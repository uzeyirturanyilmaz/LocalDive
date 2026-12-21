"""Loopback gateway for the host's language and speech models."""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import PackageNotFoundError, version
import hmac
import http.client
import json
import logging
from logging.handlers import RotatingFileHandler
import re
import secrets
import select
import socket
import threading
import time
from urllib.parse import parse_qs, urlsplit

import numpy as np

from .app import kill_on_close_job, single_instance
from . import wire
from .config import ROOT, load_settings
from .llm import LLM, nvidia_gpu
from .remote import IMAGE_DATA, IMAGE_REF, LOADING, TOKEN_PATH, _GatewayResponse, image_key, map_images
from .speech import WhisperEngine
from .tailscale import host_login, serve_peer, status

log = logging.getLogger(__name__)
CHAT = "/v1/chat/completions"
CHAT_LIMIT = 64 * 1024**2
ASR_LIMIT = 4 * 1024**2
BAD_INPUT = "Geçersiz istek"
LOAD_ERROR = "Model yüklenemedi"
IMAGE_COUNT = 24
IMAGE_BYTES = 48 * 1024**2
FRAME_COUNT = 6  # decoded screenshots kept so that the next one can be sent as a change
try:
    VERSION = version("localdive")
except PackageNotFoundError:
    VERSION = "0.1.0"


class RequestError(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message


class MissingImages(RequestError):
    def __init__(self):
        super().__init__(409, "Ekran görüntüsü yeniden gerekli")


class ImageCache:
    """The last screenshots, in memory only, so that a client sends each one once."""

    def __init__(self, count=IMAGE_COUNT, size=IMAGE_BYTES):
        self.count, self.size = count, size
        self._images = OrderedDict()
        self._frames = OrderedDict()
        self._lock = threading.Lock()

    def expand(self, messages):
        """(messages with every reference replaced by its image, new images, reused images)"""
        new = reused = 0

        def full(url):
            nonlocal new, reused
            if url.startswith(IMAGE_DATA):
                new += 1
                self._images[key := image_key(url)] = url
                self._images.move_to_end(key)
            elif url.startswith(IMAGE_REF):
                key = url[len(IMAGE_REF):]
                if not re.fullmatch(r"[0-9a-f]{64}", key):
                    raise RequestError(400, BAD_INPUT)
                if key not in self._images:
                    raise MissingImages()
                reused += 1
                self._images.move_to_end(key)
                url = self._images[key]
            return url

        with self._lock:
            try:
                return map_images(messages, full), new, reused
            finally:
                while len(self._images) > self.count or sum(map(len, self._images.values())) > self.size:
                    self._images.popitem(last=False)

    def add(self, frames):
        for head, blobs in frames:
            key, base = head.get("key"), head.get("base")
            if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
                raise RequestError(400, BAD_INPUT)
            with self._lock:
                old = self._frames.get(base) if base is not None else None
            if base is not None and old is None:
                raise MissingImages()
            try:
                frame = wire.build(head, blobs, old)
            except wire.WireError as exc:
                raise RequestError(400, BAD_INPUT) from exc
            url = wire.jpeg_url(frame, 95)
            with self._lock:
                self._frames[key], self._images[key] = frame, url
                self._frames.move_to_end(key)
                self._images.move_to_end(key)
                while len(self._frames) > FRAME_COUNT:
                    self._frames.popitem(last=False)

    def clear(self):
        with self._lock:
            self._images.clear()
            self._frames.clear()


class ModelHost:
    def __init__(self, settings, *, llm=None, whisper=None, clock=time.monotonic,
                 idle_s=600, ready_timeout=300, gpu_probe=nvidia_gpu):
        self.settings = replace(settings, role="local", models=dict(settings.models))
        self.llm = llm if llm is not None else LLM(self.settings, log_output=False)
        self.whisper = whisper if whisper is not None else WhisperEngine()
        self.clock, self.idle_s, self.ready_timeout = clock, idle_s, ready_timeout
        self._gpu_probe = gpu_probe
        self.images = ImageCache()
        self._gpu = (0, 0)
        self._changed = threading.Condition()
        self._asr = threading.Condition()
        self._asr_busy = False
        self._finals_waiting = 0
        self._state = "unloaded"
        self._active = 0
        self._last_use = clock()
        self._transition = None

    def health(self):
        with self._changed:
            proc = getattr(self.llm, "proc", None)
            if self._state == "ready" and proc is not None and proc.poll() is not None:
                self._wake_locked()
            return {
                "app": "LocalDive", "version": VERSION, "models": self._state,
                "model": self.settings.model, "available": list(self.settings.models),
                "error": LOAD_ERROR if self._state == "error" else "",
                "image_refs": True, "frames": 1,
                "gpu_used_mb": self._gpu[0], "gpu_total_mb": self._gpu[1],
            }

    def sample_gpu(self):
        self._gpu = self._gpu_probe()

    def _wake_locked(self):
        proc = getattr(self.llm, "proc", None)
        if self._state in ("unloaded", "error") or (
            self._state == "ready" and proc is not None and proc.poll() is not None
        ):
            self._load_locked(self.settings.model)

    def wake(self):
        with self._changed:
            self._last_use = self.clock()
            self._wake_locked()
            return self.health()

    def switch_model(self, name):
        with self._changed:
            if name not in self.settings.models:
                raise RequestError(400, BAD_INPUT)
            if self._state == "loading":
                if name != self.settings.model:
                    raise RequestError(503, LOADING)
            elif name != self.settings.model or self._state != "ready":
                self._load_locked(name)
            self._last_use = self.clock()
            return self.health()

    def _load_locked(self, name):
        switch = name != self.settings.model
        self.settings.model = name
        self._state = "loading"
        self._transition = threading.Thread(target=self._load, args=(name, switch), daemon=True)
        self._transition.start()

    def _load(self, name, switch):
        with self._changed:
            self._changed.wait_for(lambda: self._active == 0)
        state = "error"
        try:
            if switch:
                self.llm.switch_model(name)
            else:
                self.llm.start()
            self.whisper.load()
            state = "ready"
        except Exception as exc:
            log.error("Model yüklenemedi (%s)", type(exc).__name__)
            self._unload()
        finally:
            with self._changed:
                self._state = state
                self._last_use = self.clock()
                self._changed.notify_all()

    def _unload(self):
        self.images.clear()
        try:
            self.llm.stop()
        finally:
            self.whisper.unload()

    def unload_if_idle(self):
        with self._changed:
            if self._state != "ready" or self._active or self.clock() - self._last_use < self.idle_s:
                return False
            self._unload()
            self._state = "unloaded"
            return True

    @contextmanager
    def request(self, disconnected=lambda: False):
        deadline = time.monotonic() + self.ready_timeout
        with self._changed:
            self._last_use = self.clock()
            self._wake_locked()
            while self._state == "loading":
                if disconnected():
                    raise ConnectionAbortedError()
                remain = deadline - time.monotonic()
                if remain <= 0:
                    raise RequestError(503, LOADING)
                self._changed.wait(min(remain, 0.1))
            if self._state != "ready":
                raise RequestError(503, LOAD_ERROR)
            self._active += 1
        try:
            yield
        finally:
            with self._changed:
                self._active -= 1
                self._last_use = self.clock()
                self._changed.notify_all()

    def asr(self, audio, languages, final, disconnected=lambda: False):
        with self._asr:
            self._finals_waiting += int(final)
            try:
                while self._asr_busy or (not final and self._finals_waiting):
                    if disconnected():
                        raise ConnectionAbortedError()
                    self._asr.wait(0.1)
                if disconnected():
                    raise ConnectionAbortedError()
            finally:
                self._finals_waiting -= int(final)
                self._asr.notify_all()
            self._asr_busy = True
        try:
            decode = self.whisper.transcribe if final else self.whisper.quick
            return decode(audio, languages)
        finally:
            with self._asr:
                self._asr_busy = False
                self._asr.notify_all()

    def close(self):
        if self._transition is not None:
            self._transition.join()
        with self._changed:
            self._changed.wait_for(lambda: self._active == 0)
            self._unload()
            self._state = "unloaded"


class Gateway(ThreadingHTTPServer):
    def __init__(self, host, token, *, port=None, login_lookup=None, trusted_peer=serve_peer):
        self.host = host
        self.token = token.encode("utf-8")
        self._login_lookup = login_lookup or (lambda: host_login(status()))
        self.trusted_peer = trusted_peer
        self._login = None
        self._next_lookup = 0
        self._login_lock = threading.Lock()
        super().__init__(("127.0.0.1", host.settings.server_port if port is None else port), Handler)

    def verify_login(self, login, sock):
        if not login or not self.trusted_peer(sock):
            return False
        with self._login_lock:
            if self._login is None and time.monotonic() >= self._next_lookup:
                self._login = self._login_lookup() or None
                self._next_lookup = time.monotonic() + 2
            return bool(self._login and login == self._login)

    def handle_error(self, request, client_address):
        log.warning("HTTP bağlantısı sonlandı")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 120

    def log_message(self, format, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self._json({"error": BAD_INPUT}, code)

    def _json(self, data, code=200):
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json")

    def _send(self, code, body, content_type):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def handle_expect_100(self):
        self.send_error(400)
        return False

    def _authorized(self):
        if "Origin" in self.headers:
            raise RequestError(403, "Tarayıcı isteklerine izin verilmiyor")
        token = self.headers.get("X-LocalDive-Token", "").encode("utf-8")
        if self.server.token and hmac.compare_digest(self.server.token, token):
            return
        if not self.server.verify_login(self.headers.get("Tailscale-User-Login"), self.connection):
            raise RequestError(401, "Yetkisiz istek")

    def _body(self, limit):
        lengths = self.headers.get_all("Content-Length", [])
        if "Transfer-Encoding" in self.headers or len(lengths) > 1:
            raise RequestError(400, BAD_INPUT)
        length = lengths[0] if lengths else "0"
        if not length.isascii() or not length.isdecimal() or len(length) > 10:
            raise RequestError(400, BAD_INPUT)
        size = int(length)
        if size > limit:
            raise RequestError(400, BAD_INPUT)
        try:
            body = self.rfile.read(size)
        except OSError as exc:
            raise RequestError(400, BAD_INPUT) from exc
        if len(body) != size:
            raise RequestError(400, BAD_INPUT)
        return body

    def _disconnected(self):
        try:
            return bool(select.select([self.connection], [], [], 0)[0]
                        and not self.connection.recv(1, socket.MSG_PEEK))
        except OSError:
            return True

    def _proxy(self, body):
        """Returns when the first byte of the answer arrived, or None."""
        first = None
        conn = http.client.HTTPConnection("127.0.0.1", self.server.host.settings.llm_port, timeout=300)
        done = threading.Event()
        cancel = threading.Event()
        watcher = None
        replied = False
        try:
            conn.connect()

            def watch():
                while not done.wait(0.05):
                    if self._disconnected():
                        cancel.set()
                        return

            watcher = threading.Thread(target=watch, daemon=True)
            watcher.start()
            conn.request("POST", CHAT, body=body, headers={"Content-Type": "application/json"})
            conn.sock.setblocking(False)
            conn.response_class = partial(_GatewayResponse, deadline=time.monotonic() + 300, cancel=cancel)
            with conn.getresponse() as response:
                content_type = response.getheader("Content-Type", "application/json")
                if content_type.startswith("text/event-stream"):
                    replied = True
                    self.send_response(response.status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    while chunk := response.read1(16384):
                        first = first or time.monotonic()
                        self.wfile.write(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
                    self.wfile.write(b"0\r\n\r\n")
                else:
                    data = response.read()
                    first = time.monotonic()
                    replied = True
                    self._send(response.status, data, content_type)
        except (OSError, http.client.HTTPException):
            self.close_connection = True
            if not replied and not self._disconnected():
                self._json({"error": LOAD_ERROR}, 502)
        finally:
            done.set()
            conn.close()
            if watcher is not None:
                watcher.join()
        return first

    def _dispatch(self):
        self._authorized()
        path = urlsplit(self.path)
        host = self.server.host
        if self.command == "GET":
            self._body(0)
            if path.path != "/health":
                raise RequestError(404, BAD_INPUT)
            self._json(host.health())
            return
        if path.path in ("/wake", "/keepalive"):
            self._body(0)
            self._json(host.wake())
        elif path.path == "/model":
            data = json.loads(self._body(4096))
            if not isinstance(data, dict) or not isinstance(data.get("name"), str):
                raise RequestError(400, BAD_INPUT)
            self._json(host.switch_model(data["name"]))
        elif path.path == CHAT:
            started = time.monotonic()
            body = self._body(CHAT_LIMIT)
            received, size = time.monotonic(), len(body)
            if packed := self.headers.get("Content-Type") == wire.CONTENT_TYPE:
                data, frames = wire.unpack(body)
            else:
                data = json.loads(body)
            if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
                raise RequestError(400, BAD_INPUT)
            if any(not isinstance(message, dict) or not isinstance(message.get("role"), str)
                   for message in data["messages"]):
                raise RequestError(400, BAD_INPUT)
            if packed:
                host.images.add(frames)
            data["messages"], new, reused = host.images.expand(data["messages"])
            if packed:
                new, reused = len(frames), reused - len(frames)
            if packed or reused:
                body = json.dumps(data).encode("utf-8")
            with host.request(self._disconnected):
                asked = time.monotonic()
                first = self._proxy(body)
            log.info("chat: %d KB alındı %.2f s, ilk yanıt %.2f s, toplam %.2f s, görüntü %d yeni %d eski",
                     size / 1024, received - started, (first or time.monotonic()) - asked,
                     time.monotonic() - started, new, reused)
        elif path.path == "/asr":
            query = parse_qs(path.query, keep_blank_values=True)
            modes = query.get("mode", [])
            languages = query.get("languages", ["tr,en"])
            if modes not in (["quick"], ["final"]) or len(languages) != 1:
                raise RequestError(400, BAD_INPUT)
            languages = tuple(languages[0].split(","))
            if any(lang not in ("tr", "en") for lang in languages):
                raise RequestError(400, BAD_INPUT)
            body = self._body(ASR_LIMIT)
            if not body or len(body) % 2:
                raise RequestError(400, BAD_INPUT)
            audio = np.frombuffer(body, dtype="<i2").astype(np.float32) / 32768
            with host.request(self._disconnected):
                text, lang = host.asr(audio, languages, modes == ["final"], self._disconnected)
            self._json({"text": text, "lang": lang})
        else:
            raise RequestError(404, BAD_INPUT)

    def do_GET(self):
        try:
            try:
                self._dispatch()
            except (ValueError, RecursionError):
                raise RequestError(400, BAD_INPUT)
            except (RequestError, OSError):
                raise
            except Exception as exc:
                log.error("Model isteği başarısız (%s)", type(exc).__name__)
                raise RequestError(500, "Model isteği başarısız") from exc
        except RequestError as exc:
            self.close_connection = True
            try:
                data = {"error": exc.message}
                if isinstance(exc, MissingImages):
                    data["missing_images"] = True
                self._json(data, exc.code)
            except OSError:
                pass
        except OSError:
            self.close_connection = True

    do_POST = do_GET


def load_token(path=TOKEN_PATH):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        old = path.read_text(encoding="utf-8").strip()
        if old:
            return old
    token = secrets.token_urlsafe(32)
    pending = path.with_suffix(".new")
    pending.write_text(token, encoding="utf-8")
    pending.replace(path)
    return token


def main():
    mutex = single_instance("Local\\LocalDiveServer")
    if mutex is None:
        return
    job = kill_on_close_job()
    folder = ROOT / "logs"
    folder.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, handlers=[
        RotatingFileHandler(folder / "server.log", maxBytes=1024**2, backupCount=3, encoding="utf-8")
    ])
    host = ModelHost(load_settings())
    stop = threading.Event()

    def maintenance():
        while not stop.is_set():
            host.unload_if_idle()
            host.sample_gpu()
            stop.wait(2)

    with Gateway(host, load_token()) as server:
        worker = threading.Thread(target=maintenance, daemon=True)
        worker.start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            worker.join()
            host.close()


if __name__ == "__main__":
    main()
