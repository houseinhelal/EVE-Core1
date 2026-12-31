"""Perception Zooid: turns raw stimuli into structured percepts."""

from __future__ import annotations

import re

from eve.core.events import Event, EventType
from eve.zooids.base import Zooid

_WORD = re.compile(r"[^\W_]+", re.UNICODE)


class PerceptionZooid(Zooid):
    name = "perception"

    def attach(self) -> None:
        self.bus.subscribe(EventType.STIMULUS_RECEIVED, self._on_stimulus)

    def _on_stimulus(self, event: Event) -> None:
        text = str(event.payload.get("text", "")).strip()
        words = _WORD.findall(text.lower())
        self.emit(
            event,
            EventType.PERCEPTION_CREATED,
            {
                "text": text,
                "normalized": " ".join(words),
                "word_count": len(words),
                "keywords": sorted(set(words)),
                "is_question": text.endswith("?") or text.endswith("؟"),
            },
        )
