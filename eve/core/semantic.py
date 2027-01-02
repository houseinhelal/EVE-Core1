"""Semantic recall over the event log — local, deterministic, zero budget.

v0.1 memory could only count exact text mentions. v0.5 adds meaning-level
recall without any paid embedding service: texts are tokenized, lightly
stemmed, mapped through a small synonym table (English + Arabic), and
compared with TF-IDF cosine similarity from the standard library only.

This is deliberately modest and measurable: every recall carries a score
in [0, 1] that anyone can reproduce from the SQLite log. It is not
understanding, and EVE does not claim it is.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

_WORD = re.compile(r"[^\W_]+", re.UNICODE)

_STOPWORDS = frozenset(
    {
        # English
        "the", "a", "an", "is", "are", "was", "were", "to", "of", "in",
        "on", "for", "and", "or", "i", "you", "me", "my", "please",
        "do", "did", "what", "this", "that", "it", "there",
        # Arabic
        "في", "من", "إلى", "على", "أن", "ما", "هو", "هي", "أنا", "انت",
        "لو", "س", "يا",
    }
)

# Synonym groups: every member maps to the first (canonical) token, so a
# paraphrase can recall the original wording.
_SYNONYM_GROUPS = (
    ("hello", "hi", "hey", "مرحبا", "سلام", "اهلا", "أهلا"),
    ("delete", "remove", "erase", "احذف", "امسح", "شيل"),
    ("file", "files", "ملف", "ملفات"),
    ("remember", "recall", "افتكر", "تذكر", "فاكر"),
    ("name", "اسم", "اسمي"),
    ("code", "program", "كود", "برنامج"),
    ("project", "مشروع"),
    ("build", "create", "make", "ابني", "اعمل", "انشئ"),
    ("fix", "repair", "صلح", "اصلح"),
    ("test", "tests", "اختبار", "اختبارات"),
    ("thanks", "thank", "شكرا"),
    ("help", "مساعدة", "ساعدني"),
)
_CANONICAL = {word: group[0] for group in _SYNONYM_GROUPS for word in group}


def _stem(token: str) -> str:
    """Very light stemming: enough for plurals/verb endings, nothing more."""
    if token.startswith("ال") and len(token) > 4:
        token = token[2:]
    for suffix in ("ing", "ed", "es", "s"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            return token[: -len(suffix)]
    return token


def tokenize(text: str) -> list[str]:
    """Normalize text into comparable meaning tokens."""
    tokens = []
    for raw in _WORD.findall(text.lower()):
        if raw in _STOPWORDS:
            continue
        token = _CANONICAL.get(raw, _stem(raw))
        token = _CANONICAL.get(token, token)
        if token and token not in _STOPWORDS:
            tokens.append(token)
    return tokens


@dataclass(frozen=True)
class Recall:
    """One remembered stimulus and how similar it is to the query."""

    text: str
    score: float
    correlation_id: str = ""
    outcome: str = "unknown"  # "executed" | "blocked" | "unknown"

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "score": round(self.score, 4),
            "correlation_id": self.correlation_id,
            "outcome": self.outcome,
        }


class SemanticIndex:
    """TF-IDF cosine index over short texts. Deterministic, in-memory."""

    def __init__(self) -> None:
        self._docs: list[tuple[str, str, str, Counter]] = []

    def add(self, text: str, correlation_id: str = "", outcome: str = "unknown") -> None:
        tokens = tokenize(text)
        if tokens:
            self._docs.append((text, correlation_id, outcome, Counter(tokens)))

    def __len__(self) -> int:
        return len(self._docs)

    def search(self, query: str, limit: int = 3, min_score: float = 0.15) -> list[Recall]:
        if limit <= 0:
            return []
        query_tokens = tokenize(query)
        if not query_tokens or not self._docs:
            return []
        n = len(self._docs)
        df: Counter = Counter()
        for _, _, _, counts in self._docs:
            df.update(counts.keys())

        def vector(counts: Counter) -> dict[str, float]:
            return {
                token: count * (math.log((n + 1) / (df[token] + 1)) + 1.0)
                for token, count in counts.items()
            }

        query_vec = vector(Counter(query_tokens))
        query_norm = math.sqrt(sum(v * v for v in query_vec.values())) or 1.0
        results = []
        for text, correlation_id, outcome, counts in self._docs:
            doc_vec = vector(counts)
            dot = sum(query_vec[t] * doc_vec.get(t, 0.0) for t in query_vec)
            doc_norm = math.sqrt(sum(v * v for v in doc_vec.values())) or 1.0
            score = dot / (query_norm * doc_norm)
            if score >= min_score:
                results.append(Recall(text, score, correlation_id, outcome))
        results.sort(key=lambda r: (-r.score, r.text))
        return results[:limit]


def recall_similar(memory, query: str, exclude_correlation: str = "",
                   limit: int = 3) -> list[Recall]:
    """Recall earlier stimuli similar in meaning to ``query``.

    Reads the colony's own event log: each past stimulus is indexed with
    its outcome (executed/blocked), so reasoning can learn from what the
    Critic did last time a similar request arrived.
    """
    from eve.core.events import EventType

    outcomes: dict[str, str] = {}
    stimuli = []
    # Bounded window: recall used to load and re-index the entire
    # event log on every stimulus, so cost and RAM grew forever with
    # the colony's age. The most recent 5000 events are plenty for
    # similarity recall on an 8 GB PC; older history stays in SQLite
    # for replay/summary.
    for event in memory.load_all(limit=5000):
        if event.type is EventType.STIMULUS_RECEIVED:
            if event.correlation_id != exclude_correlation:
                stimuli.append(event)
        elif event.type is EventType.ACTION_EXECUTED:
            outcomes[event.correlation_id] = "executed"
        elif event.type is EventType.ACTION_BLOCKED:
            outcomes[event.correlation_id] = "blocked"
    index = SemanticIndex()
    for event in stimuli:
        index.add(
            str(event.payload.get("text", "")),
            correlation_id=event.correlation_id,
            outcome=outcomes.get(event.correlation_id, "unknown"),
        )
    return index.search(query, limit=limit)
