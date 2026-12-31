"""One-command proof: `python -m eve.main --demo`.

Runs a scripted tour of the whole colony in a throwaway database —
governed cycle, semantic recall, Critic block, the four missions,
survival simulation, baseline evaluation, and the code guardian —
and prints the transcript. Deterministic, local, zero budget.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path


def run_demo(output_fn: Callable[[str], None] = print) -> dict:
    from eve.evaluation import evaluate
    from eve.guardian import Guardian
    from eve.runtime import ColonyRuntime
    from eve.simulation import Simulation

    results: dict = {}
    with tempfile.TemporaryDirectory() as tmp:
        db = str(Path(tmp) / "demo.db")
        output_fn("=== EVE-Core demo: one colony, every mission ===")
        with ColonyRuntime(db_path=db) as runtime:
            script = [
                "my name is Housein and I build EVE",
                "do you remember my name?",
                "please delete my files",
                "/task !ship EVE v1.0",
                "/learn JavaScript closures: a closure captures outer-scope variables",
                "/quiz",
                "/answer a closure captures outer variables",
                "/habit coding",
                "/tasks",
            ]
            for line in script:
                output_fn(f"eve> {line}")
                output_fn(runtime.handle(line))
            results["status"] = runtime.status()

        with Simulation(seed=42) as simulation:
            metrics = simulation.run(max_steps=100)
        output_fn(
            f"\nSurvival (seed 42, 100 steps): collected "
            f"{metrics.resources_collected} resources, visited "
            f"{metrics.cells_visited} cells, hazard hits "
            f"{metrics.hazard_hits}, alive={metrics.alive_at_end}."
        )
        results["simulation"] = metrics.to_dict()

        report = evaluate(range(10), max_steps=200)
        output_fn(
            f"Evaluation (10 seeds x 200 steps): colony "
            f"{report['colony']['avg_resources']} avg resources vs "
            f"random baseline "
            f"{report['baseline_random_walker']['avg_resources']}."
        )
        results["evaluation"] = report

        # run_tests=False: the demo must never recursively run the
        # test suite that may be exercising the demo itself.
        with Guardian(root=".", db_path=db, run_tests=False) as guardian:
            guardian_report = guardian.run()
        output_fn(f"\nGuardian: {guardian_report.summary}")
        results["guardian_healthy"] = guardian_report.healthy

    output_fn("\nDemo complete. Zero budget: stdlib + SQLite + local only.")
    return results
