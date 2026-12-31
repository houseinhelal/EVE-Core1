"""Continuous operation: the colony lives between stimuli.

Until v0.5 EVE ran one CLI cycle and stopped. The runtime keeps one
colony alive for a whole session: stimuli arrive over time, memory and
semantic recall accumulate, and the session can report its own status
from the persisted log. Every stimulus still passes the full governed
cycle and the Critic gate — continuity changes lifetime, not governance.

Local and zero budget: a stdin/stdout session, no server, no service.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from eve.core.colony import Colony
from eve.core.events import EventType

_COMMANDS = ("/status", "/memory", "/summary", "/help", "/quit", "/exit")


@dataclass
class SessionStats:
    cycles: int = 0
    executed: int = 0
    blocked: int = 0
    started_at: float = field(default_factory=time.monotonic)

    @property
    def uptime_seconds(self) -> float:
        return time.monotonic() - self.started_at


class ColonyRuntime:
    """One living colony session over a persistent memory database."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.colony = Colony(db_path=db_path)
        self.stats = SessionStats()

    def handle(self, text: str) -> str:
        """Process one line: a session command or a governed stimulus."""
        line = text.strip()
        if not line:
            return ""
        if line.startswith("/"):
            return self._command(line.lower())
        result = self.colony.run_cycle(line)
        self.stats.cycles += 1
        if result.response is not None:
            self.stats.executed += 1
            return result.response
        self.stats.blocked += 1
        reasons = "; ".join(result.blocked_reasons) or "no reason recorded"
        return f"Blocked by the Critic: {reasons}"

    def _command(self, command: str) -> str:
        if command == "/status":
            s = self.status()
            return (
                f"uptime {s['uptime_seconds']:.0f}s | cycles {s['cycles']} "
                f"(executed {s['executed']}, blocked {s['blocked']}) | "
                f"events remembered {s['events_remembered']} | "
                f"stimuli remembered {s['stimuli_remembered']}"
            )
        if command == "/memory":
            stimuli = [
                str(e.payload.get("text", ""))
                for e in self.colony.memory.load_all()
                if e.type is EventType.STIMULUS_RECEIVED
            ]
            if not stimuli:
                return "No stimuli remembered yet."
            return "\n".join(f"- {text}" for text in stimuli[-10:])
        if command == "/summary":
            from eve.summary import render_summary, summarize_day

            return render_summary(summarize_day(self.colony.memory)).rstrip()
        if command in ("/quit", "/exit"):
            return "Session ended. Memory persists in the database."
        return "Commands: " + ", ".join(_COMMANDS) + " — anything else is a stimulus."

    def status(self) -> dict:
        memory = self.colony.memory
        return {
            "uptime_seconds": round(self.stats.uptime_seconds, 2),
            "cycles": self.stats.cycles,
            "executed": self.stats.executed,
            "blocked": self.stats.blocked,
            "events_remembered": memory.count(),
            "stimuli_remembered": memory.count_by_type(EventType.STIMULUS_RECEIVED),
        }

    def run_repl(
        self,
        input_fn: Callable[[str], str] = input,
        output_fn: Callable[[str], None] = print,
    ) -> SessionStats:
        """Interactive session loop; injectable I/O keeps it testable."""
        output_fn("EVE colony session — type a stimulus, /help, or /quit.")
        while True:
            try:
                line = input_fn("eve> ")
            except (EOFError, KeyboardInterrupt):
                output_fn(self._command("/quit"))
                break
            reply = self.handle(line)
            if reply:
                output_fn(reply)
            if line.strip().lower() in ("/quit", "/exit"):
                break
        return self.stats

    def close(self) -> None:
        self.colony.close()

    def __enter__(self) -> "ColonyRuntime":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
