"""Guardian Zooids: perceive check results, recall past runs,
propose a report, and let the Critic gate it. The guardian never
modifies code itself in v0.3 — it proposes, a human decides."""

from __future__ import annotations

from eve.core.bus import NeuralBus
from eve.core.events import Event, EventType
from eve.core.memory import EventMemory
from eve.core.state import SharedState
from eve.zooids.base import Zooid


class GuardianPerceptionZooid(Zooid):
    name = "perception"

    def attach(self) -> None:
        self.bus.subscribe(EventType.STIMULUS_RECEIVED, self._on_stimulus)

    def _on_stimulus(self, event: Event) -> None:
        findings = event.payload.get("findings", [])
        payload = dict(event.payload)
        payload.update(
            {
                "error_count": sum(1 for f in findings if f["severity"] == "error"),
                "warning_count": sum(
                    1 for f in findings if f["severity"] == "warning"
                ),
            }
        )
        self.emit(event, EventType.PERCEPTION_CREATED, payload)


class GuardianMemoryZooid(Zooid):
    """Recalls how many guardian runs happened before, and whether
    the same paths keep producing findings (a measurable trend)."""

    name = "memory"

    def __init__(self, bus: NeuralBus, memory: EventMemory) -> None:
        super().__init__(bus)
        self._memory = memory

    def attach(self) -> None:
        self.bus.subscribe(EventType.PERCEPTION_CREATED, self._on_perception)

    def _on_perception(self, event: Event) -> None:
        past = [
            e
            for e in self._memory.load_all()
            if e.type is EventType.ACTION_PROPOSED
            and e.payload.get("mission") == "guardian"
            and e.correlation_id != event.correlation_id
        ]
        current_paths = {f["path"] for f in event.payload.get("findings", [])}
        repeat_paths = sorted(
            {
                f["path"]
                for e in past
                for f in e.payload.get("findings", [])
                if f["path"] in current_paths
            }
        )
        payload = dict(event.payload)
        payload.update(
            {"prior_guardian_runs": len(past), "repeat_finding_paths": repeat_paths}
        )
        self.emit(event, EventType.MEMORY_RECALLED, payload)


class GuardianReasoningZooid(Zooid):
    name = "reasoning"

    def attach(self) -> None:
        self.bus.subscribe(EventType.MEMORY_RECALLED, self._on_recall)

    def _on_recall(self, event: Event) -> None:
        errors = event.payload.get("error_count", 0)
        warnings = event.payload.get("warning_count", 0)
        findings = event.payload.get("findings", [])
        if errors or warnings:
            summary = (
                f"Guardian report: {errors} error(s), {warnings} warning(s). "
                + " ".join(
                    f"[{f['severity']}] {f['path']}: {f['message']} "
                    f"-> {f['suggestion']}."
                    for f in findings
                )
            )
            proposal = {
                "mission": "guardian",
                "action_kind": "report",
                "response_text": summary,
                "confidence": 0.95 if errors else 0.85,
                "external": False,
                "self_modification": False,
                "rationale": "report findings for a human to act on; "
                "the guardian does not modify code itself",
                "findings": findings,
            }
        else:
            proposal = {
                "mission": "guardian",
                "action_kind": "noop",
                "response_text": "Guardian report: repository is healthy.",
                "confidence": 0.95,
                "external": False,
                "self_modification": False,
                "rationale": "all checks passed; nothing to propose",
                "findings": [],
            }
        self.emit(event, EventType.ACTION_PROPOSED, proposal)


class GuardianActionZooid(Zooid):
    name = "action"

    def __init__(self, bus: NeuralBus, state: SharedState) -> None:
        super().__init__(bus)
        self._state = state

    def attach(self) -> None:
        self.bus.subscribe(EventType.CRITIC_APPROVED, self._on_approved)
        self.bus.subscribe(EventType.CRITIC_REJECTED, self._on_rejected)

    def _on_approved(self, event: Event) -> None:
        proposal = event.payload.get("proposal", {})
        report = str(proposal.get("response_text", ""))
        self._state.set("last_guardian_report", report)
        self._state.append_outbox(report)
        self.emit(
            event,
            EventType.ACTION_EXECUTED,
            {"action_kind": proposal.get("action_kind"), "response_text": report},
        )

    def _on_rejected(self, event: Event) -> None:
        self.emit(
            event,
            EventType.ACTION_BLOCKED,
            {
                "action_kind": event.payload.get("proposal", {}).get("action_kind"),
                "reasons": list(event.payload.get("reasons", [])),
            },
        )
