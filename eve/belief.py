"""BeliefLineage — what EVE believes, from where, and how strongly.

Every belief carries its ``source``, a ``confidence`` in [0, 1], and a
timestamp.  Beliefs about the same subject that say different things
are *conflicts* — detected and reported, never silently merged.  A
newer belief can explicitly ``supersede`` an older one; the old one is
kept (lineage/audit) but excluded from active queries.  Freshness
decays confidence with age (half-life), so a stale belief is visibly
stale instead of quietly trusted forever.

Storage: in-memory by default, or SQLite when ``db_path`` is given.
Standard library only; no external actions.  Clock is injectable.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

BELIEF_STATUSES = frozenset({"active", "superseded", "retracted"})
SECONDS_PER_DAY = 86_400.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS beliefs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject TEXT NOT NULL,
    statement TEXT NOT NULL,
    source TEXT NOT NULL,
    confidence REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    supersedes INTEGER,
    superseded_by INTEGER,
    tags_json TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_beliefs_subject ON beliefs(subject);
"""


def normalize(text: str) -> str:
    """Comparison form: casefolded, diacritics/space/punct collapsed."""
    text = unicodedata.normalize("NFKD", str(text))
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^\w\s]", " ", text.casefold(), flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class Belief:
    id: int
    subject: str
    statement: str
    source: str
    confidence: float
    status: str = "active"
    supersedes: int | None = None
    superseded_by: int | None = None
    tags: tuple[str, ...] = ()
    created_at: float = 0.0
    updated_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "id": self.id, "subject": self.subject,
            "statement": self.statement, "source": self.source,
            "confidence": self.confidence, "status": self.status,
            "supersedes": self.supersedes,
            "superseded_by": self.superseded_by,
            "tags": list(self.tags),
            "created_at": self.created_at, "updated_at": self.updated_at,
        }


def _validate(subject: str, statement: str, source: str,
              confidence: float) -> None:
    for name, value in (("subject", subject), ("statement", statement),
                        ("source", source)):
        if not value or not str(value).strip():
            raise ValueError(f"belief {name} must not be empty")
    if isinstance(confidence, bool) \
            or not isinstance(confidence, (int, float)) \
            or not 0.0 <= float(confidence) <= 1.0:
        raise ValueError(
            f"confidence must be a number in [0, 1], got {confidence!r}")


