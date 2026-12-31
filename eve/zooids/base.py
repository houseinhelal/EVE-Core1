"""Base class every Zooid shares.

A Zooid only ever talks through the Neural Bus: it subscribes to the
event types it cares about and publishes new typed events in return.
"""

from __future__ import annotations

from eve.core.bus import NeuralBus
from eve.core.events import Event, EventType


class Zooid:
    name: str = "zooid"

    def __init__(self, bus: NeuralBus) -> None:
        self.bus = bus

    def attach(self) -> None:
        """Subscribe this Zooid's handlers. Implemented per Zooid."""
        raise NotImplementedError

    def emit(self, origin: Event, type: EventType, payload: dict) -> Event:
        """Publish the next event in ``origin``'s cycle, from this Zooid."""
        event = origin.derive(type=type, source=self.name, payload=payload)
        self.bus.publish(event)
        return event
