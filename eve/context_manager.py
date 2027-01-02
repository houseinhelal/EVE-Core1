"""Conversation context for EVE's central brain: persistent, isolated,
budget-trimmed. SQLite (stdlib), thread-safe (check_same_thread=False
+ lock, the v0.27 lesson), tables prefixed ``cb_`` so they can share
the runtime's database file without colliding with events/tasks.

Retrieval is lexical TF-IDF over normalized Egyptian Arabic — declared
as such. It is not semantic understanding; it finds earlier turns that
share vocabulary with the current one, which is what follow-ups like
«كمل» / «ليه؟» actually need. Summaries are extractive: sentences that
carry facts/decisions are kept verbatim, nothing is invented.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import time
import uuid
from collections import Counter
from pathlib import Path

from eve.commands import normalize_arabic

_STOPWORDS = frozenset(normalize_arabic(w) for w in (
    "في من إلى على عن أن إن ما لا لم لن هو هي أنا إحنا انت انتي ده دي "
    "كده كذا ايه إيه ليه ازاي إزاي امتى فين مين هل لو بس يعني عشان "
    "علشان كمان برضه أو ولا ثم بعد قبل عند مع لي لك له لها يا أهلا "
    "the a an and or of to in is it i you"
).split())

# Sentences carrying these markers survive extractive summarization.
_FACT_MARKERS = tuple(normalize_arabic(w) for w in (
    "الهدف", "قررنا", "اتفقنا", "موافق", "اسمي", "بحب", "بكره", "لازم",
    "مهم", "مهمة", "خطة", "مش هنعمل", "هنعمل", "القرار", "افتكر",
    "ساكن", "شغلي", "ميزانية", "منتج",
))


def stem_token(token: str) -> str:
    """Light Arabic stemming: strip definite-article prefixes so
    التسويق/تسويق and الربح/ربح match lexically. Deliberately shallow —
    declared lexical matching, not morphology."""
    for prefix in ("وال", "فال", "بال", "كال", "لل", "ال"):
        if token.startswith(prefix) and len(token) - len(prefix) >= 3:
            return token[len(prefix):]
    return token


def tokenize(text: str) -> list[str]:
    """Normalized, lightly stemmed content tokens."""
    return [stem_token(t)
            for t in re.findall(r"[^\W_]+", normalize_arabic(text),
                                flags=re.UNICODE)
            if len(t) > 1 and t not in _STOPWORDS]


def lexical_scores(query_tokens: list[str],
                   docs_tokens: list[list[str]]) -> list[float]:
    """TF-IDF cosine of the query against each document.

    Pure lexical overlap weighted by rarity — honest, deterministic,
    and good enough to pull the right earlier turn back into context.
    """
    if not query_tokens or not docs_tokens:
        return [0.0] * len(docs_tokens)
    n_docs = len(docs_tokens)
    doc_freq: Counter = Counter()
    for tokens in docs_tokens:
        doc_freq.update(set(tokens))

    def vector(tokens: list[str]) -> dict[str, float]:
        counts = Counter(tokens)
        return {t: (1 + math.log(c)) * (
                    math.log((n_docs + 1) / (doc_freq.get(t, 0) + 1)) + 1)
                for t, c in counts.items()}

    query_vec = vector(query_tokens)
    query_norm = math.sqrt(sum(v * v for v in query_vec.values())) or 1.0
    scores = []
    for tokens in docs_tokens:
        doc_vec = vector(tokens)
        dot = sum(query_vec[t] * doc_vec.get(t, 0.0) for t in query_vec)
        doc_norm = math.sqrt(sum(v * v for v in doc_vec.values())) or 1.0
        scores.append(dot / (query_norm * doc_norm))
    return scores


_SCHEMA = """
CREATE TABLE IF NOT EXISTS cb_conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS cb_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'message',
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cb_messages_conv
    ON cb_messages (conversation_id, id);
