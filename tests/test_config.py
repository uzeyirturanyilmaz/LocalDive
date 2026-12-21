import json

from localdive.config import load_settings, save_settings


def test_defaults(tmp_path):
    s = load_settings(tmp_path / "none.json")
    assert s.model == "ui-venus-2-9b" and s.engine == "pilot" and s.max_steps == 120
    assert (s.llm_port, s.ws_port) == (8090, 8765)
    assert s.current.gguf.name == "UI-Venus-2-9B-Q4_K_M.gguf"
    assert s.current.mmproj.name == "mmproj-UI-Venus-2-9B-f16.gguf"
    assert s.current.ctx == 32768 and s.current.profile == "venus"
    assert s.models["qwen3-vl-8b"].ctx == 16384


def test_roundtrip_change_model(tmp_path):
    p = tmp_path / "settings.json"
    s = load_settings(p)
    s.model = "qwen3-vl-8b"
    save_settings(s, p)
    s2 = load_settings(p)
    assert s2.model == "qwen3-vl-8b"
    assert s2.current.gguf == s.current.gguf
    assert s2.languages == ("tr", "en")
    assert s2.models["ui-venus-2-9b"].ctx == 32768


def test_legacy_model_selection_and_map_migrate(tmp_path):
    p = tmp_path / "settings.json"
    raw = {"model": "qwen3-vl-8b", "max_steps": 40, "models": {
        "qwen3-vl-8b": {"gguf": "custom.gguf", "mmproj": "projector.gguf", "profile": "qwen3_rel1000"},
        "gui-owl-1.5-4b": {"gguf": "old.gguf", "mmproj": "old-proj.gguf", "profile": "qwen3_rel1000"},
    }}
    p.write_text(json.dumps(raw), encoding="utf-8")
    migrated = load_settings(p)
    assert (migrated.model, migrated.engine, migrated.max_steps) == ("ui-venus-2-9b", "pilot", 120)
    assert json.loads(p.read_text(encoding="utf-8"))["engine"] == "pilot"
    assert set(migrated.models) == {"ui-venus-2-9b", "qwen3-vl-8b"}
    assert migrated.models["qwen3-vl-8b"].gguf.name == "custom.gguf"
    p.write_text(json.dumps(raw | {"engine": "classic"}), encoding="utf-8")
    classic = load_settings(p)
    assert (classic.model, classic.engine, classic.max_steps) == ("qwen3-vl-8b", "classic", 40)
