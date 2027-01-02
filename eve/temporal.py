"""TemporalSelf — EVE's continuity of work across restarts.

Persists three things to a local SQLite database so a restarted EVE
resumes where it left off instead of starting blank:

- **work context** — arbitrary JSON-serializable key/value state
  (current goal, open file, last topic, ...),
- **tasks** — pending / in-progress / blocked / done / cancelled,
- **decisions** — what was decided and why, optionally superseded.

``resume()`` returns the whole picture in one dict.  Everything is
local: no network, no external actions.  Standard library only.

Timestamps come from an injectable ``clock`` (seconds since epoch) so
tests are deterministic.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable

TASK_STATUSES = frozenset(
    {"pending", "in_progress", "blocked", "done", "cancelled"})
OPEN_STATUSES = ("pending", "in_progress", "blocked")
DECISION_STATUSES = frozenset({"active", "superseded", "retracted"})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS context (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    priority INTEGER NOT NULL DEFAULT 0,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    completed_at REAL
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    rationale TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    context_json TEXT NOT NULL DEFAULT '{}',
    superseded_by INTEGER,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS checkpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    created_at REAL NOT NULL
);
"""


def _dumps(value, what: str) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise TypeError(f"{what} must be JSON-serializable: {exc}") from exc


class TemporalSelf:
    """Durable work context / tasks / decisions backed by SQLite.

    ``db_path`` may be a file path (created if needed, parent dirs
    included) or ``":memory:"`` for ephemeral use in tests.
    """

    def __init__(self, db_path: str | Path,
                 clock: Callable[[], float] = time.time) -> None:
        self.db_path = str(db_path)
        self._clock = clock
        self._lock = threading.RLock()  # nested reads under the lock
        if self.db_path != ":memory:":
            Path(self.db_path).expanduser().parent.mkdir(
                parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.executescript(_SCHEMA)

    # -- lifecycle ------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "TemporalSelf":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _now(self) -> float:
        return float(self._clock())

    # -- work context ---------------------------------------------------
    def set_context(self, key: str, value) -> None:
        if not key or not str(key).strip():
            raise ValueError("context key must not be empty")
        payload = _dumps(value, f"context[{key!r}]")
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO context(key, value_json, updated_at) "
                "VALUES(?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                "value_json=excluded.value_json, "
                "updated_at=excluded.updated_at",
                (str(key), payload, self._now()))

    def get_context(self, key: str, default=None):
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json FROM context WHERE key=?",
                (str(key),)).fetchone()
        return json.loads(row["value_json"]) if row else default

    def all_context(self) -> dict:
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, value_json FROM context ORDER BY key").fetchall()
        return {r["key"]: json.loads(r["value_json"]) for r in rows}

    def delete_context(self, key: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "DELETE FROM context WHERE key=?", (str(key),))
        return cur.rowcount > 0

    # -- tasks ------------------------------------------------------------
    def add_task(self, title: str, priority: int = 0,
                 details: dict | None = None) -> dict:
        if not title or not title.strip():
            raise ValueError("task title must not be empty")
        now = self._now()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO tasks(title, priority, details_json, "
                "created_at, updated_at) VALUES(?, ?, ?, ?, ?)",
                (title.strip(), int(priority),
                 _dumps(details or {}, "task details"), now, now))
            task_id = cur.lastrowid
        return self.get_task(task_id)

    @staticmethod
    def _task_dict(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"], "title": row["title"], "status": row["status"],
            "priority": row["priority"],
            "details": json.loads(row["details_json"]),
            "created_at": row["created_at"], "updated_at": row["updated_at"],
            "completed_at": row["completed_at"],
        }

    def get_task(self, task_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tasks WHERE id=?", (int(task_id),)).fetchone()
        return self._task_dict(row) if row else None

    def update_task_status(self, task_id: int, status: str) -> dict:
        if status not in TASK_STATUSES:
            raise ValueError(
                f"status must be one of {sorted(TASK_STATUSES)}, "
                f"got {status!r}")
        now = self._now()
        completed = now if status in ("done", "cancelled") else None
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE tasks SET status=?, updated_at=?, completed_at=? "
                "WHERE id=?", (status, now, completed, int(task_id)))
            if cur.rowcount == 0:
                raise KeyError(f"no task with id {task_id}")
        return self.get_task(task_id)

    def list_tasks(self, status: str | None = None) -> list[dict]:
        if status is not None and status not in TASK_STATUSES:
            raise ValueError(f"unknown task status {status!r}")
        query = "SELECT * FROM tasks"
        params: tuple = ()
        if status is not None:
            query += " WHERE status=?"
            params = (status,)
        query += " ORDER BY priority DESC, id ASC"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self._task_dict(r) for r in rows]

    def open_tasks(self) -> list[dict]:
        marks = ",".join("?" * len(OPEN_STATUSES))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM tasks WHERE status IN ({marks}) "
                "ORDER BY priority DESC, id ASC", OPEN_STATUSES).fetchall()
        return [self._task_dict(r) for r in rows]

    # -- decisions --------------------------------------------------------
    def record_decision(self, title: str, rationale: str = "",
                        context: dict | None = None) -> dict:
        if not title or not title.strip():
            raise ValueError("decision title must not be empty")
        now = self._now()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO decisions(title, rationale, context_json, "
                "created_at, updated_at) VALUES(?, ?, ?, ?, ?)",
                (title.strip(), rationale,
                 _dumps(context or {}, "decision context"), now, now))
            decision_id = cur.lastrowid
        return self.get_decision(decision_id)

    @staticmethod
    def _decision_dict(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"], "title": row["title"],
            "rationale": row["rationale"], "status": row["status"],
            "context": json.loads(row["context_json"]),
            "superseded_by": row["superseded_by"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    def get_decision(self, decision_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM decisions WHERE id=?",
                (int(decision_id),)).fetchone()
        return self._decision_dict(row) if row else None

    def supersede_decision(self, old_id: int, title: str,
                           rationale: str = "",
                           context: dict | None = None) -> dict:
        """Record a new decision and mark the old one superseded by it."""
        if self.get_decision(old_id) is None:
            raise KeyError(f"no decision with id {old_id}")
        new = self.record_decision(title, rationale, context)
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE decisions SET status='superseded', superseded_by=?, "
                "updated_at=? WHERE id=?",
                (new["id"], self._now(), int(old_id)))
        return new

    def list_decisions(self, status: str | None = None,
                       limit: int | None = None) -> list[dict]:
        if status is not None and status not in DECISION_STATUSES:
            raise ValueError(f"unknown decision status {status!r}")
        query = "SELECT * FROM decisions"
        params: list = []
        if status is not None:
            query += " WHERE status=?"
            params.append(status)
        query += " ORDER BY id DESC"
        if limit is not None:
            query += " LIMIT ?"
            params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self._decision_dict(r) for r in rows]

    # -- checkpoint / resume ---------------------------------------------
    def resume(self, recent_decisions: int = 10) -> dict:
        """The full picture a restarted EVE needs to continue work."""
        return {
            "context": self.all_context(),
            "open_tasks": self.open_tasks(),
            "active_decisions": self.list_decisions(
                status="active", limit=recent_decisions),
            "resumed_at": self._now(),
        }

    # Alias: restoring after restart is the same read.
    restore = resume

    def checkpoint(self, label: str = "") -> dict:
        """Store a labelled snapshot of resume() for later inspection."""
        snapshot = self.resume()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO checkpoints(label, snapshot_json, created_at) "
                "VALUES(?, ?, ?)",
                (label, _dumps(snapshot, "checkpoint"), self._now()))
            checkpoint_id = cur.lastrowid
        return {"id": checkpoint_id, "label": label, "snapshot": snapshot}

    def latest_checkpoint(self) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM checkpoints ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        return {"id": row["id"], "label": row["label"],
                "created_at": row["created_at"],
                "snapshot": json.loads(row["snapshot_json"])}
