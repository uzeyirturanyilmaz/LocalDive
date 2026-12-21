"""Shared data types for the agent, the service and the learning store."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Action:
    kind: str  # click | double_click | right_click | type | hotkey | scroll | wait | done | fail
    x: int | None = None
    y: int | None = None
    text: str = ""
    keys: list[str] = field(default_factory=list)
    direction: str = ""
    target: str = ""
    thought: str = ""
    element: int | None = None  # id from the UI Automation element list, instead of x/y
    end: tuple[int, int] | None = None
    amount: int = 0
    repeat: int = 1


@dataclass
class StepRecord:
    index: int
    raw: str
    action: Action | None
    status: str  # executed | blocked | confirmed | declined | dry-run
    reason: str
    latency_ms: float
    screen_changed: bool | None
    subgoal: int


@dataclass
class RunResult:
    ok: bool
    reason: str
    command: str
    steps: list[StepRecord]
    plan: list[str]
    total_s: float
