"""Persistent llama-server manager (one resident process, addressed by base URL)."""
from __future__ import annotations

import json
import socket
import subprocess
import threading
import time
from collections import OrderedDict
import urllib.error
import urllib.request
from pathlib import Path

from . import wire
from .config import ROOT, Settings
from .remote import (GatewayConnection, GatewayError, IMAGE_DATA, IMAGE_REF, LOADING, OFFLINE,
                     image_key, map_images)

DEFAULT_EXE = ROOT / "tools" / "llama.cpp" / "llama-server.exe"
RESTARTING = "Model yeniden başlatılıyor"
CREATE_NO_WINDOW = 0x08000000
SENT_IMAGES = 12  # fewer than the gateway keeps, so a remembered image is normally still there


def nvidia_gpu() -> tuple[int, int]:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=3, creationflags=CREATE_NO_WINDOW).stdout
        used, total = out.strip().splitlines()[0].split(",")
        return int(used), int(total)
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return 0, 0


class LLMError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _chat_content(message):
    content = message.get("content") or ""
    if reasoning := message.get("reasoning_content"):
        return f"<think>\n{reasoning}\n</think>\n\n{content}"
    return content


def _read_chat_stream(response, on_text, cancel):
    """Decode SSE records across arbitrary HTTP and UTF-8 chunk boundaries."""
    pending = b""
    fields = []
    event = b""
    done = False
    saw_choice = False
    message = {}
    result = {"choices": [{"message": message}]}
    while chunk := response.read1(16384):
        # Consume HTTP framing after [DONE] so keep-alive can reuse the socket.
        if done:
            continue
        *lines, pending = (pending + chunk).split(b"\n")
        for line in lines:
            line = line.rstrip(b"\r")
            if line.startswith(b"data:"):
                fields.append(line[5:].lstrip(b" "))
            elif line.startswith(b"event:"):
                event = line[6:].strip()
            elif not line:
                data = b"\n".join(fields)
                fields.clear()
                if event == b"error":
                    raise GatewayError("Model akışı hata verdi")
                event = b""
                if not data:
                    continue
                if data == b"[DONE]":
                    done = True
                    break
                item = json.loads(data)
                if "error" in item:
                    raise GatewayError("Model akışı hata verdi")
                for field in ("timings", "usage"):
                    if item.get(field) is not None:
                        result[field] = item[field]
                choices = item.get("choices") or []
                if choices:
                    saw_choice = True
                    delta = choices[0].get("delta") or {}
                    changed = False
                    for field in ("reasoning_content", "content"):
                        if part := delta.get(field):
                            message[field] = message.get(field, "") + part
                            changed = True
                    if changed:
                        # Keep separate reasoning open until the answer begins.
                        partial = _chat_content(message) if message.get("content") else (
                            "<think>\n" + message["reasoning_content"])
                        try:
                            on_text(partial)
                        except Exception:
                            pass
                        if cancel.is_set():
                            raise ConnectionAbortedError()
    if not done or not saw_choice:
        raise GatewayError("Model akışı tamamlanmadı")
    return result


