"""The specialized Zooids of the colony.

Exports are lazy (PEP 562): eagerly importing every Zooid here created
a circular import (zooids -> core.bus -> core package -> colony ->
zooids.action) that crashed ``import eve.zooids.critic`` when it was
the first EVE import. Submodule imports stay cheap and order-free.
"""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS = {
    "ActionZooid": "eve.zooids.action",
    "CriticZooid": "eve.zooids.critic",
    "MemoryZooid": "eve.zooids.memory",
    "PerceptionZooid": "eve.zooids.perception",
    "ReasoningZooid": "eve.zooids.reasoning",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        return getattr(importlib.import_module(_EXPORTS[name]), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(__all__)
