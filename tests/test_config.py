from localdive.config import load_settings, save_settings


def test_defaults(tmp_path):
    s = load_settings(tmp_path / "none.json")
    assert s.model == "qwen3-vl-8b"
    assert (s.llm_port, s.ws_port) == (8090, 8765)
    assert s.current.gguf.name == "Qwen3VL-8B-Instruct-Q4_K_M.gguf"
    assert s.current.mmproj.name == "mmproj-Qwen3VL-8B-Instruct-F16.gguf"
    assert s.models["gui-owl-1.5-4b"].gguf.name == "GUI-Owl-1.5-4B-Instruct.Q4_K_M.gguf"


def test_roundtrip_change_model(tmp_path):
    p = tmp_path / "settings.json"
    s = load_settings(p)
    s.model = "gui-owl-1.5-4b"
    save_settings(s, p)
    s2 = load_settings(p)
    assert s2.model == "gui-owl-1.5-4b"
    assert s2.current.gguf == s.current.gguf
    assert s2.languages == ("tr", "en")
