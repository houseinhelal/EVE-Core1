"""v0.14: closing the six gaps."""

import tempfile
import unittest
from pathlib import Path

from eve import fields, understand
from eve.actions import ActionQueue
from eve.daemon import EveDaemon, speak
from eve.gui import ChatController
from eve.live_data import exchange_rate


class GapTests(unittest.TestCase):
    def test_gui_controller_plain_arabic(self):
        controller = ChatController(db_path=":memory:")
        self.assertIn("EVE", controller.greeting())
        self.assertIn("سجلتها مهمة", controller.send("فكرني اشتري كشكول"))

    def test_taught_understanding(self):
        understand.teach("نبهني", "task")
        intent = understand.parse_intent("نبهني ادفع الفاتورة")
        self.assertEqual(intent.kind, "task")
        self.assertEqual(
            understand.parse_intent("ما تنساش تجيب العيش").kind, "task")

    def test_deeper_fields(self):
        self.assertEqual(fields.security_headers({})["present"], 0)
        self.assertGreater(fields.projectile_range(20, 45)["result"], 40)
        self.assertEqual(fields.concrete_volume(2, 2, 0.5)["volume_m3"], 2.0)

    def test_live_data_honest_shape(self):
        report = exchange_rate("USD", "EGP")
        self.assertTrue("rate" in report or "error" in report)

    def test_action_queue_approval_gate(self):
        queue = ActionQueue()
        action_id = queue.propose("write_file", "اكتب ملف", "note.txt\nhello")
        self.assertEqual(len(queue.pending()), 1)
        with tempfile.TemporaryDirectory() as folder:
            result = queue.approve(action_id, workdir=folder)
            self.assertEqual(Path(result["written"]).read_text(), "hello")
        money_id = queue.propose("pay", "ادفع", "100")
        self.assertIn("error", queue.approve(money_id))

    def test_daemon_tick_and_voice_fallback(self):
        daemon = EveDaemon(db_path=":memory:")
        daemon.runtime.handle("/task !مهمة عاجلة")
        notes = daemon.tick()
        self.assertTrue(any("أولوية" in note for note in notes))
        self.assertIn("spoken", speak("اختبار"))


if __name__ == "__main__":
    unittest.main()
