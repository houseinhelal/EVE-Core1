"""Core colony machinery: events, Neural Bus, shared state, memory.

Exports are lazy (PEP 562) so importing a leaf module such as
``eve.core.bus`` never drags in the Colony (and its Zooids) and cannot
deadlock on a circular import depending on which module loads first.
"""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS = {
    "NeuralBus": "eve.core.bus",
    "Colony": "eve.core.colony",
    "CycleResult": "eve.core.colony",
    "Event": "eve.core.events",
    "EventType": "eve.core.events",
    "EventMemory": "eve.core.memory",
    "SharedState": "eve.core.state",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        return getattr(importlib.import_module(_EXPORTS[name]), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(__all__)
