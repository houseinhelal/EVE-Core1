"""Memory Zooid: recalls what the colony has seen before.

Recall is a measurable signal, not a feeling: how many earlier stimuli
mentioned the same text. Reasoning can use that number, and anyone can
verify it against the SQLite log.
"""

from __future__ import annotations

from eve.core.bus import NeuralBus
from eve.core.events import Event, EventType
from eve.core.memory import EventMemory
from eve.zooids.base import Zooid


class MemoryZooid(Zooid):
    name = "memory"

    def __init__(self, bus: NeuralBus, memory: EventMemory) -> None:
        super().__init__(bus)
        self._memory = memory

    def attach(self) -> None:
        self.bus.subscribe(EventType.PERCEPTION_CREATED, self._on_perception)

    def _on_perception(self, event: Event) -> None:
        text = str(event.payload.get("text", ""))
        # The current stimulus is already persisted (persistence runs
        # before Zooids), so subtract it to count only *earlier* ones.
        mentions = self._memory.find_text(text, EventType.STIMULUS_RECEIVED)
        prior = max(mentions - 1, 0)
        payload = dict(event.payload)
        payload.update(
            {
                "prior_stimuli": prior,
                "seen_before": prior > 0,
                "total_events_remembered": self._memory.count(),
            }
        )
        self.emit(event, EventType.MEMORY_RECALLED, payload)