class LLM:
    def __init__(self, settings: Settings, server_exe: Path | None = None, base_url: str | None = None,
                 command: list[str] | None = None, log_path: Path | None = None, start_timeout: float = 300,
                 log_output: bool = True):
        """base_url given -> remote/external server, no process is managed.
        command overrides the server command line (tests)."""
        self.settings = settings
        self.server_exe = Path(server_exe) if server_exe else DEFAULT_EXE
        self.external = base_url is not None
        self.remote = self.external and settings.role in ("host", "client")
        self.base_url = (base_url if self.external else f"http://127.0.0.1:{settings.llm_port}").rstrip("/")
        self._command = command
        self.log_path = log_path or ROOT / "logs" / "llama-server.log"
        self.start_timeout = start_timeout
        self.log_output = log_output
        self.proc: subprocess.Popen | None = None
        self._log = None
        self._lock = threading.RLock()
        self._restarting = False
        self._stopped = False
        self._health = {}
        self._monitor_stop = threading.Event()
        self._monitor = None
        self._chat_condition = threading.Condition()
        self._chat_gateway = self._gateway()
        self._chat_cancel = None
        self._sent_images: list[str] = []  # newest last
        self._frames: OrderedDict = OrderedDict()  # key -> screenshot, for the messages still in use
        self._picture_lock = threading.Lock()  # one chat with pictures at a time: the next may build on its frames

    def _gateway(self):
        return GatewayConnection(self.base_url, local_token=self.settings.role == "host")

    def remote_health(self):
        return self._health

    def remote_error(self):
        health = self.remote_health()
        if not health:
            return OFFLINE
        if health["models"] == "ready":
            return ""
        return health.get("error") or LOADING

    def _update_health(self, data):
        if data.get("app") != "LocalDive" or data.get("models") not in ("unloaded", "loading", "ready", "error"):
            raise GatewayError(OFFLINE)
        if data.get("model") in self.settings.models:
            self.settings.model = data["model"]
        self._health = data

    def start_background(self):
        if not self.remote:
            self.start()
            return
        with self._lock:
            if self._monitor is not None and self._monitor.is_alive():
                return
            self._stopped = False
            self._monitor_stop.clear()
            self._monitor = threading.Thread(target=self._monitor_gateway, daemon=True, name="llm-keepalive")
            self._monitor.start()

    def _monitor_gateway(self):
        conn = self._gateway()
        keepalive_at = 0
        failures = connection_failures = 0
        try:
            while not self._monitor_stop.is_set():
                try:
                    now = time.monotonic()
                    if not self._health:
                        data = conn.request("/wake", body=b"", timeout=5)
                        keepalive_at = now + 60
                    elif now >= keepalive_at:
                        data = conn.request("/keepalive", body=b"", timeout=5)
                        keepalive_at = now + 60
                    else:
                        data = conn.request("/health", timeout=5)
                        if data.get("models") == "unloaded":
                            data = conn.request("/wake", body=b"", timeout=5)
                    self._update_health(data)
                    failures = connection_failures = 0
                except GatewayError as exc:
                    failures += 1
                    if isinstance(exc.__cause__, (ConnectionRefusedError, socket.gaierror)):
                        connection_failures += 1
                    else:
                        connection_failures = 0
                    if failures >= 3 or connection_failures >= 2:
                        self._health = {}
                self._monitor_stop.wait(2)
        finally:
            conn.close()

    def _remote_request(self, path, body, timeout):
        conn = self._gateway()
        try:
            return conn.request(path, body=json.dumps(body).encode("utf-8"), timeout=timeout)
        except GatewayError as exc:
            raise LLMError(str(exc)) from exc
        finally:
            conn.close()

    def picture(self, frame) -> dict:
        """A message part for a screenshot. Towards the gateway it is only a name; _remote_chat sends what is new."""
        if self.remote and self.settings.role == "client" and self._health.get("frames"):
            key = wire.frame_key(frame)
            self._frames[key] = frame
            self._frames.move_to_end(key)
            while len(self._frames) > SENT_IMAGES + 4:
                self._frames.popitem(last=False)
            url = IMAGE_REF + key
        else:
            url = wire.jpeg_url(frame, 85 if self.settings.role == "client" else 92)
        return {"type": "image_url", "image_url": {"url": url}}

    def _frames_chat(self, body, keys, timeout, cancel, read_stream, own_connection):
        sent = 0
        for attempt in range(2):
            packed = []
            for key in keys:
                if key in self._sent_images:
                    continue
                base = next((k for k in reversed(self._sent_images) if k in self._frames), None)
                packed.append(wire.pack_frame(key, self._frames[key], (base, self._frames[base]) if base else None))
                self._sent_images.append(key)
            encoded = wire.pack(body, packed)
            sent += len(encoded)
            try:
                data = self._persistent_chat(encoded, timeout, cancel, read_stream, wire.CONTENT_TYPE, own_connection)
            except LLMError as exc:
                self._sent_images = []  # what has arrived is not known: send everything the next time
                if attempt or not getattr(exc.__cause__, "missing_images", False):
                    raise
                continue
            self._sent_images = ([k for k in self._sent_images if k not in keys] + keys)[-SENT_IMAGES:]
            return data, sent

    def _remote_chat(self, body, timeout, cancel, read_stream, own_connection=False):
        keys = []

        def note(url):
            if url.startswith(IMAGE_REF) and url[len(IMAGE_REF):] not in keys:
                keys.append(url[len(IMAGE_REF):])
            return url

        map_images(body["messages"], note)
        if not keys:
            return self._url_chat(body, timeout, cancel, read_stream, own_connection)
        while not self._picture_lock.acquire(timeout=0.05):
            if self._stopped or cancel is not None and cancel.is_set():
                raise LLMError(OFFLINE)
        try:
            if self._health.get("frames"):
                return self._frames_chat(body, keys, timeout, cancel, read_stream, own_connection)
            # The gateway was replaced by an older one in the middle of a task.
            full = map_images(body["messages"], lambda url: wire.jpeg_url(self._frames[url[len(IMAGE_REF):]], 85)
                              if url.startswith(IMAGE_REF) else url)
            return self._url_chat({**body, "messages": full}, timeout, cancel, read_stream, own_connection)
        finally:
            self._picture_lock.release()

    def _url_chat(self, body, timeout, cancel, read_stream, own_connection):
        options = {"own_connection": True} if own_connection else {}
        """Each screenshot crosses the network once; later steps name it by its hash."""
        if not self._health.get("image_refs"):
            encoded = json.dumps(body).encode("utf-8")
            return self._persistent_chat(encoded, timeout, cancel, read_stream, **options), len(encoded)
        known, used = set(self._sent_images), []

        def shorten(url):
            if not url.startswith(IMAGE_DATA):
                return url
            used.append(key := image_key(url))
            return IMAGE_REF + key if key in known else url

        encoded = json.dumps({**body, "messages": map_images(body["messages"], shorten)}).encode("utf-8")
        sent = len(encoded)
        try:
            data = self._persistent_chat(encoded, timeout, cancel, read_stream, **options)
        except LLMError as exc:
            if not getattr(exc.__cause__, "missing_images", False):
                raise
            # The gateway restarted or unloaded: it needs the pictures again.
            self._sent_images = []
            encoded = json.dumps(body).encode("utf-8")
            sent += len(encoded)
            data = self._persistent_chat(encoded, timeout, cancel, read_stream, **options)
        self._sent_images = ([key for key in self._sent_images if key not in used]
                             + list(dict.fromkeys(used)))[-SENT_IMAGES:]
        return data, sent

    def _persistent_chat(self, body, timeout, cancel, read_stream=None, content_type="application/json",
                         own_connection=False):
        cancel = cancel if cancel is not None else threading.Event()
        if own_connection:  # beside the main conversation
            conn = self._gateway()
            try:
                return conn.request("/v1/chat/completions", body=body, content_type=content_type, timeout=timeout,
                                    cancel=cancel)
            except GatewayError as exc:
                raise LLMError(str(exc)) from exc
            finally:
                conn.close()
        with self._chat_condition:
            while self._chat_cancel is not None and not self._chat_cancel.is_set():
                if cancel.is_set() or self._stopped:
                    raise LLMError(OFFLINE)
                self._chat_condition.wait(0.05)
            if cancel.is_set() or self._stopped:
                raise LLMError(OFFLINE)
            if self._chat_cancel is not None:
                # The old caller owns its socket until its cancellation unwinds.
                self._chat_gateway = self._gateway()
            conn = self._chat_gateway
            self._chat_cancel = cancel
        try:
            options = {"read_stream": read_stream} if read_stream is not None else {}
            if content_type != "application/json":
                options["content_type"] = content_type
            return conn.request("/v1/chat/completions", body=body, timeout=timeout, cancel=cancel, **options)
        except GatewayError as exc:
            raise LLMError(str(exc)) from exc
        finally:
            with self._chat_condition:
                if cancel.is_set():
                    conn.close()
                if self._chat_cancel is cancel:
                    self._chat_cancel = None
                self._chat_condition.notify_all()

    # ---- process management
    def _build_command(self) -> list[str]:
        if self._command is not None:
            return list(self._command)
        m = self.settings.current
        return [str(self.server_exe), "-m", str(m.gguf), "--mmproj", str(m.mmproj), "-ngl", "99", "-fa", "on",
                "-c", str(m.ctx), "--parallel", "2", "--kv-unified", "--jinja",
                "--host", "127.0.0.1", "--port", str(self.settings.llm_port)]

    def _spawn(self) -> None:
        if self.log_output:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
        if self._log:
            try: self._log.close()
            except Exception: pass
        self._log = open(self.log_path, "ab") if self.log_output else None
        self.proc = subprocess.Popen(self._build_command(), stdout=self._log or subprocess.DEVNULL, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)

    def _healthy(self) -> bool:
        try:
            with urllib.request.urlopen(self.base_url + "/health", timeout=2) as r:
                return r.status == 200
        except Exception:
            return False

    def _wait_ready(self) -> None:
        deadline = time.time() + self.start_timeout
        while time.time() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                raise LLMError("Model başlatılamadı (süreç kapandı)")
            if self._healthy():
                return
            time.sleep(0.25)
        raise LLMError("Model zamanında hazır olmadı")

    def start(self) -> None:
        if self.remote:
            self.start_background()
            deadline = time.monotonic() + self.start_timeout
            while time.monotonic() < deadline:
                error = self.remote_error()
                if not error:
                    return
                if self._health.get("models") == "error":
                    raise LLMError(error)
                self._monitor_stop.wait(0.25)
            raise LLMError(self.remote_error() or LOADING)
        with self._lock:
            self._stopped = False
            if self.external:
                self._wait_ready()
                return
            if self.proc is not None and self.proc.poll() is None and self._healthy():
                return
            self._kill()
            self._spawn()
            self._wait_ready()

    def _alive(self) -> bool:
        if self.remote:
            return not self.remote_error()
        if self.external:
            return self._healthy()
        return self.proc is not None and self.proc.poll() is None

    def ensure_alive(self) -> bool:
        """True if the server is running; if the process died, restart it (blocking) and return success."""
        with self._lock:
            if self._alive():
                return True
            if self.external or self._stopped:
                return False
            try:
                self._kill()
                self._spawn()
                self._wait_ready()
                return True
            except LLMError:
                return False

    def _restart_in_background(self) -> None:
        if self.external or self._stopped or self._restarting:
            return
        self._restarting = True

        def run():
            try:
                self.ensure_alive()
            finally:
                self._restarting = False
        threading.Thread(target=run, daemon=True, name="llm-restart").start()

    def _kill(self) -> None:
        p, self.proc = self.proc, None
        if p is not None and p.poll() is None:
            p.kill()
            try: p.wait(10)
            except Exception: pass

    def stop(self) -> None:
        self._stopped = True
        with self._chat_condition:
            if self._chat_cancel is not None:
                self._chat_cancel.set()
            elif self._chat_gateway is not None:
                self._chat_gateway.close()
            self._chat_condition.notify_all()
        self._monitor_stop.set()
        if self._monitor is not None:
            self._monitor.join(timeout=6)
        with self._lock:
            self._kill()
            if self._log:
                try: self._log.close()
                except Exception: pass
                self._log = None

    def switch_model(self, name: str) -> None:
        if name not in self.settings.models:
            raise LLMError(f"Bilinmeyen model: {name}")
        if self.remote:
            self._update_health(self._remote_request("/model", {"name": name}, 4))
            return
        with self._lock:
            self.settings.model = name
            if self.external:
                return
            self._kill()
            self._spawn()
            self._wait_ready()

    # ---- inference
    def chat(self, messages: list[dict], schema: dict | None = None, max_tokens: int = 256,
             timeout: float = 120, temperature: float = 0.0,
             *, cancel: threading.Event | None = None, thinking: bool | None = False, thinking_budget: int | None = None,
             on_text=None, own_connection=False) -> tuple[str, dict]:
        if not self.external and (self._restarting or not self._alive()):
            self._restart_in_background()
            raise LLMError(RESTARTING)
        body = {"messages": messages, "temperature": temperature, "max_tokens": max_tokens,
                "cache_prompt": True, "reasoning_format": "none"}
        if thinking is not None:
            body["chat_template_kwargs"] = {"enable_thinking": thinking}
        if thinking_budget is not None:
            body["thinking_budget_tokens"] = thinking_budget
        if schema is not None:
            body["response_format"] = {"type": "json_object", "schema": schema}
        read_stream = first_s = None
        if on_text is not None:
            body.update(stream=True, stream_options={"include_usage": True})

            def timed(text):
                nonlocal first_s
                if first_s is None:
                    first_s = time.perf_counter() - t
                on_text(text)

            def read_stream(response, stream_cancel):
                return _read_chat_stream(response, timed, stream_cancel)

        sent = None
        t = time.perf_counter()
        try:
            if self.remote:
                if error := self.remote_error():
                    raise LLMError(error)
                data, sent = self._remote_chat(body, timeout, cancel, read_stream, own_connection)
            elif read_stream is not None:
                data = self._persistent_chat(json.dumps(body).encode("utf-8"), timeout, cancel, read_stream)
            elif cancel is not None:
                conn = GatewayConnection(self.base_url)
                try:
                    data = conn.request("/v1/chat/completions", body=json.dumps(body).encode("utf-8"),
                                        timeout=timeout, cancel=cancel)
                except GatewayError as exc:
                    raise LLMError(str(exc)) from exc
                finally:
                    conn.close()
            else:
                req = urllib.request.Request(self.base_url + "/v1/chat/completions", json.dumps(body).encode("utf-8"),
                                             {"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    data = json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise LLMError(f"Model hatası ({e.code})") from e
        except (urllib.error.URLError, ConnectionError, OSError, TimeoutError) as e:
            if not self.external and not self._alive():
                self._restart_in_background()
                raise LLMError(RESTARTING) from e
            raise LLMError("Modele ulaşılamadı") from e
        except ValueError as e:
            raise LLMError("Model geçersiz yanıt verdi") from e
        try:
            message = data["choices"][0]["message"]
            content = _chat_content(message)
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError("Model geçersiz yanıt verdi") from e
        timings = dict(data.get("timings") or {})
        timings["wall_ms"] = (time.perf_counter() - t) * 1000
        if sent is not None:
            timings["sent_kb"] = round(sent / 1024)
        if first_s is not None:
            timings["first_s"] = round(first_s, 2)
        if "usage" in data:
            timings["usage"] = data["usage"]
        return content, timings
