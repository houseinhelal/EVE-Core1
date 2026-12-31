"""Critic Zooid: the explicit gate before any action.

No proposal reaches the Action Zooid without passing here, and every
verdict — approval or rejection, with reasons — is recorded as an
event. The rules encode the v0.1 blueprint: no self-modification, no
uncontrolled external action, only known internal action kinds.
"""

from __future__ import annotations

from eve.core.events import Event, EventType
from eve.zooids.base import Zooid

ALLOWED_ACTION_KINDS = frozenset(
    {"respond", "store_note", "noop", "move", "rest", "report",
     "propose_pr", "mission"}
)
MIN_CONFIDENCE = 0.5


class CriticZooid(Zooid):
    name = "critic"

    def attach(self) -> None:
        self.bus.subscribe(EventType.ACTION_PROPOSED, self._on_proposal)

    def review(self, proposal: dict) -> list[str]:
        """Return rejection reasons; an empty list means approved."""
        reasons: list[str] = []
        if proposal.get("self_modification"):
            reasons.append("self-modification is not allowed in v0.1")
        if proposal.get("external"):
            reasons.append("uncontrolled external action is not allowed in v0.1")
        kind = proposal.get("action_kind")
        if kind not in ALLOWED_ACTION_KINDS:
            reasons.append(f"action kind {kind!r} is not in the allowed set")
        confidence = proposal.get("confidence", 0)
        if not isinstance(confidence, (int, float)) or confidence < MIN_CONFIDENCE:
            reasons.append(f"confidence {confidence!r} is below {MIN_CONFIDENCE}")
        if kind == "respond" and not str(proposal.get("response_text", "")).strip():
            reasons.append("a respond action needs a non-empty response_text")
        if kind == "move":
            if proposal.get("direction") not in {"north", "south", "west", "east"}:
                reasons.append("a move action needs a valid direction")
            if proposal.get("target_is_hazard"):
                reasons.append("moving into a hazard is not allowed")
            cost = proposal.get("predicted_energy_cost", 0)
            energy = proposal.get("energy")
            if isinstance(energy, (int, float)) and cost > energy:
                reasons.append("predicted energy cost exceeds current energy")
        if kind == "mission":
            if proposal.get("mission") not in {
                "tasks", "watcher", "journal", "habits"
            }:
                reasons.append(
                    f"unknown mission {proposal.get('mission')!r}"
                )
            if not str(proposal.get("response_text", "")).strip():
                reasons.append("a mission action needs a description")
        if kind == "propose_pr":
            paths = proposal.get("changed_paths") or []
            if not paths:
                reasons.append("a PR proposal needs at least one changed file")
            for path in paths:
                if path.startswith(".github/workflows/"):
                    reasons.append(
                        f"guardian proposals may not touch workflows: {path}"
                    )
                elif not (path.startswith("docs/") or path == "README.md"):
                    reasons.append(
                        f"guardian proposals may only touch docs: {path}"
                    )
        return reasons

    def _on_proposal(self, event: Event) -> None:
        reasons = self.review(event.payload)
        if reasons:
            self.emit(
                event,
                EventType.CRITIC_REJECTED,
                {"proposal": dict(event.payload), "reasons": reasons},
            )
        else:
            self.emit(
                event,
                EventType.CRITIC_APPROVED,
                {"proposal": dict(event.payload), "reasons": []},
            )
