"""Perception Zooid: turns raw stimuli into structured percepts.

Declared, lexical perception only: language guess by script,
numbers/URLs extracted verbatim, question/command cues. This is
not understanding — downstream zooids/reasoning judge meaning.
"""

from __future__ import annotations

import re

from eve.core.events import Event, EventType
from eve.zooids.base import Zooid

_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_ARABIC = re.compile(r"[؀-ۿ]")
_LATIN = re.compile(r"[A-Za-z]")
_URL = re.compile(r"https?://[^\s]+")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_COMMAND_CUES = ("اعمل", "ابني", "احسب", "ابحث", "دور", "شغل",
                 "افتح", "اكتب", "run", "build", "search", "open")


def perceive(text: str, modality: str = "text") -> dict:
    """Structured percept for one stimulus (pure, testable)."""
    text = str(text or "").strip()
    words = _WORD.findall(text.lower())
    arabic, latin = bool(_ARABIC.search(text)), bool(_LATIN.search(text))
    language = ("mixed" if arabic and latin else
                "ar" if arabic else "en" if latin else "unknown")
    lowered = text.lower()
    return {
        "text": text,
        "modality": modality,
        "normalized": " ".join(words),
        "word_count": len(words),
        "keywords": sorted(set(words)),
        "language": language,
        "is_question": text.endswith("?") or text.endswith("؟"),
        "command_cues": [cue for cue in _COMMAND_CUES
                         if cue in lowered],
        "numbers": _NUMBER.findall(text),
        "urls": _URL.findall(text),
        "method": "lexical-perception",
    }


class PerceptionZooid(Zooid):
    name = "perception"

    def attach(self) -> None:
        self.bus.subscribe(EventType.STIMULUS_RECEIVED, self._on_stimulus)

    def _on_stimulus(self, event: Event) -> None:
        text = str(event.payload.get("text", "")).strip()
        modality = str(event.payload.get("modality") or "text")
        self.emit(event, EventType.PERCEPTION_CREATED,
                  perceive(text, modality=modality))
