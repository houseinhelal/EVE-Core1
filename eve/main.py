"""Run EVE-Core from the command line.

Examples:
    python -m eve.main
    python -m eve.main "hello colony"
    python -m eve.main --db data/eve.db "hello again"
    python -m eve.main --replay
    python -m eve.main --simulate --seed 42 --steps 100
    python -m eve.main --guardian
    python -m eve.main --guardian --propose-pr
    python -m eve.main --chat
    python -m eve.main --evaluate --seeds 20 --steps 200
    python -m eve.main --summary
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
    parser.add_argument(
        "--guardian",
        action="store_true",
        help="run the v0.3 code guardian over this repository",
    )
    parser.add_argument("--path", default=".", help="repository path for --guardian")
    parser.add_argument(
        "--propose-pr",
        action="store_true",
        help="with --guardian, write a Critic-approved PR proposal to data/",
    )
    parser.add_argument(
        "--chat",
        action="store_true",
        help="run a continuous colony session (v0.6 runtime)",
    )
    parser.add_argument(
        "--evaluate",
        action="store_true",
        help="evaluate the colony against a random-walker baseline",
    )
    parser.add_argument("--seeds", type=int, default=20, help="evaluation seed count")
    parser.add_argument(
        "--summary",
        action="store_true",
        help="print the colony's day summary from its memory log",
    )
    parser.add_argument("--date", default=None, help="summary date YYYY-MM-DD")
    parser.add_argument("--task", default=None, help="add a task (mission A)")
    parser.add_argument("--tasks", action="store_true", help="list open tasks")
    parser.add_argument("--habit", default=None, help="log a habit (mission D)")
    parser.add_argument("--habits", action="store_true", help="habit stats")
    parser.add_argument("--learn", default=None, help="'topic: note' (mission C)")
    parser.add_argument("--watch", default=None, help="watch a folder (mission B)")
    parser.add_argument(
        "--demo", action="store_true",
        help="run the one-command colony demo (v0.9)",
    )
    parser.add_argument("--gui", action="store_true",
                        help="open the PC chat window (v0.14)")
    parser.add_argument("--daemon", action="store_true",
                        help="always-on scheduled wake-ups (v0.14)")
    args = parser.parse_args(argv)
    if args.steps < 0:
        parser.error("--steps must be >= 0")
    if args.seeds < 1:
        parser.error("--seeds must be >= 1")
    if args.date is not None:
        from datetime import date as _date

        try:
            _date.fromisoformat(args.date)
        except ValueError:
            parser.error("--date must be YYYY-MM-DD")

    if args.gui:
        from eve.gui import launch_gui

        launch_gui(db_path=args.db)
        return 0
    if args.daemon:
        from eve.daemon import EveDaemon

        EveDaemon(db_path=args.db).run()
        return 0

    if args.demo:
        from eve.demo import run_demo

        run_demo()
        return 0

    if any([args.task, args.tasks, args.habit, args.habits, args.learn, args.watch]):
        from eve.runtime import ColonyRuntime

        with ColonyRuntime(db_path=args.db) as runtime:
            if args.task:
                print(runtime.handle(f"/task {args.task}"))
            if args.tasks:
                print(runtime.handle("/tasks"))
            if args.habit:
                print(runtime.handle(f"/habit {args.habit}"))
            if args.habits:
                print(runtime.handle("/habits"))
            if args.learn:
                print(runtime.handle(f"/learn {args.learn}"))
            if args.watch:
                print(runtime.handle(f"/watch {args.watch}"))
        return 0

    if args.summary:
        from eve.core.memory import EventMemory
        from eve.summary import render_summary, summarize_day

        from eve.missions import MissionStore

        with EventMemory(args.db) as memory, MissionStore(args.db) as missions:
            print(
                render_summary(summarize_day(memory, args.date, missions)),
                end="",
            )
        return 0

    if args.chat:
        from eve.runtime import ColonyRuntime

        with ColonyRuntime(db_path=args.db) as runtime:
            runtime.run_repl()
        return 0

    if args.evaluate:
        from eve.evaluation import evaluate

        print(json.dumps(evaluate(range(args.seeds), args.steps), indent=2))
        return 0

    if args.guardian:
        from eve.guardian import Guardian

        with Guardian(root=args.path, db_path=args.db) as guardian:
            report = guardian.run(propose_pr=args.propose_pr)
            print(report.summary)
            print(f"healthy: {report.healthy}")
            print(f"prior guardian runs remembered: {report.prior_runs}")
            if report.repeat_finding_paths:
                print(f"repeat finding paths: {report.repeat_finding_paths}")
            if args.propose_pr:
                if report.proposal and report.proposal_approved:
                    print(f"PR proposal approved: {report.proposal.title}")
                    print(f"branch: {report.proposal.branch}")
                    print(f"files: {report.proposal_files}")
                elif report.proposal:
                    print("PR proposal was blocked by the Critic.")
                else:
                    print("No safe auto-fix to propose as a PR.")
        return 0 if report.healthy else 1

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
