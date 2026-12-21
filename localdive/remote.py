"""HTTP transport shared by the remote speech and language model clients."""
import hashlib
import http.client
import io
import json
import select
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

from .config import ROOT

TOKEN_PATH = ROOT / "data" / "server_token"
OFFLINE = "Model sunucusuna ulaşılamıyor. Ana bilgisayar açık mı?"
LOADING = "Model yükleniyor"
IMAGE_DATA = "data:image/"
IMAGE_REF = "localdive-image:"  # followed by the sha256 of a data URL the gateway already has


class GatewayError(Exception):
    missing_images = False


def image_key(url):
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def map_images(messages, replace):
    """A copy of the messages with every image URL passed through replace; the caller's messages stay untouched."""
    def part(item):
        image = item.get("image_url") if isinstance(item, dict) else None
        if not isinstance(image, dict) or not isinstance(image.get("url"), str):
            return item
        return {**item, "image_url": {**image, "url": replace(image["url"])}}

    return [{**message, "content": [part(item) for item in message["content"]]}
            if isinstance(message.get("content"), list) else message for message in messages]


class _GatewayResponse(http.client.HTTPResponse):
    def __init__(self, sock, *args, deadline=None, cancel=None, **kwargs):
        super().__init__(sock, *args, **kwargs)
        self.started = False
        if deadline is not None:
            self.fp.close()
            self.fp = io.BufferedReader(_StreamReader(sock, deadline, cancel))

    def begin(self):
        if self.fp.peek(1):
            self.started = True
        super().begin()


class _StreamReader(io.RawIOBase):
    """Interruptible socket reads under HTTPResponse's buffered HTTP framing."""
    def __init__(self, sock, deadline, cancel):
        super().__init__()
        self.sock = sock
        # Keep the descriptor alive when HTTPConnection hands a close-delimited
        # response ownership of its socket.
        self._socket_file = sock.makefile("rb", buffering=0)
        self.deadline = deadline
        self.cancel = cancel

    def readable(self):
        return True

    def readinto(self, buffer):
        while True:
            if self.cancel is not None and self.cancel.is_set():
                raise ConnectionAbortedError()
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            try:
                # A TLS socket can already have decrypted bytes buffered.
                return self.sock.recv_into(buffer)
            except ssl.SSLWantWriteError:
                write = True
            except (BlockingIOError, ssl.SSLWantReadError):
                write = False
            select.select([] if write else [self.sock], [self.sock] if write else [],
                          [], min(remaining, 0.02))

    def close(self):
        self._socket_file.close()
        super().close()


def gateway_url(settings):
    if settings.role == "host":
        return f"http://127.0.0.1:{settings.server_port}"
    return settings.server_url


class GatewayConnection:
    """One connection, used by one caller at a time."""

    def __init__(self, url, *, local_token=False):
        try:
            self.url = urlsplit(url)
            self.url.port
        except ValueError:
            self.url = urlsplit("")
        self.local_token = local_token
        self.connection = None

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def request(self, path, *, body=None, content_type="application/json", timeout=2, cancel=None,
                read_stream=None):
        if self.url.scheme not in ("http", "https") or not self.url.hostname:
            raise GatewayError(OFFLINE)
        headers = {"Content-Type": content_type}
        if self.local_token:
            try:
                headers["X-LocalDive-Token"] = TOKEN_PATH.read_text(encoding="utf-8").strip()
            except OSError:
                pass
        deadline = time.monotonic() + timeout
        for attempt in range(2):
            response = None
            watcher = None
            done = threading.Event()

            def track_response(*args, **kwargs):
                nonlocal response
                response = _GatewayResponse(*args, **kwargs,
                                            deadline=deadline if read_stream is not None else None,
                                            cancel=cancel)
                return response

            try:
                if cancel is not None and cancel.is_set():
                    raise ConnectionAbortedError()
                remaining = max(0.001, deadline - time.monotonic())
                cls = http.client.HTTPSConnection if self.url.scheme == "https" else http.client.HTTPConnection
                if self.connection is None:
                    self.connection = cls(self.url.hostname, self.url.port, timeout=remaining)
                self.connection.response_class = track_response
                self.connection.timeout = remaining
                if self.connection.sock is not None:
                    self.connection.sock.settimeout(remaining)
                if cancel is not None and read_stream is None:
                    if self.connection.sock is None:
                        self.connection.connect()
                    sock = self.connection.sock

                    def watch():
                        while not done.wait(0.02):
                            if cancel.is_set():
                                try:
                                    sock.shutdown(socket.SHUT_RDWR)
                                except OSError:
                                    pass
                                return

                    if cancel.is_set():
                        raise ConnectionAbortedError()
                    watcher = threading.Thread(target=watch, daemon=True)
                    watcher.start()
                self.connection.request("GET" if body is None else "POST", path, body, headers)
                self.connection.sock.settimeout(0 if read_stream is not None else
                                                max(0.001, deadline - time.monotonic()))
                with self.connection.getresponse() as response:
                    if (read_stream is not None and response.status == 200 and
                            response.getheader("Content-Type", "").startswith("text/event-stream")):
                        data = read_stream(response, cancel)
                        if cancel is not None and cancel.is_set():
                            raise ConnectionAbortedError()
                        if time.monotonic() >= deadline:
                            raise TimeoutError()
                        return data
                    data = json.loads(response.read())
                    if not isinstance(data, dict):
                        raise ValueError("Expected a JSON object")
                    if response.status != 200:
                        error = GatewayError(data.get("error") or OFFLINE)
                        error.missing_images = response.status == 409 and data.get("missing_images") is True
                        raise error
                    return data
            except (OSError, http.client.HTTPException) as exc:
                self.close()
                retryable = (isinstance(exc, (ConnectionError, http.client.RemoteDisconnected))
                             and not isinstance(exc, ConnectionRefusedError)
                             and not (cancel is not None and cancel.is_set()))
                if (response is not None and response.started) or not retryable or attempt or time.monotonic() >= deadline:
                    raise GatewayError(OFFLINE) from exc
            except GatewayError:
                self.close()
                raise
            except (ValueError, TypeError, AttributeError) as exc:
                self.close()
                raise GatewayError("Model sunucusu geçersiz yanıt verdi") from exc
            finally:
                if watcher is not None:
                    done.set()
                    watcher.join()
                if cancel is not None and cancel.is_set():
                    self.close()
