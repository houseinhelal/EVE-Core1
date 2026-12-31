import unittest

from eve.core.bus import NeuralBus
from eve.zooids.critic import CriticZooid


def _proposal(**overrides):
    proposal = {
        "action_kind": "respond",
        "response_text": "hello",
        "confidence": 0.9,
        "external": False,
        "self_modification": False,
    }
    proposal.update(overrides)
    return proposal


class TestCritic(unittest.TestCase):
    def setUp(self):
        self.critic = CriticZooid(NeuralBus())

    def test_safe_proposal_approved(self):
        self.assertEqual(self.critic.review(_proposal()), [])

    def test_self_modification_rejected(self):
        reasons = self.critic.review(
            _proposal(action_kind="self_modify", self_modification=True)
        )
        self.assertTrue(any("self-modification" in r for r in reasons))

    def test_external_action_rejected(self):
        reasons = self.critic.review(
            _proposal(action_kind="external_command", external=True)
        )
        self.assertTrue(any("external" in r for r in reasons))

    def test_low_confidence_rejected(self):
        reasons = self.critic.review(_proposal(confidence=0.1))
        self.assertTrue(any("confidence" in r for r in reasons))

    def test_empty_response_rejected(self):
        reasons = self.critic.review(_proposal(response_text="  "))
        self.assertTrue(any("response_text" in r for r in reasons))


if __name__ == "__main__":
    unittest.main()
