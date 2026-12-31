"""v0.20: digital income operator, delegated but governed."""

import unittest

from eve import digital_income
from eve.runtime import ColonyRuntime


class DigitalIncomeTests(unittest.TestCase):
    def test_plan_calendar_simulation(self):
        plan = digital_income.channel_plan("المونتاج")
        self.assertEqual(len(plan["pillars"]), 3)
        self.assertEqual(len(digital_income.content_calendar("x")), 7)
        sim = digital_income.simulate_channel()
        self.assertIn("مفيش ضمان", sim["verdict"])

    def test_operator_and_delegation_limits(self):
        op = digital_income.IncomeOperator()
        op.add_offer("شركة", "منتج", 0.2, "https://example.com/?ref=housein")
        op.add_client("عميل", "مونتاج فيديو", 50)
        self.assertEqual(op.pipeline()["active_offers"], 1)
        self.assertIn("granted", op.grant("publish_content"))
        self.assertIn("error", op.grant("spend_money"))

    def test_speech_route(self):
        reply = ColonyRuntime(":memory:").handle("عايز أعمل قناة عن المونتاج")
        self.assertIn("خطة قناة", reply)


if __name__ == "__main__":
    unittest.main()
