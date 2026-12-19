"""The tester's own database: plain SQLite under the run's output folder (ADR 0012, point 9).

It never opens the app's production database: a path named `geeg-harness.db`, or anything under
`%LOCALAPPDATA%\\app.geeg.harness`, is refused before `sqlite3.connect` is called.

What the simulated laptop core stores during a scenario run goes here: the tasks' final state,
the artifact store, artifact links, the audit log, the workers' ledger entries as the laptop
received them, each device's own ledger (the ground truth), side-effect calls, approvals, and
afterwards the check results. Every row carries `run_id`, `scenario_id` and `seed`. Tier 2
reads the rows of one scenario run back as plain dicts with `facts()`.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

PRODUCTION_NAME = "geeg-harness.db"
PRODUCTION_FOLDER = "app.geeg.harness"

TABLES: dict[str, tuple[str, ...]] = {
    "tasks": ("task_id", "key", "state", "attempt", "tries", "error_code", "idempotent", "parent_task_id"),
    "artifacts": ("sha256", "size_bytes", "content_sha256", "stored_t", "task_id", "name"),
    "artifact_links": ("task_id", "attempt", "sha256", "name", "size_bytes"),
    "audit": ("seq", "t", "actor", "action", "subject", "detail"),
    "ledger_received": ("device_id", "seq", "task_id", "attempt", "action", "target", "ok", "at"),
    "device_ledger": ("device_id", "seq", "task_id", "attempt", "action", "target", "ok", "at", "connected_at_end"),
    "side_effects": ("task_id", "attempt", "step", "device_id", "t", "approval_id", "grant"),
    "approvals": ("approval_id", "task_id", "attempt", "tool", "state", "answered_by", "created_t", "expires_t", "resolved_t"),
    "checks": ("name", "tier", "passed", "detail"),
}

KEY_COLUMNS = ("run_id", "scenario_id", "seed")


class ProductionDatabaseRefused(RuntimeError):
    pass


def is_production_path(path: str | Path) -> bool:
    """True for the app's database name anywhere, and for anything under its data folder."""
    text = str(path)
    if text == ":memory:":
        return False
    candidate = Path(text)
    if candidate.name.lower() == PRODUCTION_NAME:
        return True
    parts = [part.lower() for part in candidate.resolve().parts]
    if PRODUCTION_FOLDER in parts:
        return True
    local = os.environ.get("LOCALAPPDATA")
    if local:
        folder = (Path(local) / "app.geeg.harness").resolve()
        try:
            candidate.resolve().relative_to(folder)
            return True
        except ValueError:
            pass
    return False


class Store:
    """The tester's SQLite database."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        if is_production_path(path):
            raise ProductionDatabaseRefused(f"the tester never opens the app's database ({path})")
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        self._db = sqlite3.connect(self.path)
        for table, columns in TABLES.items():
            names = ", ".join(KEY_COLUMNS + columns)
            self._db.execute(f"CREATE TABLE IF NOT EXISTS {table} ({names})")
        self._db.commit()

    def insert(self, table: str, key: tuple[str, str, int], rows: list[dict[str, Any]]) -> None:
        columns = TABLES[table]
        if not rows:
            return
        placeholders = ", ".join("?" for _ in KEY_COLUMNS + columns)
        values = [
            tuple(key) + tuple(_cell(row.get(column)) for column in columns)
            for row in rows
        ]
        self._db.executemany(f"INSERT INTO {table} VALUES ({placeholders})", values)

    def replace_run(self, key: tuple[str, str, int], tables: dict[str, list[dict[str, Any]]]) -> None:
        """Writes the rows of one scenario run, replacing any earlier rows with the same key."""
        with self._db:
            for table in TABLES:
                self._db.execute(
                    f"DELETE FROM {table} WHERE run_id = ? AND scenario_id = ? AND seed = ?", key
                )
            for table, rows in tables.items():
                self.insert(table, key, rows)

    def facts(self, key: tuple[str, str, int]) -> dict[str, list[dict[str, Any]]]:
        """Every row of one scenario run, by table, in insertion order."""
        out: dict[str, list[dict[str, Any]]] = {}
        for table, columns in TABLES.items():
            cursor = self._db.execute(
                f"SELECT {', '.join(columns)} FROM {table} WHERE run_id = ? AND scenario_id = ? AND seed = ? ORDER BY rowid",
                key,
            )
            out[table] = [dict(zip(columns, (_uncell(value) for value in row))) for row in cursor.fetchall()]
        return out

    def close(self) -> None:
        self._db.close()


def _cell(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    if isinstance(value, bool):
        return int(value)
    return value


def _uncell(value: Any) -> Any:
    if isinstance(value, str) and value[:1] in ("{", "["):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value
