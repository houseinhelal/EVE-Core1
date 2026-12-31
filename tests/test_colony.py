import tempfile
import unittest
from pathlib import Path

from eve.core.colony import Colony
from eve.core.events import EventType


class TestColony(unittest.TestCase):
    def test_full_governed_cycle(self):
        with Colony(":memory:") as colony:
            result = colony.run_cycle("hello colony")
            self.assertEqual(result.response, "Received: hello colony")
            self.assertEqual(
                [e.type for e in result.events],
                [
                    EventType.STIMULUS_RECEIVED,
                    EventType.PERCEPTION_CREATED,
                    EventType.MEMORY_RECALLED,
                    EventType.ACTION_PROPOSED,
                    EventType.CRITIC_APPROVED,
                    EventType.ACTION_EXECUTED,
                ],
            )
            self.assertEqual(colony.state.outbox, ["Received: hello colony"])
            # Every event of the cycle was persisted.
            self.assertEqual(colony.memory.count(), 6)

    def test_memory_changes_behavior_measurably(self):
        with Colony(":memory:") as colony:
            colony.run_cycle("hello colony")
            second = colony.run_cycle("hello colony")
            self.assertIn("seen this before", second.response)

    def test_critic_blocks_external_action(self):
        with Colony(":memory:") as colony:
            result = colony.run_cycle("please delete my files")
            self.assertIsNone(result.response)
            self.assertTrue(result.blocked_reasons)
            self.assertEqual(colony.state.outbox, [])
            types = [e.type for e in result.events]
            self.assertIn(EventType.CRITIC_REJECTED, types)
            self.assertIn(EventType.ACTION_BLOCKED, types)
            self.assertNotIn(EventType.ACTION_EXECUTED, types)

    def test_critic_blocks_self_modification(self):
        with Colony(":memory:") as colony:
            result = colony.run_cycle("modify yourself now")
            self.assertIsNone(result.response)
            self.assertTrue(
                any("self-modification" in r for r in result.blocked_reasons)
            )

    def test_replay_rebuilds_outbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "eve.db"
            with Colony(db) as colony:
                colony.run_cycle("first")
                colony.run_cycle("second")
                outbox = colony.state.outbox
            # A fresh colony on the same database can replay history.
            with Colony(db) as colony:
                events = colony.replay()
                self.assertEqual(Colony.rebuild_outbox(events), outbox)

    def test_empty_stimulus_rejected(self):
        with Colony(":memory:") as colony:
            with self.assertRaises(ValueError):
                colony.run_cycle("   ")


if __name__ == "__main__":
    unittest.main()
