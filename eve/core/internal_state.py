"""Measurable adaptive internal state (v0.2).

Energy, curiosity, and uncertainty are engineering mechanisms, not
feelings: each one changes by explicit rules and each one measurably
changes what the colony decides to do (explore vs. exploit, move vs.
rest). Anyone can verify the effect from the event log.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


@dataclass
class InternalState:
    energy: float = 70.0  # 0..100; at 0 the colony stops
    curiosity: float = 0.5  # 0..1; drives exploration
    uncertainty: float = 1.0  # 0..1; falls as the world is mapped

    def __post_init__(self) -> None:
        # Out-of-range or NaN state silently poisoned every later
        # decision (NaN energy made `alive` False yet explore_weight
        # NaN). Clamp finite values, reject non-finite ones.
        for name, low, high in (
            ("energy", 0.0, 100.0),
            ("curiosity", 0.0, 1.0),
            ("uncertainty", 0.0, 1.0),
        ):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number")
            setattr(self, name, _clamp(float(value), low, high))

    def after_step(
        self,
        energy_delta: float,
        collected: int = 0,
        visited_new_cell: bool = False,
    ) -> None:
        if not math.isfinite(energy_delta):
            raise ValueError("energy_delta must be finite")
        self.energy = _clamp(self.energy + energy_delta, 0.0, 100.0)
        # Mapping the world reduces uncertainty; revisiting helps less.
        self.uncertainty = _clamp(
            self.uncertainty - (0.03 if visited_new_cell else 0.01), 0.0, 1.0
        )
        # Curiosity is affordable only with energy to spare; success
        # reinforces it, scarcity suppresses it.
        if self.energy > 50:
            self.curiosity += 0.02
        elif self.energy < 25:
            self.curiosity -= 0.05
        if collected:
            self.curiosity += 0.03
        self.curiosity = _clamp(self.curiosity, 0.05, 0.95)

    @property
    def explore_weight(self) -> float:
        """How strongly the colony currently favours exploration."""
        return self.curiosity * (self.energy / 100.0) * (0.5 + self.uncertainty / 2)

    @property
    def should_explore(self) -> bool:
        return self.explore_weight > 0.22

    @property
    def alive(self) -> bool:
        return self.energy > 0

    def snapshot(self) -> dict:
        return {
            "energy": round(self.energy, 2),
            "curiosity": round(self.curiosity, 4),
            "uncertainty": round(self.uncertainty, 4),
            "explore_weight": round(self.explore_weight, 4),
        }
