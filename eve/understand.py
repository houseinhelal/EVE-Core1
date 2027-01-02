"""Understanding Housein: plain Egyptian Arabic in, intent out.

EVE's first job is to understand its owner, who does not program and
should never need commands or English. This module maps everyday
phrasing to mission intents. It is deliberately transparent rule
matching — when it does not understand, it says so instead of
pretending. Zero budget, standard library only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class Intent:
    kind: str  # task|tasks|habit|habits|learn|summary|profile|decision|recall
    argument: str = ""


_PATTERNS: list[tuple[str, tuple[str, ...]]] = [
    ("tasks", ("مهامي", "عندي ايه", "عندي إيه", "ايه اللي ورايا", "إيه اللي ورايا")),
    ("summary", ("ملخص", "يومي كان", "عملت ايه النهاردة", "عملت إيه النهاردة")),
    ("habits", ("عاداتي", "سلسلة", "استمراريتي")),
    ("task", ("فكرني", "فكريني", "مهمة", "لازم اعمل", "لازم أعمل", "عايز اعمل", "عايز أعمل")),
    ("habit", ("سجل عادة", "عملت عادة", "خلصت عادة")),
    ("learn", ("اتعلمت", "تعلمت", "عرفت ان", "عرفت إن")),
    ("decision", ("اختار", "أختار", "قرار", "انهي احسن", "أنهي أحسن", "ولا")),
    ("recall", ("فاكر", "افتكر", "تفتكر")),
]

_PROFILE_PATTERNS = (
    (r"اسمي\s+(.+)", "name"),
    (r"أنا بحب\s+(.+)", "likes"),
    (r"انا بحب\s+(.+)", "likes"),
    (r"أنا بكره\s+(.+)", "dislikes"),
    (r"انا بكره\s+(.+)", "dislikes"),
    (r"هدفي\s+(.+)", "goal"),
)


# Owner-taught phrases: "لما أقول كذا قصدي مهمة" grows understanding.
TAUGHT: dict[str, str] = {}


KNOWN_KINDS = frozenset(
    {"task", "tasks", "habit", "habits", "learn", "summary",
     "profile", "decision", "recall"}
)


def teach(phrase: str, kind: str) -> None:
    phrase = str(phrase).strip()
    if not phrase:
        raise ValueError("taught phrase must be non-empty")
    if kind not in KNOWN_KINDS:
        raise ValueError(f"unknown intent kind: {kind!r}")
    if len(TAUGHT) >= 500 and phrase not in TAUGHT:
        raise ValueError("taught-phrase table is full (500)")
    TAUGHT[phrase] = kind


_EXTRA_MARKERS = {
    "task": ("اكتب عندك", "سجل عندك", "ما تنساش", "ماتنساش", "خلي بالك"),
    "summary": ("اخبار اليوم", "أخبار اليوم", "حصل ايه", "حصل إيه"),
    "habit": ("عملت رياضة", "اتمرنت", "ذاكرت النهاردة"),
    "recall": ("كنت قلت", "قلت لك قبل كده", "فكرتني"),
}
for _kind, _markers in _EXTRA_MARKERS.items():
    _PATTERNS.append((_kind, _markers))


def parse_intent(text: str) -> Intent | None:
    """Return the intent behind plain speech, or None if unsure."""
    line = text.strip()
    if not line:
        return None
    for phrase, kind in TAUGHT.items():
        if phrase and phrase in line:
            return Intent(kind, line.replace(phrase, "", 1).strip(" :،.-"))
    if ("فاكر" in line or "تفتكر" in line) and any(
            w in line for w in ("بحب", "بكره", "هدفي", "اسمي")):
        return Intent("recall", line)
    for pattern, key in _PROFILE_PATTERNS:
        match = re.search(pattern, line)
        if match:
            return Intent("profile", f"{key}={match.group(1).strip()}")
    for kind, markers in _PATTERNS:
        for marker in markers:
            if marker in line:
                argument = line.replace(marker, "", 1).strip(" :،.-")
                return Intent(kind, argument)
    return None


def parse_decision_options(text: str) -> list[str]:
    """'اختار بين الشغل ولا الدراسة' -> ['الشغل', 'الدراسة']."""
    cleaned = text
    for word in ("اختار بين", "أختار بين", "اختار", "أختار", "قرار",
                 "انهي احسن", "أنهي أحسن"):
        cleaned = cleaned.replace(word, " ")
    parts = re.split(r"\s+ولا\s+|\s+أو\s+|\s+او\s+", cleaned)
    return [part.strip(" :،.؟?") for part in parts if part.strip(" :،.؟?")]
