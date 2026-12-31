"""Run EVE-Core from the command line.

Examples:
    python -m eve.main
    python -m eve.main "hello colony"
    python -m eve.main --db data/eve.db "hello again"
    python -m eve.main --replay
    python -m eve.main --simulate --seed 42 --steps 100
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from eve.core.colony import Colony
from eve.core.events import Event

DEFAULT_DB = Path("data") / "eve.db"
DEFAULT_STIMULUS = "hello colony"


def _print_event(event: Event) -> None:
    payload = json.dumps(event.payload, ensure_ascii=False, sort_keys=True)
    print(f"[{event.type.value}] {event.source}: {payload}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EVE-Core v0.1 — Minimal Colony")
    parser.add_argument("text", nargs="*", help="stimulus text for one cycle")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="SQLite memory path")
    parser.add_argument(
        "--replay",
        action="store_true",
        help="print the full persisted event log instead of running a cycle",
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        help="run the v0.2 grid-world survival mission",
    )
    parser.add_argument("--seed", type=int, default=42, help="simulation seed")
    parser.add_argument("--steps", type=int, default=100, help="simulation steps")
    args = parser.parse_args(argv)

    if args.simulate:
        from eve.simulation import Simulation

        with Simulation(seed=args.seed, db_path=args.db) as simulation:
            metrics = simulation.run(max_steps=args.steps)
            print(simulation.world.render())
            print()
            for key, value in metrics.to_dict().items():
                print(f"{key}: {value}")
        return 0

    with Colony(db_path=args.db) as colony:
        if args.replay:
            events = colony.replay()
            for event in events:
                _print_event(event)
            print(f"\nReplayed {len(events)} events.")
            print(f"Rebuilt outbox: {colony.rebuild_outbox(events)}")
            return 0

        text = " ".join(args.text).strip() or DEFAULT_STIMULUS
        result = colony.run_cycle(text)
        for event in result.events:
            _print_event(event)
        print()
        if result.response is not None:
            print(f"Response: {result.response}")
        else:
            print("Action blocked by the Critic:")
            for reason in result.blocked_reasons:
                print(f"  - {reason}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
