"""Persistent llama-server manager (one resident process, addressed by base URL)."""
from __future__ import annotations

import json
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from .config import ROOT, Settings

DEFAULT_EXE = ROOT / "tools" / "llama.cpp" / "llama-server.exe"
RESTARTING = "Model yeniden başlatılıyor"
CREATE_NO_WINDOW = 0x08000000


class LLMError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class LLM:
    def __init__(self, settings: Settings, server_exe: Path | None = None, base_url: str | None = None,
                 command: list[str] | None = None, log_path: Path | None = None, start_timeout: float = 300):
        """base_url given -> remote/external server, no process is managed.
        command overrides the server command line (tests)."""
        self.settings = settings
        self.server_exe = Path(server_exe) if server_exe else DEFAULT_EXE
        self.external = base_url is not None
        self.base_url = (base_url or f"http://127.0.0.1:{settings.llm_port}").rstrip("/")
        self._command = command
        self.log_path = log_path or ROOT / "logs" / "llama-server.log"
        self.start_timeout = start_timeout
        self.proc: subprocess.Popen | None = None
        self._log = None
        self._lock = threading.RLock()
        self._restarting = False
        self._stopped = False

    # ---- process management
    def _build_command(self) -> list[str]:
        if self._command is not None:
            return list(self._command)
        m = self.settings.current
        return [str(self.server_exe), "-m", str(m.gguf), "--mmproj", str(m.mmproj), "-ngl", "99", "-fa", "on",
                "-c", str(self.settings.ctx), "--jinja", "--host", "127.0.0.1", "--port", str(self.settings.llm_port)]

    def _spawn(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        if self._log:
            try: self._log.close()
            except Exception: pass
        self._log = open(self.log_path, "ab")
        self.proc = subprocess.Popen(self._build_command(), stdout=self._log, stderr=subprocess.STDOUT,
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
        with self._lock:
            self._kill()
            if self._log:
                try: self._log.close()
                except Exception: pass
                self._log = None

    def switch_model(self, name: str) -> None:
        if name not in self.settings.models:
            raise LLMError(f"Bilinmeyen model: {name}")
        with self._lock:
            self.settings.model = name
            if self.external:
                return
            self._kill()
            self._spawn()
            self._wait_ready()

    # ---- inference
    def chat(self, messages: list[dict], schema: dict | None = None, max_tokens: int = 256,
             timeout: float = 120, temperature: float = 0.0) -> tuple[str, dict]:
        if not self.external and (self._restarting or not self._alive()):
            self._restart_in_background()
            raise LLMError(RESTARTING)
        body = {"messages": messages, "temperature": temperature, "max_tokens": max_tokens, "cache_prompt": True}
        if schema is not None:
            body["response_format"] = {"type": "json_object", "schema": schema}
        req = urllib.request.Request(self.base_url + "/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        t = time.perf_counter()
        try:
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
            content = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError("Model geçersiz yanıt verdi") from e
        timings = dict(data.get("timings") or {})
        timings["wall_ms"] = (time.perf_counter() - t) * 1000
        if "usage" in data:
            timings["usage"] = data["usage"]
        return content, timings