class BeliefLineage:
    """A store of sourced, confidence-rated, supersede-able beliefs."""

    def __init__(self, db_path: str | Path | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        # RLock: resolve_conflict/supersede call query()/get() while
        # holding the lock; a plain Lock would deadlock.
        self._lock = threading.RLock()
        self.db_path = str(db_path) if db_path is not None else ":memory:"
        if self.db_path != ":memory:":
            Path(self.db_path).expanduser().parent.mkdir(
                parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "BeliefLineage":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- create ---------------------------------------------------------
    def add_belief(self, subject: str, statement: str, source: str,
                   confidence: float,
                   tags: tuple[str, ...] | list[str] = ()) -> Belief:
        """Add an active belief.  Duplicates/conflicts are *not* merged
        here; use :meth:`conflicts` to see them and :meth:`supersede`
        or :meth:`resolve_conflict` to settle them explicitly."""
        _validate(subject, statement, source, confidence)
        now = float(self._clock())
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO beliefs(subject, statement, source, "
                "confidence, tags_json, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?)",
                (subject.strip(), statement.strip(), source.strip(),
                 float(confidence), json.dumps(list(tags)), now, now))
            belief_id = cur.lastrowid
        return self.get(belief_id)

    # -- read -------------------------------------------------------------
    @staticmethod
    def _from_row(row: sqlite3.Row) -> Belief:
        return Belief(
            id=row["id"], subject=row["subject"],
            statement=row["statement"], source=row["source"],
            confidence=row["confidence"], status=row["status"],
            supersedes=row["supersedes"],
            superseded_by=row["superseded_by"],
            tags=tuple(json.loads(row["tags_json"])),
            created_at=row["created_at"], updated_at=row["updated_at"])

    def get(self, belief_id: int) -> Belief | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM beliefs WHERE id=?",
                (int(belief_id),)).fetchone()
        return self._from_row(row) if row else None

    def query(self, subject: str | None = None,
              min_confidence: float = 0.0,
              active_only: bool = True) -> list[Belief]:
        """Beliefs, newest first.  Subject match is normalized."""
        clauses, params = ["confidence >= ?"], [float(min_confidence)]
        if active_only:
            clauses.append("status = 'active'")
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM beliefs WHERE {' AND '.join(clauses)} "
                "ORDER BY created_at DESC, id DESC", params).fetchall()
        beliefs = [self._from_row(r) for r in rows]
        if subject is not None:
            wanted = normalize(subject)
            beliefs = [b for b in beliefs
                       if normalize(b.subject) == wanted]
        return beliefs

    def history(self, subject: str) -> list[Belief]:
        """Full lineage for a subject, oldest first, all statuses."""
        return list(reversed(self.query(subject=subject,
                                        active_only=False)))

    # -- conflicts --------------------------------------------------------
    def conflicts(self) -> list[dict]:
        """Active beliefs on one subject saying different things.

        Identical (normalized) statements agree and are not a conflict;
        two or more distinct statements on one subject are.
        """
        by_subject: dict[str, list[Belief]] = {}
        for belief in self.query(active_only=True):
            by_subject.setdefault(normalize(belief.subject), []).append(belief)
        out = []
        for group in by_subject.values():
            statements = {normalize(b.statement) for b in group}
            if len(statements) > 1:
                out.append({
                    "subject": group[0].subject,
                    "belief_ids": [b.id for b in group],
                    "statements": [
                        {"id": b.id, "statement": b.statement,
                         "source": b.source, "confidence": b.confidence}
                        for b in group],
                })
        return sorted(out, key=lambda c: c["subject"].casefold())

    def has_conflict(self, subject: str) -> bool:
        wanted = normalize(subject)
        return any(normalize(c["subject"]) == wanted
                   for c in self.conflicts())

    def resolve_conflict(self, keep_id: int) -> Belief:
        """Keep one belief; supersede the other active beliefs that
        conflict with it (same subject, different statement)."""
        keep = self.get(keep_id)
        if keep is None:
            raise KeyError(f"no belief with id {keep_id}")
        if keep.status != "active":
            raise ValueError(f"belief {keep_id} is {keep.status}, not active")
        now = float(self._clock())
        with self._lock, self._conn:
            for other in self.query(subject=keep.subject, active_only=True):
                if other.id != keep.id and normalize(other.statement) \
                        != normalize(keep.statement):
                    self._conn.execute(
                        "UPDATE beliefs SET status='superseded', "
                        "superseded_by=?, updated_at=? WHERE id=?",
                        (keep.id, now, other.id))
        return self.get(keep_id)

    # -- supersede / retract ------------------------------------------------
    def supersede(self, old_id: int, statement: str, source: str,
                  confidence: float, subject: str | None = None,
                  tags: tuple[str, ...] | list[str] = ()) -> Belief:
        """Replace a belief with a newer one, keeping the lineage link."""
        old = self.get(old_id)
        if old is None:
            raise KeyError(f"no belief with id {old_id}")
        if old.status != "active":
            raise ValueError(
                f"belief {old_id} is already {old.status}; "
                "supersede the active successor instead")
        new = self.add_belief(subject or old.subject, statement, source,
                              confidence, tags)
        now = float(self._clock())
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE beliefs SET supersedes=? WHERE id=?",
                (old.id, new.id))
            self._conn.execute(
                "UPDATE beliefs SET status='superseded', superseded_by=?, "
                "updated_at=? WHERE id=?", (new.id, now, old.id))
        return self.get(new.id)

    def retract(self, belief_id: int) -> Belief:
        if self.get(belief_id) is None:
            raise KeyError(f"no belief with id {belief_id}")
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE beliefs SET status='retracted', updated_at=? "
                "WHERE id=?", (float(self._clock()), int(belief_id)))
        return self.get(belief_id)

    # -- freshness ----------------------------------------------------------
    def age_days(self, belief: Belief, now: float | None = None) -> float:
        now = float(self._clock()) if now is None else float(now)
        return max(0.0, (now - belief.created_at) / SECONDS_PER_DAY)

    def effective_confidence(self, belief: Belief,
                             half_life_days: float = 30.0,
                             now: float | None = None) -> float:
        """Confidence decayed by age: halved every ``half_life_days``."""
        if half_life_days <= 0:
            raise ValueError("half_life_days must be positive")
        decay = 0.5 ** (self.age_days(belief, now) / half_life_days)
        return round(belief.confidence * decay, 6)

    def is_stale(self, belief: Belief, max_age_days: float = 30.0,
                 now: float | None = None) -> bool:
        return self.age_days(belief, now) > max_age_days

    def stale_beliefs(self, max_age_days: float = 30.0,
                      now: float | None = None) -> list[Belief]:
        return [b for b in self.query(active_only=True)
                if self.is_stale(b, max_age_days, now)]

    def freshness_report(self, half_life_days: float = 30.0,
                         now: float | None = None) -> list[dict]:
        return [{
            "id": b.id, "subject": b.subject, "statement": b.statement,
            "source": b.source, "confidence": b.confidence,
            "age_days": round(self.age_days(b, now), 3),
            "effective_confidence": self.effective_confidence(
                b, half_life_days, now),
            "stale": self.is_stale(b, half_life_days, now),
        } for b in self.query(active_only=True)]
