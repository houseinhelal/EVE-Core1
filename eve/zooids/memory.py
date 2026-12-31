"""Memory Zooid: recalls what the colony has seen before.

Recall is a measurable signal, not a feeling: how many earlier stimuli
mentioned the same text (v0.1), and — since v0.5 — which earlier stimuli
are similar in meaning, with a similarity score and the outcome the
Critic gave them. Anyone can verify both against the SQLite log.
"""

from __future__ import annotations

from eve.core.bus import NeuralBus
from eve.core.events import Event, EventType
from eve.core.memory import EventMemory
from eve.core.semantic import recall_similar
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
        similar = recall_similar(
            self._memory, text, exclude_correlation=event.correlation_id
        )
        payload = dict(event.payload)
        payload.update(
            {
                "prior_stimuli": prior,
                "seen_before": prior > 0,
                "total_events_remembered": self._memory.count(),
                "similar_memories": [r.to_dict() for r in similar],
                "best_similarity": round(similar[0].score, 4) if similar else 0.0,
                "similar_blocked_before": any(
                    r.outcome == "blocked" for r in similar
                ),
            }
        )
        self.emit(event, EventType.MEMORY_RECALLED, payload)
