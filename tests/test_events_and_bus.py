import unittest

from eve.core.bus import NeuralBus
from eve.core.events import Event, EventType


class TestEvents(unittest.TestCase):
    def test_event_round_trip(self):
        event = Event(
            type=EventType.STIMULUS_RECEIVED,
            source="test",
            payload={"text": "hi"},
        )
        restored = Event.from_dict(event.to_dict())
        self.assertEqual(restored, event)

    def test_derive_keeps_correlation(self):
        event = Event(type=EventType.STIMULUS_RECEIVED, source="test")
        child = event.derive(EventType.PERCEPTION_CREATED, "perception", {})
        self.assertEqual(child.correlation_id, event.correlation_id)
        self.assertNotEqual(child.id, event.id)

    def test_payload_is_copied(self):
        payload = {"text": "hi"}
        event = Event(
            type=EventType.STIMULUS_RECEIVED, source="test", payload=payload
        )
        payload["text"] = "changed"
        self.assertEqual(event.payload["text"], "hi")

    def test_invalid_event_rejected(self):
        with self.assertRaises(TypeError):
            Event(type="stimulus.received", source="test")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            Event(type=EventType.STIMULUS_RECEIVED, source="  ")


class TestNeuralBus(unittest.TestCase):
    def test_typed_delivery(self):
        bus = NeuralBus()
        seen = []
        bus.subscribe(EventType.STIMULUS_RECEIVED, seen.append)
        bus.publish(Event(type=EventType.STIMULUS_RECEIVED, source="test"))
        bus.publish(Event(type=EventType.PERCEPTION_CREATED, source="test"))
        self.assertEqual(len(seen), 1)

    def test_all_handlers_run_first(self):
        bus = NeuralBus()
        order = []
        bus.subscribe(EventType.STIMULUS_RECEIVED, lambda e: order.append("typed"))
        bus.subscribe_all(lambda e: order.append("all"))
        deliveries = bus.publish(
            Event(type=EventType.STIMULUS_RECEIVED, source="test")
        )
        self.assertEqual(order, ["all", "typed"])
        self.assertEqual(deliveries, 2)

    def test_unsubscribe(self):
        bus = NeuralBus()
        seen = []
        bus.subscribe(EventType.STIMULUS_RECEIVED, seen.append)
        self.assertTrue(bus.unsubscribe(EventType.STIMULUS_RECEIVED, seen.append))
        bus.publish(Event(type=EventType.STIMULUS_RECEIVED, source="test"))
        self.assertEqual(seen, [])


if __name__ == "__main__":
    unittest.main()