CREATE TABLE IF NOT EXISTS cb_slots (
    conversation_id TEXT NOT NULL,
    slot TEXT NOT NULL,
    value TEXT NOT NULL,
    updated REAL NOT NULL,
    PRIMARY KEY (conversation_id, slot)
);
"""


class ContextManager:
    """Conversations/messages/slots with isolation by conversation_id.

    Slots hold structured state beside the transcript: ``topic``,
    ``goal``, ``open_tasks`` (list), ``tool_results`` (list),
    ``pending`` (dict awaiting approval/clarification), ``last_tool``.
    """

    def __init__(self, db_path: str | Path = ":memory:",
                 budget_chars: int = 6000) -> None:
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db_path = str(db_path)
        self.budget_chars = max(500, int(budget_chars))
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

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "ContextManager":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- conversations --------------------------------------------------
    def create_conversation(self, conversation_id: str | None = None,
                            title: str = "") -> str:
        cid = str(conversation_id or uuid.uuid4().hex[:16])
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO cb_conversations"
                " (id, title, created, updated) VALUES (?, ?, ?, ?)",
                (cid, title, now, now))
            self._conn.commit()
        return cid

    def ensure_conversation(self, conversation_id: str) -> str:
        return self.create_conversation(conversation_id)

    def list_conversations(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT c.*, (SELECT COUNT(*) FROM cb_messages m"
                " WHERE m.conversation_id = c.id) AS messages"
                " FROM cb_conversations c ORDER BY c.updated DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    # -- messages ---------------------------------------------------------
    def add_message(self, conversation_id: str, role: str, content: str,
                    kind: str = "message") -> int:
        content = str(content).strip()
        if not content:
            raise ValueError("message content must be non-empty")
        self.ensure_conversation(conversation_id)
        now = time.time()
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO cb_messages"
                " (conversation_id, role, content, kind, created)"
                " VALUES (?, ?, ?, ?, ?)",
                (conversation_id, role, content, kind, now))
            self._conn.execute(
                "UPDATE cb_conversations SET updated = ? WHERE id = ?",
                (now, conversation_id))
            self._conn.commit()
            return int(cursor.lastrowid)

    def record_turn(self, conversation_id: str, user_text: str,
                    assistant_text: str) -> None:
        self.add_message(conversation_id, "user", user_text)
        self.add_message(conversation_id, "assistant", assistant_text)

    def history(self, conversation_id: str,
                limit: int | None = None) -> list[dict]:
        with self._lock:
            if limit is None:
                rows = self._conn.execute(
                    "SELECT * FROM cb_messages WHERE conversation_id = ?"
                    " ORDER BY id", (conversation_id,)).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM cb_messages WHERE conversation_id = ?"
                    " ORDER BY id DESC LIMIT ?",
                    (conversation_id, max(0, int(limit)))).fetchall()
                rows.reverse()
        return [dict(r) for r in rows]

    def last_message(self, conversation_id: str,
                     role: str | None = None) -> dict | None:
        rows = self.history(conversation_id, limit=50)
        for row in reversed(rows):
            if role is None or row["role"] == role:
                return row
        return None

    def relevant_history(self, conversation_id: str, query: str,
                         limit: int = 5) -> list[dict]:
        """Earlier turns lexically relevant to ``query`` (TF-IDF over
        normalized Arabic), best first, each with its ``score``.
        Strictly inside this conversation — no cross-talk."""
        rows = self.history(conversation_id)
        if not rows:
            return []
        scores = lexical_scores(tokenize(query),
                                [tokenize(r["content"]) for r in rows])
        ranked = sorted(
            ({**row, "score": round(score, 4)}
             for row, score in zip(rows, scores) if score > 0),
            key=lambda r: r["score"], reverse=True)
        return ranked[:max(0, int(limit))]

    # -- slots ------------------------------------------------------------
    def set_slot(self, conversation_id: str, slot: str, value) -> None:
        self.ensure_conversation(conversation_id)
        with self._lock:
            self._conn.execute(
                "INSERT INTO cb_slots (conversation_id, slot, value,"
                " updated) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(conversation_id, slot) DO UPDATE SET"
                " value = excluded.value, updated = excluded.updated",
                (conversation_id, slot,
                 json.dumps(value, ensure_ascii=False), time.time()))
            self._conn.commit()

    def get_slot(self, conversation_id: str, slot: str, default=None):
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM cb_slots WHERE conversation_id = ?"
                " AND slot = ?", (conversation_id, slot)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value"])
        except (ValueError, TypeError):
            return default

    def clear_slot(self, conversation_id: str, slot: str) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM cb_slots WHERE conversation_id = ?"
                " AND slot = ?", (conversation_id, slot))
            self._conn.commit()

    # Named slots the brain actually uses.
    def set_topic(self, cid: str, topic: str) -> None:
        self.set_slot(cid, "topic", topic)

    def topic(self, cid: str) -> str:
        topic = self.get_slot(cid, "topic", "") or ""
        if topic:
            return str(topic)
        last = self.last_message(cid, role="user")
        return last["content"] if last else ""

    def set_goal(self, cid: str, goal: str) -> None:
        self.set_slot(cid, "goal", goal)

    def goal(self, cid: str) -> str:
        return str(self.get_slot(cid, "goal", "") or "")

    def set_open_tasks(self, cid: str, tasks: list) -> None:
        self.set_slot(cid, "open_tasks", list(tasks)[:50])

    def add_open_task(self, cid: str, task: str) -> list:
        tasks = self.open_tasks(cid)
        if task not in tasks:
            tasks.append(task)
        self.set_open_tasks(cid, tasks)
        return tasks

    def open_tasks(self, cid: str) -> list:
        tasks = self.get_slot(cid, "open_tasks", []) or []
        return list(tasks) if isinstance(tasks, list) else []

    def add_tool_result(self, cid: str, tool: str, output: str,
                        ok: bool = True) -> None:
        results = self.tool_results(cid)
        results.append({"tool": tool, "ok": bool(ok),
                        "output": str(output)[:2000], "ts": time.time()})
        self.set_slot(cid, "tool_results", results[-10:])
        self.set_slot(cid, "last_tool", tool)

    def tool_results(self, cid: str) -> list:
        results = self.get_slot(cid, "tool_results", []) or []
        return list(results) if isinstance(results, list) else []

    # -- summary + budget ---------------------------------------------------
    @staticmethod
    def extractive_summary(messages: list[dict],
                           max_chars: int = 1200) -> str:
        """Keep fact/decision sentences verbatim; invent nothing."""
        kept: list[str] = []
        seen: set[str] = set()
        for message in messages:
            for sentence in re.split(r"[.!؟?\n]+", message["content"]):
                sentence = sentence.strip()
                if len(sentence) < 4:
                    continue
                norm = normalize_arabic(sentence)
                if norm in seen:
                    continue
                if any(marker in norm for marker in _FACT_MARKERS):
                    seen.add(norm)
                    kept.append(sentence)
        summary = "؛ ".join(kept)
        return summary[:max_chars]

    def summarize(self, conversation_id: str) -> str:
        summary = self.extractive_summary(self.history(conversation_id))
        with self._lock:
            self.ensure_conversation(conversation_id)
            self._conn.execute(
                "UPDATE cb_conversations SET summary = ? WHERE id = ?",
                (summary, conversation_id))
            self._conn.commit()
        return summary

    def stored_summary(self, conversation_id: str) -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT summary FROM cb_conversations WHERE id = ?",
                (conversation_id,)).fetchone()
        return row["summary"] if row else ""

    def build_context(self, conversation_id: str, query: str = "",
                      budget_chars: int | None = None) -> dict:
        """Assemble what the brain may see this turn, within budget:
        extractive summary of what was dropped + relevant older turns
        + the most recent turns, plus topic/goal/tasks/tool results."""
        budget = max(300, int(budget_chars or self.budget_chars))
        rows = self.history(conversation_id)
        recent = rows[-6:]
        recent_ids = {r["id"] for r in recent}
        relevant = [r for r in self.relevant_history(
            conversation_id, query, limit=8) if r["id"] not in recent_ids]

        chosen: dict[int, dict] = {}
        used = 0
        # Recent turns first (continuity), then relevant older turns.
        for row in reversed(recent):
            cost = len(row["content"]) + 12
            if used + cost <= budget or not chosen:
                chosen[row["id"]] = row
                used += cost
        for row in relevant:
            cost = len(row["content"]) + 12
            if used + cost <= budget:
                chosen[row["id"]] = row
                used += cost
        messages = [chosen[k] for k in sorted(chosen)]
        dropped = [r for r in rows if r["id"] not in chosen]
        summary = self.extractive_summary(dropped) if dropped else \
            self.stored_summary(conversation_id)
        return {
            "conversation_id": conversation_id,
            "topic": self.topic(conversation_id),
            "goal": self.goal(conversation_id),
            "summary": summary,
            "messages": [{"role": r["role"], "content": r["content"]}
                         for r in messages],
            "open_tasks": self.open_tasks(conversation_id),
            "tool_results": self.tool_results(conversation_id),
            "pending": self.get_slot(conversation_id, "pending"),
            "last_tool": self.get_slot(conversation_id, "last_tool", ""),
            "chars": used + len(summary),
            "budget_chars": budget,
            "trimmed": bool(dropped),
            "dropped_messages": len(dropped),
        }
