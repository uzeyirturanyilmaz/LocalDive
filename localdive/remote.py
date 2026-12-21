"""HTTP transport shared by the remote speech and language model clients."""
import http.client
import json
import socket
import threading
import time
from urllib.parse import urlsplit

from .config import ROOT

TOKEN_PATH = ROOT / "data" / "server_token"
OFFLINE = "Model sunucusuna ulaşılamıyor. Ana bilgisayar açık mı?"
LOADING = "Model yükleniyor"


class GatewayError(Exception):
    pass


class _GatewayResponse(http.client.HTTPResponse):
    def begin(self):
        if self.fp.peek(1):
            self.started = True
        super().begin()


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

    def request(self, path, *, body=None, content_type="application/json", timeout=2, cancel=None):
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
            done = threading.Event() if cancel is not None else None

            def track_response(*args, **kwargs):
                nonlocal response
                response = _GatewayResponse(*args, **kwargs)
                response.started = False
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
                if cancel is not None:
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
                self.connection.sock.settimeout(max(0.001, deadline - time.monotonic()))
                with self.connection.getresponse() as response:
                    data = json.loads(response.read())
                    if not isinstance(data, dict):
                        raise ValueError("Expected a JSON object")
                    if response.status != 200:
                        raise GatewayError(data.get("error") or OFFLINE)
                    return data
            except (OSError, http.client.HTTPException) as exc:
                self.close()
                retryable = (isinstance(exc, (ConnectionError, http.client.RemoteDisconnected))
                             and not isinstance(exc, ConnectionRefusedError)
                             and not (cancel is not None and cancel.is_set()))
                if (response is not None and response.started) or not retryable or attempt or time.monotonic() >= deadline:
                    raise GatewayError(OFFLINE) from exc
            except (ValueError, TypeError, AttributeError) as exc:
                self.close()
                raise GatewayError("Model sunucusu geçersiz yanıt verdi") from exc
            finally:
                if watcher is not None:
                    done.set()
                    watcher.join()
                if cancel is not None and cancel.is_set():
                    self.close()
