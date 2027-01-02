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


# Anchored patterns only: an intent fires when the line *starts* as
# that command/statement.  Substring mentions inside a story or a
# discussion («أنا بحب العسل بس مش عارف أبيعه…», «مش عارف أختار
# الشغل ولا الدراسة») are conversation for the model, not a profile
# capture or a 50/50 decision simulation.
_ANCHORED: list[tuple[str, str]] = [
    ("tasks", r"^(?:مهامي(?:\s+ايه)?|ايه\s+مهامي|عندي\s+ايه|"
              r"ايه\s+اللي\s+ورايا|ورايا\s+ايه|ايه\s+اللي\s+عندي)$"),
    ("summary", r"^(?:ملخص(?:\s+يومي)?|اعملي\s+ملخص|لخصي\s+يومي|"
                r"يومي\s+كان\s+عامل\s+ايه|عملت\s+ايه\s+النهارده|"
                r"اخبار\s+اليوم)$"),
    ("habits", r"^(?:عاداتي(?:\s+ايه)?|ايه\s+عاداتي|"
               r"سلسله\s+عاداتي|استمراريتي)$"),
    ("task", r"^(?:فكرني|فكريني|ذكريني|نبهني|نبهيني|متنساش|"
             r"ما\s+تنساش|ما\s+تنسيش|متنسيش|اوعي\s+تنسي|"
             r"سجل\s+عندك|سجلي\s+عندك|اكتب\s+عندك|اكتبي\s+عندك|"
             r"حطي\s+في\s+بالك|خليكي\s+فاكره|خلي\s+بالك)\s+(.+)$"),
    ("task", r"^(?:سجلي|ضيفي|سجل|ضيف)\s+مهمه\s+(.+)$"),
    ("task", r"^مهمه\s+جديده\s*[:：]?\s*(.+)$"),
    ("habit", r"^(?:سجل\s+عاده|سجلي\s+عاده|عملت\s+عاده|"
              r"خلصت\s+عاده)\s+(.+)$"),
    ("learn", r"^(?:اتعلمت|تعلمت|سجل\s+اني\s+اتعلمت|"
              r"افتكر\s+ان)\s+(.+)$"),
    ("decision", r"^(?:اختار\s+بين|اختاري\s+بين|ساعدني\s+اختار|"
                 r"ساعديني\s+اختار|انهي\s+احسن|انهي\s+افضل|"
                 r"ايه\s+الاحسن)\b.*\b(?:ولا|او)\b.*$"),
    ("recall", r"^(?:فاكر|فاكره|تفتكر|تفتكري)\b.*$"),
]

_PROFILE_ANCHORED = (
    (r"^(?:افتكر\s+ان\s+)?اسمي\s+(.+)$", "name"),
    (r"^(?:افتكر\s+اني\s+|سجل\s+اني\s+)?انا\s+بحب\s+(.+)$", "likes"),
    (r"^(?:افتكر\s+اني\s+|سجل\s+اني\s+)?انا\s+بكره\s+(.+)$",
     "dislikes"),
    (r"^(?:افتكر\s+اني\s+)?انا\s+مش\s+بحب\s+(.+)$", "dislikes"),
    (r"^(?:افتكر\s+ان\s+)?هدفي\s+(.+)$", "goal"),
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


def _norm(text: str) -> str:
    from eve.commands import normalize_arabic
    return normalize_arabic(text)


def _original_tail(line: str, argument_norm: str) -> str:
    """The argument in the owner's own spelling: matching runs on
    normalized text, but «جبنة» must not be stored as «جبنه»."""
    count = len(argument_norm.split())
    if not count:
        return ""
    return " ".join(line.split()[-count:]).strip(" :،.-؟?")


def parse_intent(text: str) -> Intent | None:
    """Return the intent behind plain speech, or None if unsure.

    Anchored: only a line that opens as the command/statement (or an
    explicit «افتكر إني…») counts.  A profile value with a trailing
    discussion clause («بحب العسل بس مش عارف أبيعه ازاي») is not
    captured here — that turn belongs to the model."""
    line = text.strip()
    if not line:
        return None
    norm = _norm(line)
    for phrase, kind in TAUGHT.items():
        taught = _norm(phrase)
        if taught and norm.startswith(taught):
            return Intent(kind, norm[len(taught):].strip(" :،.-"))
    # Recall questions never overwrite the profile they ask about.
    if re.match(r"^(?:فاكر|فاكره|تفتكر|تفتكري)\b", norm) and any(
            w in norm for w in ("بحب", "بكره", "هدفي", "اسمي")):
        return Intent("recall", norm)
    if "؟" not in line and "?" not in line:
        for pattern, key in _PROFILE_ANCHORED:
            match = re.match(pattern, norm)
            if match:
                value = match.group(1).strip(" :،.-")
                # A long/discursive value is a conversation turn
                # that merely opens with a preference, not a capture.
                if len(value.split()) > 6 or any(
                        w in value for w in (" بس ", " لكن ", " ولا ",
                                             " عشان ", " ازاي")):
                    return None
                return Intent("profile",
                              f"{key}={_original_tail(line, value)}")
    for kind, pattern in _ANCHORED:
        match = re.match(pattern, norm)
        if match:
            argument = (_original_tail(
                line, match.group(1).strip(" :،.-"))
                if match.groups() and match.group(1) else "")
            if kind == "decision":
                argument = norm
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
