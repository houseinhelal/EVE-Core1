"""Layered memory for EVE's central brain.

Layers: short-term (per session, disposable working notes) and
long-term facts. Every long-term entry carries source, timestamp,
confidence and kind — ``fact``/``preference``/``decision``/``goal``/
``profile`` stated by the owner, vs ``inference`` EVE derived (capped
confidence, always labeled, never passed off as fact).

Policy: EVE does NOT auto-store everything said. Only explicit
facts/preferences/decisions/goals (or an explicit "افتكر إن…") enter
long-term memory; raw chat is rejected. Dedupe by normalized text;
conflicts on the same subject resolve newer-wins with the old entry
marked ``superseded`` (kept for audit, excluded from recall).
Correction and deletion are first-class.

Retrieval: embeddings only if a small local embedding model is
actually installed (hook injected by the router); otherwise lexical
TF-IDF over normalized Arabic + a small synonym table — declared in
every result's ``method``. No pretend semantics.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import time
from pathlib import Path

from eve.commands import normalize_arabic
from eve.context_manager import lexical_scores, tokenize

LONG_TERM_KINDS = frozenset(
    {"fact", "preference", "decision", "goal", "profile", "inference"})
OWNER_KINDS = LONG_TERM_KINDS - {"inference"}

# Small, explicit synonym groups (normalized forms) for lexical recall.
_SYNONYM_GROUPS = (
    ("ربح", "مكسب", "دخل", "ارباح", "عائد"),
    ("تسويق", "اعلان", "حمله", "ترويج"),
    ("فلوس", "مال", "ميزانيه", "مصاريف", "تكلفه"),
    ("شغل", "عمل", "وظيفه", "مهنه"),
    ("متجر", "محل", "ستور", "متجر الكتروني"),
    ("منتج", "سلعه", "بضاعه"),
    ("هدف", "غايه", "عايز اوصل"),
    ("عميل", "زبون", "مشتري"),
    ("برنامج", "تطبيق", "سوفتوير"),
    ("سعر", "ثمن", "تكلفه"),
)
_SYNONYMS: dict[str, set[str]] = {}
for _group in _SYNONYM_GROUPS:
    _norm = [normalize_arabic(w) for w in _group]
    for _word in _norm:
        _SYNONYMS.setdefault(_word, set()).update(
            w for w in _norm if w != _word and " " not in w)


def expand_tokens(tokens: list[str]) -> list[str]:
    expanded = list(tokens)
    for token in tokens:
        expanded.extend(sorted(_SYNONYMS.get(token, ())))
    return expanded


# Subject keys: statements about the same subject conflict-resolve.
_SUBJECT_PATTERNS = (
    (r"اسمي\s+(.+)", "name", "profile"),
    (r"(?:الهدف هو|هدفي)\s+(.+)", "goal", "goal"),
    (r"(?:انا\s+)?(?:بحب|بفضل|بأفضل)\s+(.+)", "likes", "preference"),
    (r"(?:انا\s+)?بكره\s+(.+)", "dislikes", "preference"),
    (r"ساكن في\s+(.+)", "city", "profile"),
    (r"شغلي\s+(.+)", "job", "profile"),
    (r"(?:قررنا|اتفقنا)(?:\s+ان|\s+إن)?\s+(.+)", "decision", "decision"),
    (r"(?:افتكر ان|افتكر إن|سجل عندك|خلي بالك ان)\s+(.+)", None, "fact"),
)


def subject_of(text: str) -> tuple[str | None, str | None]:
    """(subject_key, kind) if the statement is about a known subject."""
    norm = normalize_arabic(text)
    for pattern, subject, kind in _SUBJECT_PATTERNS:
        if re.search(pattern, norm):
            return subject, kind
    return None, None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS cb_memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    layer TEXT NOT NULL DEFAULT 'long',
    session_id TEXT NOT NULL DEFAULT '',
    subject TEXT,
    text TEXT NOT NULL,
    normalized TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'fact',
    source TEXT NOT NULL DEFAULT 'user',
    confidence REAL NOT NULL DEFAULT 0.9,
    status TEXT NOT NULL DEFAULT 'active',
    superseded_by INTEGER,
    embedding TEXT,
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cb_memory_status
    ON cb_memory (status, layer);
CREATE INDEX IF NOT EXISTS idx_cb_memory_subject
    ON cb_memory (subject, status);
"""


