"""Action Zooid: executes only what the Critic approved.

In v0.1 the only effect is appending to the shared outbox. A rejected
proposal produces an observable ``action.blocked`` event and changes
nothing.
"""

from __future__ import annotations

from eve.core.bus import NeuralBus
from eve.core.events import Event, EventType
from eve.core.state import SharedState
from eve.zooids.base import Zooid


class ActionZooid(Zooid):
    name = "action"

    def __init__(self, bus: NeuralBus, state: SharedState) -> None:
        super().__init__(bus)
        self._state = state

    def attach(self) -> None:
        self.bus.subscribe(EventType.CRITIC_APPROVED, self._on_approved)
        self.bus.subscribe(EventType.CRITIC_REJECTED, self._on_rejected)

    def _on_approved(self, event: Event) -> None:
        proposal = event.payload.get("proposal", {})
        kind = proposal.get("action_kind")
        response = str(proposal.get("response_text", ""))
        if kind == "respond":
            self._state.append_outbox(response)
        elif kind == "store_note":
            notes = self._state.get("notes", [])
            notes.append(response)
            self._state.set("notes", notes)
        # "noop" deliberately changes nothing, but is still recorded.
        self.emit(
            event,
            EventType.ACTION_EXECUTED,
            {"action_kind": kind, "response_text": response},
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
