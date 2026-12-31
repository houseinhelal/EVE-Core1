"""Runs one governed guardian cycle over a repository."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from eve.core.bus import NeuralBus
from eve.core.events import Event, EventType
from eve.core.memory import EventMemory
from eve.core.state import SharedState
from eve.guardian.checks import Finding, run_all_checks
from eve.guardian.zooids import (
    GuardianActionZooid,
    GuardianMemoryZooid,
    GuardianPerceptionZooid,
    GuardianReasoningZooid,
)
from eve.zooids.critic import CriticZooid


@dataclass
class GuardianReport:
    healthy: bool
    findings: list[Finding] = field(default_factory=list)
    summary: str = ""
    prior_runs: int = 0
    repeat_finding_paths: list[str] = field(default_factory=list)
    approved: bool = False

    def to_dict(self) -> dict:
        return {
            "healthy": self.healthy,
            "findings": [f.to_dict() for f in self.findings],
            "summary": self.summary,
            "prior_runs": self.prior_runs,
            "repeat_finding_paths": self.repeat_finding_paths,
            "approved": self.approved,
        }


class Guardian:
    def __init__(
        self,
        root: str | Path = ".",
        db_path: str | Path = ":memory:",
        run_tests: bool = True,
    ) -> None:
        self.root = Path(root)
        self.run_tests = run_tests
        self.bus = NeuralBus()
        self.state = SharedState()
        self.memory = EventMemory(db_path)
        self._log: list[Event] = []
        self.bus.subscribe_all(self._record)
        zooids = [
            GuardianPerceptionZooid(self.bus),
            GuardianMemoryZooid(self.bus, self.memory),
            GuardianReasoningZooid(self.bus),
            CriticZooid(self.bus),
            GuardianActionZooid(self.bus, self.state),
        ]
        for zooid in zooids:
            zooid.attach()

    def _record(self, event: Event) -> None:
        self.memory.store(event)
        self._log.append(event)

    def run(self) -> GuardianReport:
        findings = run_all_checks(self.root, run_tests=self.run_tests)
        stimulus = Event(
            type=EventType.STIMULUS_RECEIVED,
            source="environment",
            payload={
                "mission": "guardian",
                "root": str(self.root),
                "findings": [f.to_dict() for f in findings],
            },
        )
        self.bus.publish(stimulus)
        events = [e for e in self._log if e.correlation_id == stimulus.correlation_id]
        report = GuardianReport(
            healthy=not any(f.severity == "error" for f in findings),
            findings=findings,
        )
        for event in events:
            if event.type is EventType.MEMORY_RECALLED:
                report.prior_runs = event.payload.get("prior_guardian_runs", 0)
                report.repeat_finding_paths = event.payload.get(
                    "repeat_finding_paths", []
                )
            elif event.type is EventType.ACTION_EXECUTED:
                report.approved = True
                report.summary = event.payload.get("response_text", "")
        return report

    def close(self) -> None:
        self.memory.close()

    def __enter__(self) -> "Guardian":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
