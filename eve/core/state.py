"""Shared colony state: goals, key/value facts, and the outbox.

The outbox is the colony's only "effect" in v0.1: an executed action
appends its response here. There is no uncontrolled external action.
"""

from __future__ import annotations

import threading
from copy import deepcopy
from typing import Any

DEFAULT_GOALS = [
    "respond helpfully to stimuli",
    "stay governed: no action without Critic approval",
    "remember everything, observably",
]


class SharedState:
    def __init__(self, goals: list[str] | None = None) -> None:
        self._lock = threading.Lock()
        self._values: dict[str, Any] = {}
        self._goals: list[str] = list(goals) if goals is not None else list(DEFAULT_GOALS)
        self._outbox: list[str] = []

    @property
    def goals(self) -> list[str]:
        with self._lock:
            return list(self._goals)

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self._values[key] = deepcopy(value)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return deepcopy(self._values.get(key, default))

    def append_outbox(self, message: str) -> None:
        with self._lock:
            self._outbox.append(message)

    @property
    def outbox(self) -> list[str]:
        with self._lock:
            return list(self._outbox)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "goals": list(self._goals),
                "values": deepcopy(self._values),
                "outbox": list(self._outbox),
            }
