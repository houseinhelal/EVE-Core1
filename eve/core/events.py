"""Typed event model.

Every interaction inside the colony is an :class:`Event` with a known
:class:`EventType`. Zooids never call each other directly; they publish
and subscribe to typed events on the Neural Bus.
"""

from __future__ import annotations

import json
import uuid
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class EventType(str, Enum):
    """The complete vocabulary of the colony in v0.1."""

    STIMULUS_RECEIVED = "stimulus.received"
    PERCEPTION_CREATED = "perception.created"
    MEMORY_RECALLED = "memory.recalled"
    ACTION_PROPOSED = "action.proposed"
    CRITIC_APPROVED = "critic.approved"
    CRITIC_REJECTED = "critic.rejected"
    ACTION_EXECUTED = "action.executed"
    ACTION_BLOCKED = "action.blocked"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class Event:
    """One immutable, observable step in the colony's life.

    ``correlation_id`` ties together every event produced by a single
    stimulus, so one full cycle can be reconstructed from the log.
    """

    type: EventType
    source: str
    payload: dict[str, Any] = field(default_factory=dict)
    correlation_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    timestamp: str = field(default_factory=_utc_now_iso)

    def __post_init__(self) -> None:
        if not isinstance(self.type, EventType):
            raise TypeError(f"event type must be EventType, got {type(self.type)!r}")
        if not self.source or not self.source.strip():
            raise ValueError("event source must be a non-empty string")
        if not isinstance(self.payload, dict):
            raise TypeError("event payload must be a dict")
        # Defensive DEEP copy: the event is frozen, so its payload
        # must not be mutated through a nested reference the caller
        # kept (a shallow copy leaked nested dicts/lists).
        payload = deepcopy(self.payload)
        # Every event is persisted as JSON. Reject unserializable or
        # non-finite values here, at creation, instead of crashing
        # mid-cycle in the persistence handler after earlier Zooids
        # already reacted (which left a half-recorded cycle), or
        # silently writing invalid JSON (NaN/Infinity).
        try:
            json.dumps(payload, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as error:
            raise TypeError(
                f"event payload must be JSON-serializable: {error}"
            ) from error
        object.__setattr__(self, "payload", payload)

    def derive(
        self,
        type: EventType,
        source: str,
        payload: dict[str, Any] | None = None,
    ) -> "Event":
        """Create the next event in the same cycle as this one."""
        return Event(
            type=type,
            source=source,
            payload=payload or {},
            correlation_id=self.correlation_id,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type.value,
            "source": self.source,
            "payload": deepcopy(self.payload),
            "correlation_id": self.correlation_id,
            "timestamp": self.timestamp,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Event":
        return cls(
            type=EventType(data["type"]),
            source=data["source"],
            payload=dict(data.get("payload") or {}),
            correlation_id=data["correlation_id"],
            id=data["id"],
            timestamp=data["timestamp"],
        )
