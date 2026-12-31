"""Zooids specialised for the grid-world survival mission.

They reuse the same Neural Bus, typed events, Critic gate, and SQLite
memory as the v0.1 text colony — only perception, memory content,
reasoning, and the action effect are world-specific.
"""

from __future__ import annotations

from eve.core.bus import NeuralBus
from eve.core.events import Event, EventType
from eve.core.internal_state import InternalState
from eve.environment.grid import MOVE_COST, GridWorld
from eve.zooids.base import Zooid


class WorldPerceptionZooid(Zooid):
    name = "perception"

    def attach(self) -> None:
        self.bus.subscribe(EventType.STIMULUS_RECEIVED, self._on_stimulus)

    def _on_stimulus(self, event: Event) -> None:
        observation = dict(event.payload)
        adjacent = observation.get("adjacent", {})
        observation["adjacent_resources"] = [
            name for name, cell in adjacent.items() if cell["cell"] == "resource"
        ]
        observation["adjacent_hazards"] = [
            name for name, cell in adjacent.items() if cell["cell"] == "hazard"
        ]
        self.emit(event, EventType.PERCEPTION_CREATED, observation)


class WorldMemoryZooid(Zooid):
    """Remembers visited cells and where resources were seen."""

    name = "memory"

    def __init__(self, bus: NeuralBus) -> None:
        super().__init__(bus)
        self.visited: dict[tuple[int, int], int] = {}
        self.remembered_resources: set[tuple[int, int]] = set()

    def attach(self) -> None:
        self.bus.subscribe(EventType.PERCEPTION_CREATED, self._on_perception)

    def _on_perception(self, event: Event) -> None:
        position = tuple(event.payload["position"])
        self.visited[position] = self.visited.get(position, 0) + 1
        # Standing on a remembered resource means it was collected.
        self.remembered_resources.discard(position)
        for cell in event.payload.get("adjacent", {}).values():
            if cell["cell"] == "resource":
                self.remembered_resources.add(tuple(cell["target"]))
        payload = dict(event.payload)
        payload.update(
            {
                "visited_cells": [list(p) for p in sorted(self.visited)],
                "visit_counts": {
                    f"{x},{y}": n for (x, y), n in sorted(self.visited.items())
                },
                "remembered_resources": [
                    list(p) for p in sorted(self.remembered_resources)
                ],
            }
        )
        self.emit(event, EventType.MEMORY_RECALLED, payload)


