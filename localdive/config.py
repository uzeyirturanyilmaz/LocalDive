"""Settings for LocalDive (config/settings.json)."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = ROOT / "config" / "settings.json"


@dataclass
class ModelSpec:
    gguf: Path
    mmproj: Path
    profile: str


@dataclass
class Settings:
    model: str = "qwen3-vl-8b"
    models: dict[str, ModelSpec] = field(default_factory=dict)
    llm_port: int = 8090
    ws_port: int = 8765
    ctx: int = 16384
    confirm_timeout_s: int = 8
    idle_hide_s: int = 10
    auto_mini_s: int = 4
    max_steps: int = 40
    languages: tuple[str, ...] = ("tr", "en")
    role: str = "local"
    server_url: str = ""
    server_port: int = 8770

    @property
    def current(self) -> ModelSpec:
        return self.models[self.model]


def _default_models() -> dict[str, ModelSpec]:
    m = ROOT / "models"
    return {
        "qwen3-vl-8b": ModelSpec(m / "qwen3-vl-8b" / "Qwen3VL-8B-Instruct-Q4_K_M.gguf",
                                 m / "qwen3-vl-8b" / "mmproj-Qwen3VL-8B-Instruct-F16.gguf", "qwen3_rel1000"),
        "gui-owl-1.5-4b": ModelSpec(m / "gui-owl-1.5-4b" / "GUI-Owl-1.5-4B-Instruct.Q4_K_M.gguf",
                                    m / "gui-owl-1.5-4b" / "GUI-Owl-1.5-4B-Instruct.mmproj-f16.gguf", "qwen3_rel1000"),
    }


def load_settings(path: Path | None = None) -> Settings:
    path = path or DEFAULT_PATH
    s = Settings(models=_default_models())
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8"))
        for k, v in raw.items():
            if k == "models":
                s.models = {n: ModelSpec(ROOT / d["gguf"], ROOT / d["mmproj"], d["profile"]) for n, d in v.items()}
            elif k == "languages":
                s.languages = tuple(v)
            elif hasattr(s, k):
                setattr(s, k, v)
    return s


def save_settings(s: Settings, path: Path | None = None) -> None:
    path = path or DEFAULT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    d = asdict(s)
    d["models"] = {n: {"gguf": _rel(m.gguf), "mmproj": _rel(m.mmproj), "profile": m.profile} for n, m in s.models.items()}
    d["languages"] = list(s.languages)
    path.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def _rel(p: Path) -> str:
    try:
        return Path(p).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(p)
