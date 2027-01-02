"""The Colony: wires the Zooids together and runs governed cycles.

One cycle is: stimulus -> perception -> memory recall -> reasoning
proposal -> Critic verdict -> executed or blocked action. Every step
is a typed event on the Neural Bus and is persisted to SQLite before
any Zooid reacts to it, so the whole cycle is replayable.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from eve.core.bus import NeuralBus
from eve.core.events import Event, EventType
from eve.core.memory import EventMemory
from eve.core.state import SharedState
from eve.zooids.action import ActionZooid
from eve.zooids.critic import CriticZooid
from eve.zooids.memory import MemoryZooid
from eve.zooids.perception import PerceptionZooid
from eve.zooids.reasoning import ReasoningZooid


@dataclass
class CycleResult:
    correlation_id: str
    events: list[Event] = field(default_factory=list)
    response: str | None = None
    blocked_reasons: list[str] = field(default_factory=list)

    @property
    def approved(self) -> bool:
        return self.response is not None


class Colony:
    def __init__(
        self,
        db_path: str | Path = ":memory:",
        goals: list[str] | None = None,
    ) -> None:
        self.bus = NeuralBus()
        self.state = SharedState(goals=goals)
        self.memory = EventMemory(db_path)
        # Bounded: every event is already persisted to SQLite, so the
        # in-memory log is only a convenience window. Unbounded, an
        # always-on colony leaked RAM for its whole lifetime.
        self._log: deque[Event] = deque(maxlen=5000)

        # Persistence first: all-handlers run before Zooid handlers.
        self.bus.subscribe_all(self._record)

        self.zooids = [
            PerceptionZooid(self.bus),
            MemoryZooid(self.bus, self.memory),
            ReasoningZooid(self.bus, self.state),
            CriticZooid(self.bus),
            ActionZooid(self.bus, self.state),
        ]
        for zooid in self.zooids:
            zooid.attach()

    def _record(self, event: Event) -> None:
        self.memory.store(event)
        self._log.append(event)

    @property
    def log(self) -> list[Event]:
        return list(self._log)

    def run_cycle(self, text: str) -> CycleResult:
        """Run one full governed cycle for a text stimulus."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("stimulus text must be non-empty")
        stimulus = Event(
            type=EventType.STIMULUS_RECEIVED,
            source="colony",
            payload={"text": text.strip()},
        )
        self.bus.publish(stimulus)

        events = [e for e in self._log if e.correlation_id == stimulus.correlation_id]
        result = CycleResult(correlation_id=stimulus.correlation_id, events=events)
        for event in events:
            if event.type is EventType.ACTION_EXECUTED:
                result.response = event.payload.get("response_text") or None
            elif event.type is EventType.ACTION_BLOCKED:
                result.blocked_reasons = list(event.payload.get("reasons", []))
        return result

    def replay(self) -> list[Event]:
        """All persisted events, in order — the colony's full history."""
        return self.memory.load_all()

    @staticmethod
    def rebuild_outbox(events: list[Event]) -> list[str]:
        """Reconstruct the outbox from an event log alone (replay check)."""
        return [
            str(event.payload.get("response_text", ""))
            for event in events
            if event.type is EventType.ACTION_EXECUTED
            and event.payload.get("action_kind") == "respond"
        ]

    def close(self) -> None:
        self.memory.close()

    def __enter__(self) -> "Colony":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
