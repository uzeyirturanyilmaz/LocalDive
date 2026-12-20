import socket
import sys
import time
from pathlib import Path

import pytest

from localdive.config import ROOT, load_settings
from localdive.llm import LLM, LLMError

FAKE = Path(__file__).parent / "fake_llama_server.py"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def llm(tmp_path):
    s = load_settings()
    s.llm_port = free_port()
    m = LLM(s, command=[sys.executable, str(FAKE), "--port", str(s.llm_port)],
            log_path=tmp_path / "llama.log", start_timeout=20)
    yield m
    m.stop()


def test_start_and_chat_with_fake_server(llm):
    llm.start()
    text, timings = llm.chat([{"role": "user", "content": "ping"}], schema={"type": "object"})
    assert text == "pong"
    assert timings["predicted_ms"] == 12.5 and timings["wall_ms"] > 0


def test_restart_after_crash(llm):
    llm.start()
    old = llm.proc.pid
    llm.proc.kill()
    llm.proc.wait()
    with pytest.raises(LLMError) as e:
        llm.chat([{"role": "user", "content": "x"}], timeout=5)
    assert e.value.message == "Model yeniden başlatılıyor"
    deadline = time.time() + 20
    while time.time() < deadline and not (llm._alive() and llm._healthy()):
        time.sleep(0.2)
    assert llm.ensure_alive()
    assert llm.proc.pid != old
    assert llm.chat([{"role": "user", "content": "x"}])[0] == "pong"


def test_ensure_alive_restarts(llm):
    llm.start()
    old = llm.proc.pid
    llm.proc.kill()
    llm.proc.wait()
    assert llm.ensure_alive()
    assert llm.proc.pid != old


def test_stop_kills_process(llm):
    llm.start()
    p = llm.proc
    llm.stop()
    assert p.poll() is not None
    assert not llm._healthy()


def test_base_url_external(llm):
    llm.start()
    ext = LLM(llm.settings, base_url=llm.base_url)
    ext.start()
    assert ext.chat([{"role": "user", "content": "x"}])[0] == "pong"
    ext.stop()
    assert llm._healthy()


@pytest.mark.gpu
def test_real_server_text_prompt():
    s = load_settings()
    m = LLM(s)
    t = time.perf_counter()
    try:
        m.start()
        print(f"\nserver start: {time.perf_counter() - t:.1f}s")
        text, tm = m.chat([{"role": "user", "content": "Say hello in one short sentence."}], max_tokens=32)
        print("reply:", text, tm.get("wall_ms"))
        assert text.strip()
    finally:
        m.stop()
