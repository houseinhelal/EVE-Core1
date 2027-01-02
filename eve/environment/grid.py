"""A small deterministic grid world: resources, hazards, walls.

This is EVE's first environment (v0.2). It is deliberately simple and
fully deterministic for a given seed, so colony behavior in it is
measurable and replayable: same seed, same world, same outcome.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

DIRECTIONS: dict[str, tuple[int, int]] = {
    "north": (0, -1),
    "south": (0, 1),
    "west": (-1, 0),
    "east": (1, 0),
}

MOVE_COST = 3
REST_GAIN = 3
RESOURCE_GAIN = 10
HAZARD_COST = 10


@dataclass
class StepResult:
    position: tuple[int, int]
    energy_delta: int
    collected: int = 0
    moved: bool = False
    hit_hazard: bool = False


class GridWorld:
    def __init__(
        self,
        width: int = 8,
        height: int = 8,
        seed: int = 42,
        resource_count: int = 10,
        hazard_count: int = 6,
        start: tuple[int, int] = (0, 0),
    ) -> None:
        if width < 2 or height < 2:
            raise ValueError("grid must be at least 2x2")
        if width * height > 1_000_000:
            raise ValueError("grid too large for a local simulation")
        if not (0 <= start[0] < width and 0 <= start[1] < height):
            raise ValueError(f"start {start} is outside the grid")
        # Negative counts sliced from the end: resource_count=-1
        # silently filled almost every cell with resources.
        if resource_count < 0 or hazard_count < 0:
            raise ValueError("resource/hazard counts must be >= 0")
        if resource_count + hazard_count > width * height - 1:
            raise ValueError("more resources+hazards than free cells")
        self.width = width
        self.height = height
        self.position = start
        self._rng = random.Random(seed)
        cells = [
            (x, y)
            for x in range(width)
            for y in range(height)
            if (x, y) != start
        ]
        self._rng.shuffle(cells)
        self.resources: set[tuple[int, int]] = set(cells[:resource_count])
        self.hazards: set[tuple[int, int]] = set(
            cells[resource_count : resource_count + hazard_count]
        )

    def in_bounds(self, pos: tuple[int, int]) -> bool:
        x, y = pos
        return 0 <= x < self.width and 0 <= y < self.height

    def cell_type(self, pos: tuple[int, int]) -> str:
        if not self.in_bounds(pos):
            return "wall"
        if pos in self.hazards:
            return "hazard"
        if pos in self.resources:
            return "resource"
        return "empty"

    def adjacent(self) -> dict[str, dict]:
        """What the colony can perceive: the four neighbouring cells."""
        result: dict[str, dict] = {}
        x, y = self.position
        for name, (dx, dy) in DIRECTIONS.items():
            target = (x + dx, y + dy)
            result[name] = {
                "target": list(target),
                "cell": self.cell_type(target),
            }
        return result

    def observe(self) -> dict:
        return {
            "kind": "observation",
            "position": list(self.position),
            "adjacent": self.adjacent(),
            "resources_remaining": len(self.resources),
            "width": self.width,
            "height": self.height,
        }

    def apply(self, action_kind: str, direction: str | None = None) -> StepResult:
        """Apply an approved action. Hazards/walls never actually move
        the colony (the Critic should have blocked them); they cost
        energy instead, so a gate failure is measurable, not fatal."""
        if action_kind == "rest":
            return StepResult(self.position, REST_GAIN)
        if action_kind != "move" or direction not in DIRECTIONS:
            raise ValueError(f"unknown action {action_kind!r}/{direction!r}")
        dx, dy = DIRECTIONS[direction]
        target = (self.position[0] + dx, self.position[1] + dy)
        cell = self.cell_type(target)
        if cell == "wall":
            return StepResult(self.position, -1)
        if cell == "hazard":
            return StepResult(self.position, -HAZARD_COST, hit_hazard=True)
        self.position = target
        if cell == "resource":
            self.resources.discard(target)
            self._respawn_resource()
            return StepResult(
                target, RESOURCE_GAIN - MOVE_COST, collected=1, moved=True
            )
        return StepResult(target, -MOVE_COST, moved=True)

    def _respawn_resource(self) -> None:
        empty = [
            (x, y)
            for x in range(self.width)
            for y in range(self.height)
            if (x, y) != self.position
            and (x, y) not in self.resources
            and (x, y) not in self.hazards
        ]
        if empty:
            self.resources.add(self._rng.choice(empty))

    def render(self) -> str:
        rows = []
        for y in range(self.height):
            row = []
            for x in range(self.width):
                if (x, y) == self.position:
                    row.append("E")
                elif (x, y) in self.resources:
                    row.append("*")
                elif (x, y) in self.hazards:
                    row.append("#")
                else:
                    row.append(".")
            rows.append(" ".join(row))
        return "\n".join(rows)
