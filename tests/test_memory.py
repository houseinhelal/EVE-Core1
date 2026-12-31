import tempfile
import unittest
from pathlib import Path

from eve.core.events import Event, EventType
from eve.core.memory import EventMemory


def _event(text="hi"):
    return Event(
        type=EventType.STIMULUS_RECEIVED, source="test", payload={"text": text}
    )


class TestEventMemory(unittest.TestCase):
    def test_store_and_replay_in_order(self):
        with EventMemory(":memory:") as memory:
            first, second = _event("one"), _event("two")
            memory.store(first)
            memory.store(second)
            self.assertEqual(memory.load_all(), [first, second])
            self.assertEqual(memory.count(), 2)

    def test_storing_same_event_twice_is_idempotent(self):
        with EventMemory(":memory:") as memory:
            event = _event()
            seq1 = memory.store(event)
            seq2 = memory.store(event)
            self.assertEqual(seq1, seq2)
            self.assertEqual(memory.count(), 1)

    def test_persistence_across_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "eve.db"
            with EventMemory(db) as memory:
                memory.store(_event("remember me"))
            with EventMemory(db) as memory:
                events = memory.load_all()
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0].payload["text"], "remember me")
                self.assertEqual(
                    memory.find_text("remember", EventType.STIMULUS_RECEIVED), 1
                )


if __name__ == "__main__":
    unittest.main()
