"""SQLite history for runs, lesson experiments and recurring action sequences."""
from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import asdict, dataclass
from fractions import Fraction
from itertools import groupby
from pathlib import Path

from localdive.agent.types import Action, RunResult
from localdive.config import ROOT


@dataclass
class Lesson:
    id: int
    text: str
    scope: dict
    status: str
    version: int
    wins: int
    losses: int
    mean_steps: float


@dataclass
class Recipe:
    id: int
    subgoal: str
    actions: list[Action]
    wins: int
    failures: int
    enabled: bool


class Store:
    def __init__(self, path=ROOT / "data/localdive.db"):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self._selection = threading.local()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS runs(
                id INTEGER PRIMARY KEY, command TEXT, ok INT, steps INT, result TEXT);
            CREATE TABLE IF NOT EXISTS lessons(
                id INTEGER PRIMARY KEY, text TEXT, scope TEXT, status TEXT,
                version INT DEFAULT 1, wins INT DEFAULT 0, losses INT DEFAULT 0,
                mean_steps REAL DEFAULT 0, enabled INT DEFAULT 1, source_run INT,
                previous_version INT);
            CREATE TABLE IF NOT EXISTS outcomes(
                lesson INT, run INT, ok INT, steps INT, included INT DEFAULT 1,
                randomized INT DEFAULT 0);
            CREATE TABLE IF NOT EXISTS recipes(
                id INTEGER PRIMARY KEY, subgoal TEXT, actions TEXT, wins INT,
                failures INT, enabled INT);
            CREATE UNIQUE INDEX IF NOT EXISTS recipe_sequence ON recipes(subgoal, actions);
        """)
        with self.db:
            for table, column, definition in (
                ("runs", "result", "TEXT"),
                ("lessons", "source_run", "INT"),
                ("lessons", "previous_version", "INT"),
                ("outcomes", "included", "INT DEFAULT 1"),
                ("outcomes", "randomized", "INT DEFAULT 0"),
            ):
                if column not in {r["name"] for r in self.db.execute(f"PRAGMA table_info({table})")}:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            self.db.execute("""
                DELETE FROM outcomes WHERE rowid NOT IN (
                    SELECT max(rowid) FROM outcomes GROUP BY lesson, run)
            """)
            self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS outcome_run ON outcomes(lesson, run)")

    def close(self) -> None:
        self.db.close()

    def record_selection(self, assignment: dict[int, bool]) -> None:
        """Associate the latest selection with the next recorded run."""
        self._selection.assignment = assignment.copy()

    def record_run(self, command: str, result: RunResult) -> int:
        assignment = getattr(self._selection, "assignment", {})
        with self.db:
            cursor = self.db.execute(
                "INSERT INTO runs(command, ok, steps, result) VALUES (?, ?, ?, ?)",
                (command, result.ok, len(result.steps), json.dumps(asdict(result), ensure_ascii=False)),
            )
            run_id = cursor.lastrowid
            self._record_assignments(assignment, run_id, result.ok, len(result.steps), randomized=True)
            self._learn_recipes(command, result)
            if assignment:
                self._update_statuses()
        self._selection.assignment = {}
        return run_id

    def add_lesson(self, text: str, scope: dict, source_run: int) -> int:
        with self.db:
            cursor = self.db.execute(
                "INSERT INTO lessons(text, scope, status, source_run) VALUES (?, ?, 'deneme', ?)",
                (text, json.dumps(scope, ensure_ascii=False), source_run),
            )
            return cursor.lastrowid

    def revise_lesson(self, id: int, text: str, source_run: int) -> int | None:
        """Start one new trial for a retired lesson, preserving its history."""
        with self.db:
            cursor = self.db.execute("""
                INSERT INTO lessons(text, scope, status, version, source_run, previous_version)
                SELECT ?, scope, 'deneme', version + 1, ?, id FROM lessons
                WHERE id = ? AND status = 'emekli' AND version = 1
                  AND NOT EXISTS (SELECT 1 FROM lessons WHERE previous_version = ?)
            """, (text, source_run, id, id))
            return cursor.lastrowid if cursor.rowcount else None

    @staticmethod
    def _lesson(row: sqlite3.Row) -> Lesson:
        return Lesson(row["id"], row["text"], json.loads(row["scope"]), row["status"],
                      row["version"], row["wins"], row["losses"], row["mean_steps"])

    def lessons_for(self, app: str, site: str | None = None, limit: int | None = 5) -> list[Lesson]:
        rows = self.db.execute("""
            SELECT * FROM lessons WHERE enabled = 1 AND status != 'emekli'
            ORDER BY CASE status WHEN 'aktif' THEN 0 ELSE 1 END, id
        """)
        matches = []
        for row in rows:
            lesson = self._lesson(row)
            if lesson.scope.get("app") == app and lesson.scope.get("site") in (None, site):
                matches.append(lesson)
        return matches[:limit]

    def list_lessons(self) -> list[Lesson]:
        return [self._lesson(row) for row in self.db.execute("SELECT * FROM lessons ORDER BY id")]

    def set_enabled(self, id: int, enabled: bool) -> None:
        with self.db:
            self.db.execute("UPDATE lessons SET enabled = ? WHERE id = ?", (enabled, id))

    def _record_assignments(self, assignment, run_id, ok, steps, randomized=False) -> None:
        self.db.executemany("""
            INSERT INTO outcomes(lesson, run, ok, steps, included, randomized) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(lesson, run) DO UPDATE
            SET ok = excluded.ok, steps = excluded.steps, included = excluded.included
        """, [(id, run_id, ok, steps, included, randomized) for id, included in assignment.items()])

    def record_outcome(self, lesson_ids, run_id, ok, steps) -> None:
        with self.db:
            self._record_assignments(dict.fromkeys(lesson_ids, True), run_id, ok, steps)
            self._update_statuses()

    def update_statuses(self) -> None:
        with self.db:
            self._update_statuses()

    def _update_statuses(self) -> None:
        for lesson in self.db.execute("SELECT * FROM lessons").fetchall():
            outcomes = self.db.execute("""
                SELECT o.*, r.command FROM outcomes AS o JOIN runs AS r ON r.id = o.run
                WHERE o.lesson = ?
            """, (lesson["id"],)).fetchall()
            exposed = [row for row in outcomes if row["included"]]
            controls = [row for row in outcomes if not row["included"]]
            if exposed and not any(row["randomized"] for row in outcomes):
                # Direct callers that didn't use choose can compare repeated runs of the same command.
                commands = {row["command"] for row in exposed}
                controls = [row for row in self.db.execute("""
                    SELECT ok, steps, command FROM runs AS r
                    WHERE r.id > coalesce(?, 0) AND NOT EXISTS (
                        SELECT 1 FROM outcomes WHERE lesson = ? AND run = r.id)
                """, (lesson["source_run"], lesson["id"])) if row["command"] in commands]
            status = lesson["status"]
            wins = sum(row["ok"] for row in exposed)
            count = len(exposed)
            mean = Fraction(sum(row["steps"] for row in exposed), count) if count else Fraction(0)
            if status != "emekli" and count >= 4 and len(controls) >= 4:
                rate = Fraction(wins, count)
                base_rate = Fraction(sum(row["ok"] for row in controls), len(controls))
                base_mean = Fraction(sum(row["steps"] for row in controls), len(controls))
                if rate < base_rate - Fraction("0.15") or mean > base_mean * Fraction("1.3"):
                    status = "emekli"
                elif rate >= base_rate and mean <= base_mean * Fraction("1.1"):
                    status = "aktif"
            self.db.execute("""
                UPDATE lessons SET status = ?, wins = ?, losses = ?, mean_steps = ? WHERE id = ?
            """, (status, wins, count - wins, float(mean), lesson["id"]))

    def _learn_recipes(self, command: str, result: RunResult) -> None:
        seen = set()
        groups = [(index, list(group)) for index, group in groupby(result.steps, key=lambda step: step.subgoal)]
        for position, (index, steps) in enumerate(groups):
            if any(step.status not in {"executed", "confirmed"} or step.action is None for step in steps):
                continue
            terminal = steps[-1].action.kind
            succeeded = terminal == "done" or (terminal != "fail" and result.ok)
            if not succeeded and terminal != "fail" and position + 1 < len(groups):
                # Agent advances the subgoal index just before recording its "done" action.
                next_index, next_steps = groups[position + 1]
                boundary = next_steps[0].action
                succeeded = next_index == index + 1 and boundary is not None and boundary.kind == "done"
            actions = [asdict(step.action) for step in steps
                       if step.action.kind not in {"done", "fail", "note"}]
            if len(actions) < 2:
                continue
            for action in actions:
                action.pop("thought")
                # Preserve the identity of recipes saved before Pilot added these fields.
                for field, default in (("end", None), ("amount", 0), ("repeat", 1)):
                    if action[field] == default:
                        del action[field]
            subgoal = result.plan[index] if 0 <= index < len(result.plan) else command
            key = (subgoal, json.dumps(actions, ensure_ascii=False, sort_keys=True))
            if key in seen:
                continue
            seen.add(key)
            if succeeded:
                self.db.execute("""
                    INSERT INTO recipes(subgoal, actions, wins, failures, enabled) VALUES (?, ?, 1, 0, 1)
                    ON CONFLICT(subgoal, actions) DO UPDATE SET wins = wins + 1, failures = 0
                    WHERE enabled = 1
                """, key)
            else:
                self.db.execute("""
                    UPDATE recipes SET failures = failures + 1, enabled = failures = 0
                    WHERE subgoal = ? AND actions = ? AND wins >= 3 AND enabled = 1
                """, key)

    def recipes_for(self, subgoal: str) -> list[Recipe]:
        return [Recipe(row["id"], row["subgoal"], [Action(**a) for a in json.loads(row["actions"])],
                       row["wins"], row["failures"], bool(row["enabled"]))
                for row in self.db.execute("""
                    SELECT * FROM recipes WHERE subgoal = ? AND wins >= 3 AND enabled = 1
                    ORDER BY wins DESC, id
                """, (subgoal,))]

    def record_recipe_outcome(self, id: int, ok: bool) -> None:
        """Report whether an application of an existing recipe succeeded."""
        with self.db:
            self.db.execute("""
                UPDATE recipes SET failures = CASE WHEN ? THEN 0 ELSE failures + 1 END,
                    enabled = CASE WHEN ? OR failures = 0 THEN 1 ELSE 0 END
                WHERE id = ? AND wins >= 3 AND enabled = 1
            """, (ok, ok, id))

