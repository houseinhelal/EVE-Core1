"""Persistent event memory backed by SQLite.

Every event the colony produces is stored, in order, so behavior is
observable after the fact and the colony's state can be replayed from
the log alone.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from eve.core.events import Event, EventType

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    type TEXT NOT NULL,
    source TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_correlation ON events (correlation_id);
CREATE INDEX IF NOT EXISTS idx_events_type ON events (type);
"""


class EventMemory:
    """Append-only SQLite event log.

    ``path`` may be a file path or ``":memory:"`` for tests.
    """

    def __init__(self, path: str | Path = ":memory:") -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path))
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def store(self, event: Event) -> int:
        """Append ``event`` and return its sequence number.

        Storing the same event id twice is a no-op that returns the
        original sequence number, so replaying a log into memory is safe.
        """
        payload_json = json.dumps(event.payload, ensure_ascii=False, sort_keys=True)
        cursor = self._conn.execute(
            "INSERT OR IGNORE INTO events"
            " (id, type, source, correlation_id, timestamp, payload)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                event.id,
                event.type.value,
                event.source,
                event.correlation_id,
                event.timestamp,
                payload_json,
            ),
        )
        self._conn.commit()
        if cursor.lastrowid and cursor.rowcount:
            return int(cursor.lastrowid)
        row = self._conn.execute(
            "SELECT seq FROM events WHERE id = ?", (event.id,)
        ).fetchone()
        return int(row["seq"])

    def _row_to_event(self, row: sqlite3.Row) -> Event:
        return Event(
            type=EventType(row["type"]),
            source=row["source"],
            payload=json.loads(row["payload"]),
            correlation_id=row["correlation_id"],
            id=row["id"],
            timestamp=row["timestamp"],
        )

    def load_all(self) -> list[Event]:
        """Every stored event, in the order it happened (replay order)."""
        rows = self._conn.execute("SELECT * FROM events ORDER BY seq").fetchall()
        return [self._row_to_event(row) for row in rows]

    def by_correlation(self, correlation_id: str) -> list[Event]:
        rows = self._conn.execute(
            "SELECT * FROM events WHERE correlation_id = ? ORDER BY seq",
            (correlation_id,),
        ).fetchall()
        return [self._row_to_event(row) for row in rows]

    def count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()
        return int(row["n"])

    def count_by_type(self, event_type: EventType) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM events WHERE type = ?", (event_type.value,)
        ).fetchone()
        return int(row["n"])

    def find_text(self, text: str, event_type: EventType) -> int:
        """How many stored events of ``event_type`` mention ``text``.

        A deliberately simple, measurable recall signal for v0.1.
        """
        needle = text.strip().lower()
        if not needle:
            return 0
        rows = self._conn.execute(
            "SELECT payload FROM events WHERE type = ?", (event_type.value,)
        ).fetchall()
        return sum(1 for row in rows if needle in row["payload"].lower())

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "EventMemory":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
