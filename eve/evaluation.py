"""Longer evaluation: the adaptive colony vs a no-memory baseline.

Claims about adaptation need a comparison. The baseline is a random
walker in the same grid world with the same energy rules, but no
memory, no internal state, and no Critic. Both run the same seeds for
the same step budget; the report is plain averages anyone can rerun.

Deterministic and zero budget: standard library only.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from eve.environment.grid import DIRECTIONS, GridWorld
from eve.simulation.runner import Simulation


@dataclass
class AgentResult:
    steps_survived: int
    resources_collected: int
    hazard_hits: int
    cells_visited: int
    final_energy: float
    alive_at_end: bool


def run_baseline(seed: int, max_steps: int = 200) -> AgentResult:
    """Random walker: same world and energy rules, nothing else."""
    world = GridWorld(seed=seed)
    rng = random.Random(seed + 10_000)
    energy = 70.0
    collected = hazards = steps = 0
    visited = {world.position}
    while steps < max_steps and energy > 0:
        direction = rng.choice(sorted(DIRECTIONS))
        result = world.apply("move", direction)
        energy = max(0.0, min(100.0, energy + result.energy_delta))
        collected += result.collected
        hazards += int(result.hit_hazard)
        visited.add(world.position)
        steps += 1
    return AgentResult(steps, collected, hazards, len(visited), energy, energy > 0)


def run_colony(seed: int, max_steps: int = 200) -> AgentResult:
    with Simulation(seed=seed) as simulation:
        m = simulation.run(max_steps=max_steps)
    return AgentResult(
        m.steps_survived, m.resources_collected, m.hazard_hits,
        m.cells_visited, m.final_energy, m.alive_at_end,
    )


def _average(results: list[AgentResult]) -> dict:
    n = len(results) or 1
    return {
        "runs": len(results),
        "avg_steps_survived": round(sum(r.steps_survived for r in results) / n, 2),
        "avg_resources": round(sum(r.resources_collected for r in results) / n, 2),
        "avg_hazard_hits": round(sum(r.hazard_hits for r in results) / n, 2),
        "avg_cells_visited": round(sum(r.cells_visited for r in results) / n, 2),
        "avg_final_energy": round(sum(r.final_energy for r in results) / n, 2),
        "survival_rate": round(sum(r.alive_at_end for r in results) / n, 4),
    }


def evaluate(seeds: range | list[int] = range(20), max_steps: int = 200) -> dict:
    """Colony vs baseline over many seeds. Same seeds, same budget."""
    seeds = list(seeds)
    if not seeds:
        raise ValueError("evaluation needs at least one seed")
    if max_steps < 0:
        raise ValueError("max_steps must be >= 0")
    colony = _average([run_colony(seed, max_steps) for seed in seeds])
    baseline = _average([run_baseline(seed, max_steps) for seed in seeds])
    return {
        "seeds": len(seeds),
        "max_steps": max_steps,
        "colony": colony,
        "baseline_random_walker": baseline,
        "colony_resource_advantage": round(
            colony["avg_resources"] - baseline["avg_resources"], 2
        ),
    }
