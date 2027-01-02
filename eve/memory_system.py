"""Layered memory for EVE's central brain.

Layers (all in one SQLite table, distinguished and validated):
``working`` (per-session disposable notes, stored as legacy
``short``), ``episodic`` (events that happened), ``semantic`` /
legacy ``long`` (facts about the owner/world), ``procedural``
(how-to rules/skills), ``goal`` (goals/decisions) and ``self``
(EVE's own capabilities/limits). Every persistent entry carries
source, timestamp, confidence, kind and a JSON ``provenance``
record — ``fact``/``preference``/``decision``/``goal``/``profile``
stated by the owner, vs ``inference`` EVE derived (capped
confidence, always labeled, never passed off as fact).
Consolidation merges cross-layer duplicates and expires working
notes; contradictions are reported, never silently resolved except
by the explicit same-subject newer-wins rule; export/import is
plain JSON; deletion is a hard row delete (the text is gone, not
just flagged).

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

#: Canonical layer -> kinds allowed in it. ``working`` is stored as
#: the legacy ``short`` value so old databases keep working.
LAYER_KINDS = {
    "short": frozenset({"note", "fact", "preference", "decision",
                        "goal", "profile", "inference", "event"}),
    "long": LONG_TERM_KINDS,
    "semantic": LONG_TERM_KINDS,
    "episodic": frozenset({"event", "episode", "decision",
                           "inference"}),
    "procedural": frozenset({"procedure", "skill", "rule",
                             "inference"}),
    "goal": frozenset({"goal", "decision", "preference"}),
    "self": frozenset({"capability", "limit", "self_fact",
                       "inference"}),
}
LAYER_ALIASES = {"working": "short"}
PERSISTENT_LAYERS = ("long", "semantic", "episodic", "procedural",
                     "goal", "self")
MAX_TEXT_CHARS = 4000
EXPORT_FORMAT = "eve-memory-export"
EXPORT_VERSION = 1


def canonical_layer(layer: str) -> str:
    layer = LAYER_ALIASES.get(str(layer), str(layer))
    if layer not in LAYER_KINDS:
        raise ValueError(
            f"unknown memory layer {layer!r}; known: "
            + ", ".join(sorted(LAYER_KINDS) + ["working"]))
    return layer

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
            # Migrate pre-layered databases in place (stdlib only).
            columns = {row[1] for row in self._conn.execute(
                "PRAGMA table_info(cb_memory)")}
            for name, ddl in (
                    ("provenance", "TEXT NOT NULL DEFAULT '{}'"),
                    ("access_count", "INTEGER NOT NULL DEFAULT 0"),
                    ("last_accessed", "REAL")):
                if name not in columns:
                    self._conn.execute(
                        f"ALTER TABLE cb_memory ADD COLUMN {name} {ddl}")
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
                " AND layer != 'short'").fetchone()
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
                 session_id: str = "", layer: str = "long",
                 provenance: dict | None = None) -> dict:
        """Store one entry. Returns {id, action, ...} where action is
        'stored' | 'duplicate' | 'superseded_old'.

        Policy: the kind must belong to the layer (see LAYER_KINDS);
        raw chat kinds are rejected — memory is curated, not a
        transcript dump. ``provenance`` is a small JSON-able dict
        (origin detail, URL, tool, parent id…) kept with the entry.
        """
        text = str(text).strip()
        if not text:
            raise ValueError("memory text must be non-empty")
        if len(text) > MAX_TEXT_CHARS:
            raise ValueError(
                f"memory text too long ({len(text)} > {MAX_TEXT_CHARS})")
        layer = canonical_layer(layer)
        if kind not in LAYER_KINDS[layer]:
            raise ValueError(
                f"kind {kind!r} is not storable in layer {layer!r} "
                f"(allowed: {sorted(LAYER_KINDS[layer])}); EVE stores "
                "explicit facts/preferences/decisions/goals only, "
                "not raw chat")
        source = str(source or "").strip()
        if not source:
            raise ValueError("memory source must be non-empty "
                             "(provenance is not optional)")
        try:
            confidence = float(confidence)
        except (TypeError, ValueError):
            raise ValueError("confidence must be a number") from None
        if confidence != confidence:  # NaN
            raise ValueError("confidence must not be NaN")
        if kind == "inference":
            confidence = min(confidence, 0.6)
            source = source if source != "user" else "eve-inference"
        confidence = max(0.0, min(1.0, confidence))
        if subject is None and layer in ("long", "semantic", "goal"):
            subject, _kind = subject_of(text)
        prov = {"origin": source}
        if provenance:
            if not isinstance(provenance, dict):
                raise ValueError("provenance must be a dict")
            prov.update({str(k): v for k, v in provenance.items()
                         if isinstance(v, (str, int, float, bool))
                         or v is None})
        prov_json = json.dumps(prov, ensure_ascii=False)[:2000]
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
                row = self._conn.execute(
                    "SELECT * FROM cb_memory WHERE id = ?",
                    (duplicate["id"],)).fetchone()
                return {**self._public(row), "action": "duplicate"}
            embedding = (self._embed(text)
                         if layer in PERSISTENT_LAYERS else None)
            cursor = self._conn.execute(
                "INSERT INTO cb_memory (layer, session_id, subject, text,"
                " normalized, kind, source, confidence, status,"
                " embedding, created, updated, provenance)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)",
                (layer, session_id, subject, text, normalized, kind,
                 source, confidence,
                 json.dumps(embedding) if embedding else None, now, now,
                 prov_json))
            new_id = int(cursor.lastrowid)
            action = "stored"
            if subject and layer in PERSISTENT_LAYERS:
                # Newer wins within the same layer only: a goal-layer
                # entry must not silently supersede a semantic fact.
                old = self._conn.execute(
                    "UPDATE cb_memory SET status = 'superseded',"
                    " superseded_by = ?, updated = ?"
                    " WHERE subject = ? AND status = 'active'"
                    " AND layer = ? AND id != ?",
                    (new_id, now, subject, layer, new_id))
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
        """Hard-delete one entry: the text itself is removed, not
        merely flagged (a soft flag would keep owner data on disk)."""
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM cb_memory WHERE id = ?", (memory_id,))
            self._conn.commit()
            return cursor.rowcount > 0

    def forget_subject(self, subject: str) -> int:
        """Hard-delete every entry on a subject, superseded included
        (they would otherwise resurface via include_superseded)."""
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM cb_memory WHERE subject = ?", (subject,))
            self._conn.commit()
            return cursor.rowcount

    def purge_deleted(self) -> int:
        """Remove legacy soft-deleted rows from older databases."""
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM cb_memory WHERE status = 'deleted'")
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
        raw = data.get("provenance")
        try:
            data["provenance"] = json.loads(raw) if raw else {}
        except (ValueError, TypeError):
            data["provenance"] = {}
        return data

    def entries(self, layer: str | None = None,
                kind: str | None = None,
                include_superseded: bool = False) -> list[dict]:
        """Entries of one layer (or all persistent layers)."""
        if layer is not None:
            layers = [canonical_layer(layer)]
        else:
            layers = list(PERSISTENT_LAYERS)
        marks = ",".join("?" * len(layers))
        query = f"SELECT * FROM cb_memory WHERE layer IN ({marks})"
        params: list = list(layers)
        query += (" AND status != 'deleted'" if include_superseded
                  else " AND status = 'active'")
        if kind:
            query += " AND kind = ?"
            params.append(kind)
        query += " ORDER BY updated DESC"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self._public(r) for r in rows]

    def layer_counts(self) -> dict:
        with self._lock:
            rows = self._conn.execute(
                "SELECT layer, status, COUNT(*) FROM cb_memory"
                " GROUP BY layer, status").fetchall()
        counts: dict = {}
        for layer, status, n in rows:
            counts.setdefault(layer, {})[status] = int(n)
        return counts

    def provenance_of(self, memory_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM cb_memory WHERE id = ?",
                (memory_id,)).fetchone()
        if row is None:
            return None
        data = self._public(row)
        return {"id": data["id"], "layer": data["layer"],
                "kind": data["kind"], "source": data["source"],
                "confidence": data["confidence"],
                "status": data["status"],
                "superseded_by": data.get("superseded_by"),
                "created": data["created"], "updated": data["updated"],
                "access_count": data.get("access_count", 0),
                "provenance": data["provenance"]}

    def facts(self, kind: str | None = None,
              include_superseded: bool = False) -> list[dict]:
        query = ("SELECT * FROM cb_memory"
                 " WHERE layer IN ('long', 'semantic')")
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
               include_inferences: bool = True,
               layers: list[str] | None = None) -> list[dict]:
        """Relevant active memories, best first, method declared.

        Searches every persistent layer (plus this session's working
        notes) unless ``layers`` narrows it. Embeddings are used only
        when the embedder actually returns a vector for the query AND
        entries carry stored vectors; otherwise lexical TF-IDF +
        synonyms (the honest default).
        """
        wanted = ([canonical_layer(layer) for layer in layers]
                  if layers else list(PERSISTENT_LAYERS))
        marks = ",".join("?" * len(wanted))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM cb_memory WHERE status = 'active'"
                f" AND (layer IN ({marks})"
                "      OR (layer = 'short' AND session_id = ?))"
                " ORDER BY updated DESC LIMIT 500",
                (*wanted, session_id or "")).fetchall()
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
                elif backfilled < 50 and row["layer"] in PERSISTENT_LAYERS:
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
        result = ranked[:max(0, int(limit))]
        if result:  # access tracking feeds consolidation/audit
            now = time.time()
            with self._lock:
                self._conn.executemany(
                    "UPDATE cb_memory SET access_count ="
                    " access_count + 1, last_accessed = ? WHERE id = ?",
                    [(now, r["id"]) for r in result])
                self._conn.commit()
        return result

    # -- consolidation / contradictions / portability ----------------------
    _NEGATIONS = frozenset({"مش", "لا", "لن", "لم", "not", "never", "no"})

    def contradictions(self) -> list[dict]:
        """Active entries that disagree, reported — not auto-resolved.

        Two declared heuristics: (1) same subject, different text,
        both active (can arise across layers); (2) near-identical
        token sets differing only by a negation word. This is
        lexical flagging for owner review, not semantic proof.
        """
        rows = self.entries()
        found: list[dict] = []
        by_subject: dict[str, list[dict]] = {}
        for row in rows:
            if row.get("subject"):
                by_subject.setdefault(row["subject"], []).append(row)
        for subject, group in by_subject.items():
            texts = {normalize_arabic(r["text"]) for r in group}
            if len(group) > 1 and len(texts) > 1:
                found.append({
                    "kind": "same_subject", "subject": subject,
                    "ids": [r["id"] for r in group],
                    "texts": [r["text"] for r in group],
                    "layers": [r["layer"] for r in group]})
        token_sets = [(r, set(tokenize(r["text"]))) for r in rows]
        for i, (a, ta) in enumerate(token_sets):
            for b, tb in token_sets[i + 1:]:
                diff = ta ^ tb
                if diff and diff <= self._NEGATIONS and len(ta & tb) >= 2:
                    found.append({
                        "kind": "negation", "subject": a.get("subject"),
                        "ids": [a["id"], b["id"]],
                        "texts": [a["text"], b["text"]],
                        "layers": [a["layer"], b["layer"]]})
        return found

    def consolidate(self, working_ttl_s: float | None = None,
                    now: float | None = None) -> dict:
        """Merge cross-layer exact duplicates; expire working notes.

        Keeper = highest confidence, then newest; losers become
        ``superseded`` by the keeper (audit trail kept). Working
        notes older than ``working_ttl_s`` are hard-deleted when a
        TTL is given. Contradictions are reported, never merged.
        """
        now = time.time() if now is None else float(now)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM cb_memory WHERE status = 'active'"
                " AND layer != 'short' ORDER BY confidence DESC,"
                " updated DESC").fetchall()
            seen: dict[str, int] = {}
            merged = 0
            for row in rows:
                keeper = seen.get(row["normalized"])
                if keeper is None:
                    seen[row["normalized"]] = row["id"]
                else:
                    self._conn.execute(
                        "UPDATE cb_memory SET status = 'superseded',"
                        " superseded_by = ?, updated = ? WHERE id = ?",
                        (keeper, now, row["id"]))
                    merged += 1
            expired = 0
            if working_ttl_s is not None:
                cursor = self._conn.execute(
                    "DELETE FROM cb_memory WHERE layer = 'short'"
                    " AND updated < ?", (now - float(working_ttl_s),))
                expired = cursor.rowcount
            self._conn.commit()
        return {"duplicates_merged": merged,
                "working_expired": expired,
                "contradictions": self.contradictions(),
                "active_by_layer": {
                    layer: counts.get("active", 0)
                    for layer, counts in self.layer_counts().items()}}

    def export_data(self, include_superseded: bool = False) -> dict:
        """Portable JSON snapshot (no embeddings/normalized forms)."""
        entries = self.entries(include_superseded=include_superseded)
        return {"format": EXPORT_FORMAT, "version": EXPORT_VERSION,
                "exported_at": time.time(),
                "entries": [{k: e.get(k) for k in (
                    "layer", "kind", "subject", "text", "source",
                    "confidence", "status", "created", "updated",
                    "provenance")} for e in entries]}

    def import_data(self, data: dict) -> dict:
        """Import an export_data() snapshot, validating every entry.

        Invalid entries are counted and named, never silently
        stored; duplicates follow the normal dedupe rule.
        """
        if not isinstance(data, dict) \
                or data.get("format") != EXPORT_FORMAT:
            raise ValueError("not an eve-memory-export document")
        if data.get("version") != EXPORT_VERSION:
            raise ValueError(
                f"unsupported export version {data.get('version')!r}")
        raw_entries = data.get("entries")
        if not isinstance(raw_entries, list) \
                or len(raw_entries) > 10_000:
            raise ValueError("entries must be a list of <= 10000")
        report = {"imported": 0, "duplicates": 0, "rejected": []}
        for index, entry in enumerate(raw_entries):
            try:
                if not isinstance(entry, dict):
                    raise ValueError("entry is not an object")
                result = self.remember(
                    entry.get("text", ""), kind=entry.get("kind", "fact"),
                    source=entry.get("source", "import"),
                    confidence=entry.get("confidence", 0.9),
                    subject=entry.get("subject"),
                    layer=entry.get("layer", "long"),
                    provenance=entry.get("provenance") or
                    {"origin": "import"})
                if entry.get("status") == "superseded" \
                        and result["action"] != "duplicate":
                    with self._lock:
                        self._conn.execute(
                            "UPDATE cb_memory SET status = 'superseded'"
                            " WHERE id = ?", (result["id"],))
                        self._conn.commit()
                report["duplicates" if result["action"] == "duplicate"
                       else "imported"] += 1
            except (ValueError, TypeError) as error:
                report["rejected"].append(
                    {"index": index, "error": str(error)})
        return report
