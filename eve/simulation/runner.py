"""Runs the survival mission and reports measurable outcomes."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from eve.core.bus import NeuralBus
from eve.core.events import Event, EventType
from eve.core.internal_state import InternalState
from eve.core.memory import EventMemory
from eve.environment.grid import GridWorld
from eve.simulation.zooids import (
    WorldActionZooid,
    WorldMemoryZooid,
    WorldPerceptionZooid,
    WorldReasoningZooid,
)
from eve.zooids.critic import CriticZooid


@dataclass
class SimulationMetrics:
    seed: int
    steps_survived: int = 0
    resources_collected: int = 0
    blocked_actions: int = 0
    hazard_hits: int = 0
    cells_visited: int = 0
    final_energy: float = 0.0
    initial_curiosity: float = 0.0
    final_curiosity: float = 0.0
    initial_uncertainty: float = 0.0
    final_uncertainty: float = 0.0
    alive_at_end: bool = True
    positions: list[list[int]] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "seed": self.seed,
            "steps_survived": self.steps_survived,
            "resources_collected": self.resources_collected,
            "blocked_actions": self.blocked_actions,
            "hazard_hits": self.hazard_hits,
            "cells_visited": self.cells_visited,
            "final_energy": round(self.final_energy, 2),
            "curiosity": [round(self.initial_curiosity, 4), round(self.final_curiosity, 4)],
            "uncertainty": [
                round(self.initial_uncertainty, 4),
                round(self.final_uncertainty, 4),
            ],
            "alive_at_end": self.alive_at_end,
        }


class Simulation:
    """One colony, one grid world, governed cycles until energy or
    the step budget runs out. Same seed => same outcome."""

    def __init__(
        self,
        seed: int = 42,
        width: int = 8,
        height: int = 8,
        db_path: str | Path = ":memory:",
        internal: InternalState | None = None,
    ) -> None:
        self.seed = seed
        self.world = GridWorld(width=width, height=height, seed=seed)
        self.internal = internal or InternalState()
        self.bus = NeuralBus()
        self.memory = EventMemory(db_path)
        self._counters = {
            "resources_collected": 0,
            "blocked_actions": 0,
            "hazard_hits": 0,
        }
        self.bus.subscribe_all(lambda event: self.memory.store(event))
        self.memory_zooid = WorldMemoryZooid(self.bus)
        zooids = [
            WorldPerceptionZooid(self.bus),
            self.memory_zooid,
            WorldReasoningZooid(self.bus, self.internal),
            CriticZooid(self.bus),
            WorldActionZooid(self.bus, self.world, self.internal, self._counters),
        ]
        for zooid in zooids:
            zooid.attach()

    def run(self, max_steps: int = 100) -> SimulationMetrics:
        if max_steps < 0:
            raise ValueError("max_steps must be >= 0")
        # Counters describe THIS run; a second run() used to report
        # the first run's totals added on top.
        for key in self._counters:
            self._counters[key] = 0
        metrics = SimulationMetrics(
            seed=self.seed,
            initial_curiosity=self.internal.curiosity,
            initial_uncertainty=self.internal.uncertainty,
        )
        positions = [list(self.world.position)]
        steps = 0
        while steps < max_steps and self.internal.alive:
            stimulus = Event(
                type=EventType.STIMULUS_RECEIVED,
                source="environment",
                payload=self.world.observe(),
            )
            self.bus.publish(stimulus)
            steps += 1
            positions.append(list(self.world.position))

        metrics.steps_survived = steps
        metrics.resources_collected = self._counters["resources_collected"]
        metrics.blocked_actions = self._counters["blocked_actions"]
        metrics.hazard_hits = self._counters["hazard_hits"]
        metrics.cells_visited = len(self.memory_zooid.visited)
        metrics.final_energy = self.internal.energy
        metrics.final_curiosity = self.internal.curiosity
        metrics.final_uncertainty = self.internal.uncertainty
        metrics.alive_at_end = self.internal.alive
        metrics.positions = positions
        return metrics

    def close(self) -> None:
        self.memory.close()

    def __enter__(self) -> "Simulation":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