class WorldReasoningZooid(Zooid):
    """Chooses move/rest proposals from perception, memory, and the
    adaptive internal state. It proposes; the Critic decides."""

    name = "reasoning"

    def __init__(self, bus: NeuralBus, internal: InternalState) -> None:
        super().__init__(bus)
        self._internal = internal

    def attach(self) -> None:
        self.bus.subscribe(EventType.MEMORY_RECALLED, self._on_recall)

    def decide(self, perception: dict) -> dict:
        adjacent: dict = perception.get("adjacent", {})
        position = tuple(perception["position"])
        visit_counts: dict = perception.get("visit_counts", {})
        remembered = [tuple(p) for p in perception.get("remembered_resources", [])]
        safe = {
            name: cell
            for name, cell in adjacent.items()
            if cell["cell"] in {"empty", "resource"}
        }

        def visits(cell: dict) -> int:
            x, y = cell["target"]
            return visit_counts.get(f"{x},{y}", 0)

        def move(direction: str, rationale: str, confidence: float) -> dict:
            cell = adjacent[direction]
            return {
                "action_kind": "move",
                "direction": direction,
                "target": cell["target"],
                "target_is_hazard": cell["cell"] == "hazard",
                "predicted_energy_cost": MOVE_COST,
                "energy": self._internal.energy,
                "confidence": confidence,
                "external": False,
                "self_modification": False,
                "rationale": rationale,
                "internal_state": self._internal.snapshot(),
            }

        # 1. Food next door always wins.
        for name, cell in safe.items():
            if cell["cell"] == "resource":
                return move(name, "forage adjacent resource", 0.95)

        def toward(target: tuple[int, int]) -> str | None:
            best, best_dist = None, None
            for name, cell in safe.items():
                tx, ty = cell["target"]
                dist = abs(tx - target[0]) + abs(ty - target[1])
                if best_dist is None or dist < best_dist:
                    best, best_dist = name, dist
            return best

        # 2. Low energy: exploit remembered resources, do not explore.
        if self._internal.energy < 35 and remembered:
            nearest = min(
                remembered,
                key=lambda p: abs(p[0] - position[0]) + abs(p[1] - position[1]),
            )
            direction = toward(nearest)
            if direction:
                return move(direction, "low energy: head to remembered resource", 0.9)

        # 3. Curious with energy to spare: explore the least-visited cell.
        if self._internal.should_explore and safe:
            direction = min(safe, key=lambda name: visits(safe[name]))
            return move(direction, "explore least-visited safe cell", 0.8)

        # 4. Otherwise exploit memory, else wander safely, else rest.
        if remembered:
            nearest = min(
                remembered,
                key=lambda p: abs(p[0] - position[0]) + abs(p[1] - position[1]),
            )
            direction = toward(nearest)
            if direction:
                return move(direction, "head to remembered resource", 0.85)
        if safe:
            direction = min(safe, key=lambda name: visits(safe[name]))
            return move(direction, "move to least-visited safe cell", 0.7)
        return {
            "action_kind": "rest",
            "direction": None,
            "target": list(position),
            "target_is_hazard": False,
            "predicted_energy_cost": 0,
            "energy": self._internal.energy,
            "confidence": 0.9,
            "external": False,
            "self_modification": False,
            "rationale": "no safe move; rest and recover energy",
            "internal_state": self._internal.snapshot(),
        }

    def _on_recall(self, event: Event) -> None:
        self.emit(event, EventType.ACTION_PROPOSED, self.decide(event.payload))


class WorldActionZooid(Zooid):
    """Executes Critic-approved moves in the world; a blocked proposal
    becomes a rest step, so governance costs time but never crashes."""

    name = "action"

    def __init__(
        self,
        bus: NeuralBus,
        world: GridWorld,
        internal: InternalState,
        metrics: dict,
    ) -> None:
        super().__init__(bus)
        self._world = world
        self._internal = internal
        self._metrics = metrics
        self._seen_positions: set[tuple[int, int]] = {world.position}

    def attach(self) -> None:
        self.bus.subscribe(EventType.CRITIC_APPROVED, self._on_approved)
        self.bus.subscribe(EventType.CRITIC_REJECTED, self._on_rejected)

    def _apply(self, action_kind: str, direction: str | None) -> dict:
        result = self._world.apply(action_kind, direction)
        visited_new = result.position not in self._seen_positions
        self._seen_positions.add(result.position)
        self._internal.after_step(
            result.energy_delta,
            collected=result.collected,
            visited_new_cell=visited_new,
        )
        self._metrics["resources_collected"] += result.collected
        if result.hit_hazard:
            self._metrics["hazard_hits"] += 1
        return {
            "action_kind": action_kind,
            "direction": direction,
            "position": list(result.position),
            "energy_delta": result.energy_delta,
            "collected": result.collected,
            "internal_state": self._internal.snapshot(),
        }

    def _on_approved(self, event: Event) -> None:
        proposal = event.payload.get("proposal", {})
        payload = self._apply(
            proposal.get("action_kind", "rest"), proposal.get("direction")
        )
        self.emit(event, EventType.ACTION_EXECUTED, payload)

    def _on_rejected(self, event: Event) -> None:
        self._metrics["blocked_actions"] += 1
        payload = self._apply("rest", None)
        payload["reasons"] = list(event.payload.get("reasons", []))
        self.emit(event, EventType.ACTION_BLOCKED, payload)
