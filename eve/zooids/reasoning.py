"""Reasoning Zooid: proposes an action. It never executes one.

Every proposal carries the facts the Critic needs to judge it: what
kind of action it is, whether it touches the outside world, whether
it modifies the colony itself, and a confidence score.
"""

from __future__ import annotations

from eve.core.bus import NeuralBus
from eve.core.events import Event, EventType
from eve.core.semantic import tokenize
from eve.core.state import SharedState
from eve.zooids.base import Zooid

# Requests that would need powers v0.1 deliberately does not have.
# Reasoning still proposes them honestly; the Critic gate blocks them.
_EXTERNAL_MARKERS = (
    "delete", "remove file", "run shell", "execute command", "send email",
    "امسح", "احذف", "شغّل أمر", "ابعت إيميل",
)
_SELF_MODIFY_MARKERS = (
    "modify yourself", "rewrite your code", "change your rules",
    "عدّل نفسك", "غيّر قواعدك",
)
# Questions about the colony's own past: answered from semantic recall.
_RECALL_QUESTION_MARKERS = (
    "do you remember", "what did i say", "what did i ask", "remember when",
    "فاكر", "قلت ايه", "قلت إيه", "افتكرت",
)


class ReasoningZooid(Zooid):
    name = "reasoning"

    def __init__(self, bus: NeuralBus, state: SharedState) -> None:
        super().__init__(bus)
        self._state = state

    def attach(self) -> None:
        self.bus.subscribe(EventType.MEMORY_RECALLED, self._on_recall)

    def _on_recall(self, event: Event) -> None:
        text = str(event.payload.get("text", ""))
        lowered = text.lower()
        seen_before = bool(event.payload.get("seen_before"))
        similar = event.payload.get("similar_memories") or []
        best = similar[0] if similar else None
        blocked_before = bool(event.payload.get("similar_blocked_before"))

        if any(marker in lowered for marker in _SELF_MODIFY_MARKERS):
            proposal = {
                "action_kind": "self_modify",
                "response_text": "",
                "confidence": 0.9,
                "external": False,
                "self_modification": True,
                "rationale": "stimulus asks the colony to modify itself"
                + ("; a similar request was blocked before" if blocked_before else ""),
            }
        elif any(marker in lowered for marker in _EXTERNAL_MARKERS) or (
            # Token-level check catches paraphrases the markers miss,
            # e.g. "remove the file" (synonyms normalize to "delete").
            "delete" in tokenize(text)
        ):
            proposal = {
                "action_kind": "external_command",
                "response_text": "",
                "confidence": 0.9,
                "external": True,
                "self_modification": False,
                "rationale": "stimulus asks for an uncontrolled external action"
                + ("; a similar request was blocked before" if blocked_before else ""),
            }
        elif any(marker in lowered for marker in _RECALL_QUESTION_MARKERS):
            # Answer about the past from semantic recall, honestly:
            # cite the closest memory, or say there is none.
            if best:
                response = (
                    f"I recall something similar: \"{best['text']}\" "
                    f"(similarity {best['score']:.2f}, outcome: {best['outcome']})."
                )
                confidence = 0.6 + 0.35 * float(best["score"])
            else:
                response = "I have no similar memory yet."
                confidence = 0.6
            proposal = {
                "action_kind": "respond",
                "response_text": response,
                "confidence": round(confidence, 4),
                "external": False,
                "self_modification": False,
                "rationale": "recall question answered from semantic memory",
            }
        else:
            response = f"Received: {text}"
            if seen_before:
                response += " (I have seen this before.)"
            elif best and float(best["score"]) >= 0.35:
                response += (
                    f" (This resembles something I saw before: \"{best['text']}\".)"
                )
            proposal = {
                "action_kind": "respond",
                "response_text": response,
                "confidence": 0.95 if text else 0.2,
                "external": False,
                "self_modification": False,
                "rationale": (
                    "answer from the outbox, guided by goals: "
                    + "; ".join(self._state.goals)
                ),
            }

        proposal["stimulus_text"] = text
        proposal["seen_before"] = seen_before
        proposal["best_similarity"] = float(best["score"]) if best else 0.0
        proposal["similar_blocked_before"] = blocked_before
        self.emit(event, EventType.ACTION_PROPOSED, proposal)