class MemorySystem:
    def __init__(self, db_path: str | Path = ":memory:",
                 embedder=None) -> None:
        """``embedder``: optional callable text -> list[float] | None
        (from ModelRouter.embedder()). Absent/failing embedder means
        declared lexical retrieval."""
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db_path = str(db_path)
        self._embedder = embedder
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path,
                                     check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            try:
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA busy_timeout=5000")
            except sqlite3.DatabaseError:
                pass
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def set_embedder(self, embedder) -> None:
        """Attach/replace the embeddings hook after construction
        (e.g. the router discovered an embedding model later).
        ``None`` returns recall to declared lexical TF-IDF."""
        self._embedder = embedder

    def semantic_status(self) -> dict:
        """Honest retrieval capability: embeddings only count when a
        hook is attached AND entries actually carry vectors."""
        with self._lock:
            total, embedded = self._conn.execute(
                "SELECT COUNT(*), SUM(embedding IS NOT NULL)"
                " FROM cb_memory WHERE status = 'active'"
                " AND layer = 'long'").fetchone()
        return {"embedder_attached": self._embedder is not None,
                "embedded_entries": int(embedded or 0),
                "total_entries": int(total or 0),
                "fallback": "lexical-tfidf+synonyms"}

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "MemorySystem":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- storing ---------------------------------------------------------
    def _embed(self, text: str) -> list[float] | None:
        if self._embedder is None:
            return None
        try:
            vector = self._embedder(text)
        except Exception:
            return None
        if isinstance(vector, list) and vector:
            return [float(v) for v in vector]
        return None

    def remember(self, text: str, kind: str = "fact", source: str = "user",
                 confidence: float = 0.9, subject: str | None = None,
                 session_id: str = "", layer: str = "long") -> dict:
        """Store one entry. Returns {id, action, ...} where action is
        'stored' | 'duplicate' | 'superseded_old'.

        Long-term policy: kind must be an explicit fact/preference/
        decision/goal/profile (or labeled inference). Raw chat kinds
        are rejected — memory is curated, not a transcript dump.
        """
        text = str(text).strip()
        if not text:
            raise ValueError("memory text must be non-empty")
        if layer == "long" and kind not in LONG_TERM_KINDS:
            raise ValueError(
                f"kind {kind!r} is not storable long-term; EVE stores "
                "explicit facts/preferences/decisions/goals only, "
                "not raw chat")
        if kind == "inference":
            confidence = min(float(confidence), 0.6)
            source = source if source != "user" else "eve-inference"
        confidence = max(0.0, min(1.0, float(confidence)))
        if subject is None and layer == "long":
            subject, _kind = subject_of(text)
        normalized = normalize_arabic(text)
        now = time.time()
        with self._lock:
            duplicate = self._conn.execute(
                "SELECT * FROM cb_memory WHERE normalized = ?"
                " AND status = 'active' AND layer = ?"
                " AND session_id = ?",
                (normalized, layer, session_id)).fetchone()
            if duplicate is not None:
                self._conn.execute(
                    "UPDATE cb_memory SET updated = ?,"
                    " confidence = MAX(confidence, ?) WHERE id = ?",
                    (now, confidence, duplicate["id"]))
                self._conn.commit()
                return {**dict(duplicate), "action": "duplicate"}
            embedding = self._embed(text) if layer == "long" else None
            cursor = self._conn.execute(
                "INSERT INTO cb_memory (layer, session_id, subject, text,"
                " normalized, kind, source, confidence, status,"
                " embedding, created, updated)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
                (layer, session_id, subject, text, normalized, kind,
                 source, confidence,
                 json.dumps(embedding) if embedding else None, now, now))
            new_id = int(cursor.lastrowid)
            action = "stored"
            if subject and layer == "long":
                old = self._conn.execute(
                    "UPDATE cb_memory SET status = 'superseded',"
                    " superseded_by = ?, updated = ?"
                    " WHERE subject = ? AND status = 'active'"
                    " AND layer = 'long' AND id != ?",
                    (new_id, now, subject, new_id))
                if old.rowcount:
                    action = "superseded_old"
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM cb_memory WHERE id = ?",
                (new_id,)).fetchone()
        return {**self._public(row), "action": action}

    def remember_short(self, session_id: str, text: str,
                       kind: str = "note") -> dict:
        return self.remember(text, kind=kind, source="session",
                             confidence=0.7, session_id=session_id,
                             layer="short")

    def maybe_extract_and_store(self, text: str,
                                source: str = "user") -> list[dict]:
        """Store ONLY explicit statements (اسمي/هدفي/الهدف هو/بحب/
        قررنا/افتكر إن…). Ordinary chat stores nothing."""
        _subject, kind = subject_of(text)
        if kind is None:
            return []
        return [self.remember(text.strip(), kind=kind, source=source)]

    # -- correction / deletion ---------------------------------------------
    def correct(self, new_text: str, subject: str | None = None,
                memory_id: int | None = None, kind: str = "fact",
                source: str = "user-correction") -> dict:
        """Owner correction: new text wins, old is superseded."""
        if subject is None and memory_id is not None:
            with self._lock:
                row = self._conn.execute(
                    "SELECT subject, kind FROM cb_memory WHERE id = ?",
                    (memory_id,)).fetchone()
            if row is None:
                raise ValueError(f"no memory with id {memory_id}")
            subject, kind = row["subject"], row["kind"]
            if subject is None:
                subject = f"correction:{memory_id}"
                with self._lock:
                    self._conn.execute(
                        "UPDATE cb_memory SET subject = ? WHERE id = ?",
                        (subject, memory_id))
                    self._conn.commit()
        return self.remember(new_text, kind=kind, source=source,
                             confidence=0.95, subject=subject)

    def forget(self, memory_id: int) -> bool:
        """Delete (status='deleted', excluded everywhere)."""
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE cb_memory SET status = 'deleted', updated = ?"
                " WHERE id = ? AND status != 'deleted'",
                (time.time(), memory_id))
            self._conn.commit()
            return cursor.rowcount > 0

    def forget_subject(self, subject: str) -> int:
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE cb_memory SET status = 'deleted', updated = ?"
                " WHERE subject = ? AND status = 'active'",
                (time.time(), subject))
            self._conn.commit()
            return cursor.rowcount

    def clear_short(self, session_id: str) -> int:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM cb_memory WHERE layer = 'short'"
                " AND session_id = ?", (session_id,))
            self._conn.commit()
            return cursor.rowcount

    # -- reading -------------------------------------------------------------
    @staticmethod
    def _public(row) -> dict:
        data = dict(row)
        data.pop("embedding", None)
        data.pop("normalized", None)
        return data

    def facts(self, kind: str | None = None,
              include_superseded: bool = False) -> list[dict]:
        query = "SELECT * FROM cb_memory WHERE layer = 'long'"
        params: list = []
        if not include_superseded:
            query += " AND status = 'active'"
        else:
            query += " AND status != 'deleted'"
        if kind:
            query += " AND kind = ?"
            params.append(kind)
        query += " ORDER BY updated DESC"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self._public(r) for r in rows]

    def profile(self) -> dict:
        """subject -> current text, for active subject-keyed facts."""
        return {f["subject"]: f["text"] for f in self.facts()
                if f.get("subject")}

    def short_term(self, session_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM cb_memory WHERE layer = 'short'"
                " AND session_id = ? AND status = 'active'"
                " ORDER BY id", (session_id,)).fetchall()
        return [self._public(r) for r in rows]

    def recall(self, query: str, limit: int = 5,
               session_id: str | None = None,
               include_inferences: bool = True) -> list[dict]:
        """Relevant active memories, best first, method declared.

        Embeddings are used only when the embedder actually returns a
        vector for the query AND entries carry stored vectors;
        otherwise lexical TF-IDF + synonyms (the honest default).
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM cb_memory WHERE status = 'active'"
                " AND (layer = 'long'"
                "      OR (layer = 'short' AND session_id = ?))"
                " ORDER BY updated DESC LIMIT 500",
                (session_id or "",)).fetchall()
        candidates = [r for r in rows
                      if include_inferences or r["kind"] != "inference"]
        if not candidates:
            return []
        query_vector = self._embed(query)
        embedded: list[tuple] = []
        lexical_rows = []
        if query_vector:
            # Lazily backfill vectors for entries stored before an
            # embedding model existed (bounded per recall), so the
            # semantic path covers old memory too, not just new.
            backfilled = 0
            for row in candidates:
                vector = None
                if row["embedding"]:
                    try:
                        vector = json.loads(row["embedding"])
                    except (ValueError, TypeError):
                        vector = None
                elif backfilled < 50 and row["layer"] == "long":
                    vector = self._embed(row["text"])
                    if vector:
                        backfilled += 1
                        with self._lock:
                            self._conn.execute(
                                "UPDATE cb_memory SET embedding = ?"
                                " WHERE id = ?",
                                (json.dumps(vector), row["id"]))
                            self._conn.commit()
                if vector and len(vector) == len(query_vector):
                    embedded.append((row, vector))
                else:
                    lexical_rows.append(row)
        else:
            lexical_rows = list(candidates)
        ranked = []
        if embedded:
            def cosine(vec: list[float]) -> float:
                dot = sum(a * b for a, b in zip(query_vector, vec))
                norm = (math.sqrt(sum(a * a for a in query_vector))
                        * math.sqrt(sum(b * b for b in vec))) or 1.0
                return dot / norm
            for row, vector in embedded:
                score = cosine(vector)
                if score > 0.2:
                    ranked.append({**self._public(row),
                                   "score": round(score, 4),
                                   "method": "embedding"})
        if lexical_rows:
            # Entries without a usable vector still compete lexically;
            # every result labels the method that actually scored it.
            scores = lexical_scores(
                expand_tokens(tokenize(query)),
                [expand_tokens(tokenize(r["text"]))
                 for r in lexical_rows])
            for row, score in zip(lexical_rows, scores):
                if score <= 0:
                    continue
                weight = 0.7 + 0.3 * float(row["confidence"])
                ranked.append({**self._public(row),
                               "score": round(score * weight, 4),
                               "method": "lexical-tfidf+synonyms"})
        ranked.sort(key=lambda s: s["score"], reverse=True)
        return ranked[:max(0, int(limit))]
