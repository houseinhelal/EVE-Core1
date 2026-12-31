"""The Neural Bus: typed, synchronous publish/subscribe.

Synchronous and fail-fast on purpose for v0.1: when ``publish`` returns,
every subscriber has processed the event, so a whole colony cycle is
finished and observable. A handler that raises propagates to the
publisher instead of failing silently.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Callable

from eve.core.events import Event, EventType

Handler = Callable[[Event], None]


class NeuralBus:
    def __init__(self) -> None:
        self._handlers: dict[EventType, list[Handler]] = defaultdict(list)
        self._all_handlers: list[Handler] = []

    def subscribe(self, event_type: EventType, handler: Handler) -> Handler:
        """Subscribe ``handler`` to one event type. Returns the handler."""
        if handler not in self._handlers[event_type]:
            self._handlers[event_type].append(handler)
        return handler

    def subscribe_all(self, handler: Handler) -> Handler:
        """Subscribe ``handler`` to every event (used for persistence).

        All-handlers run before type-specific handlers, so an event is
        recorded in memory before any Zooid reacts to it.
        """
        if handler not in self._all_handlers:
            self._all_handlers.append(handler)
        return handler

    def unsubscribe(self, event_type: EventType, handler: Handler) -> bool:
        handlers = self._handlers.get(event_type, [])
        if handler in handlers:
            handlers.remove(handler)
            return True
        return False

    def publish(self, event: Event) -> int:
        """Deliver ``event`` to subscribers; return the delivery count."""
        deliveries = 0
        for handler in list(self._all_handlers):
            handler(event)
            deliveries += 1
        for handler in list(self._handlers.get(event.type, [])):
            handler(event)
            deliveries += 1
        return deliveries

    def subscriber_count(self, event_type: EventType) -> int:
        return len(self._all_handlers) + len(self._handlers.get(event_type, []))
