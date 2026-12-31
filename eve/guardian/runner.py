"""Runs one governed guardian cycle over a repository."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from eve.core.bus import NeuralBus
from eve.core.events import Event, EventType
from eve.core.memory import EventMemory
from eve.core.state import SharedState
from eve.guardian.checks import Finding, run_all_checks
from eve.guardian.proposal import Proposal, build_proposal, write_proposal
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
    proposal: Proposal | None = None
    proposal_approved: bool = False
    proposal_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "healthy": self.healthy,
            "findings": [f.to_dict() for f in self.findings],
            "summary": self.summary,
            "prior_runs": self.prior_runs,
            "repeat_finding_paths": self.repeat_finding_paths,
            "approved": self.approved,
            "proposal": self.proposal.to_dict() if self.proposal else None,
            "proposal_approved": self.proposal_approved,
            "proposal_files": list(self.proposal_files),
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

    def run(
        self, propose_pr: bool = False, proposal_dir: str | Path = "data"
    ) -> GuardianReport:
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
        if propose_pr:
            proposal = build_proposal(findings, root=self.root)
            if proposal is not None:
                report.proposal = proposal
                # The Critic gate decides whether this proposal may
                # be published; merging stays a human decision.
                reasons = CriticZooid(self.bus).review(proposal.critic_payload())
                report.proposal_approved = not reasons
                if report.proposal_approved:
                    json_path, md_path = write_proposal(proposal, proposal_dir)
                    report.proposal_files = [str(json_path), str(md_path)]
        return report

    def close(self) -> None:
        self.memory.close()

    def __enter__(self) -> "Guardian":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
