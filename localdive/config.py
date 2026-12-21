"""Settings for LocalDive (config/settings.json)."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = ROOT / "config" / "settings.json"
DEFAULT_MODEL = "ui-venus-2-9b"


@dataclass
class ModelSpec:
    gguf: Path
    mmproj: Path
    profile: str
    ctx: int = 16384


@dataclass
class Settings:
    model: str = DEFAULT_MODEL
    models: dict[str, ModelSpec] = field(default_factory=lambda: _default_models())
    llm_port: int = 8090
    ws_port: int = 8765
    ctx: int = 16384
    confirm_timeout_s: int = 8
    idle_hide_s: int = 10
    auto_mini_s: int = 4
    max_steps: int = 120
    languages: tuple[str, ...] = ("tr", "en")
    role: str = "local"
    server_url: str = ""
    server_port: int = 8770
    engine: str = "pilot"
    blocked_apps: tuple[str, ...] = ()  # processes the agent must never click or type into, e.g. "notepad.exe"

    @property
    def current(self) -> ModelSpec:
        return self.models[self.model]


def _default_models() -> dict[str, ModelSpec]:
    m = ROOT / "models"
    return {
        DEFAULT_MODEL: ModelSpec(m / DEFAULT_MODEL / "UI-Venus-2-9B-Q4_K_M.gguf",
                                 m / DEFAULT_MODEL / "mmproj-UI-Venus-2-9B-f16.gguf", "venus", 32768),
        "qwen3-vl-8b": ModelSpec(m / "qwen3-vl-8b" / "Qwen3VL-8B-Instruct-Q4_K_M.gguf",
                                 m / "qwen3-vl-8b" / "mmproj-Qwen3VL-8B-Instruct-F16.gguf", "qwen3_rel1000"),
    }


def load_settings(path: Path | None = None) -> Settings:
    path = path or DEFAULT_PATH
    s = Settings()
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8"))
        for k, v in raw.items():
            if k == "models":
                s.models.update({
                    n: ModelSpec(ROOT / d["gguf"], ROOT / d["mmproj"], d["profile"],
                                 d.get("ctx", s.models[n].ctx if n in s.models else 16384))
                    for n, d in v.items() if n != "gui-owl-1.5-4b"
                })
            elif k == "languages":
                s.languages = tuple(v)
            elif hasattr(s, k):
                setattr(s, k, v)
        if s.engine == "classic" and "model" not in raw:
            s.model = "qwen3-vl-8b"
        migrate = "engine" not in raw and s.model == "qwen3-vl-8b"
        if migrate or s.model == "gui-owl-1.5-4b":
            s.model = "qwen3-vl-8b" if s.engine == "classic" else DEFAULT_MODEL
        if s.engine == "classic" and "max_steps" not in raw:
            s.max_steps = 40
        elif "engine" not in raw and raw.get("max_steps") == 40:
            s.max_steps = 120
        if migrate:
            updated = {**raw, "engine": s.engine, "model": s.model, "max_steps": s.max_steps}
            try:
                _write_json(path, updated)
            except PermissionError:
                # A read-only settings file can still select the new defaults for this process.
                pass
    return s


def save_settings(s: Settings, path: Path | None = None) -> None:
    path = path or DEFAULT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    d = asdict(s)
    d["models"] = {
        n: {"gguf": _rel(m.gguf), "mmproj": _rel(m.mmproj), "profile": m.profile, "ctx": m.ctx}
        for n, m in s.models.items()
    }
    d["languages"] = list(s.languages)
    _write_json(path, d)


def _write_json(path: Path, value: dict) -> None:
    pending = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        pending.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def _rel(p: Path) -> str:
    try:
        return Path(p).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(p)
