"""v0.10: understanding Housein + non-typical simulation brain."""

import unittest

from eve.brain import Option, simulate_decision
from eve.runtime import ColonyRuntime
from eve.understand import parse_decision_options, parse_intent


class UnderstandTests(unittest.TestCase):
    def test_plain_arabic_intents(self):
        self.assertEqual(parse_intent("فكرني اشتري كشكول").kind, "task")
        self.assertEqual(parse_intent("مهامي ايه؟").kind, "tasks")
        self.assertEqual(parse_intent("اسمي حسين").kind, "profile")
        self.assertIsNone(parse_intent("الجو حلو النهاردة"))

    def test_decision_options_parsed(self):
        self.assertEqual(
            parse_decision_options("اختار بين الشغل ولا الدراسة"),
            ["الشغل", "الدراسة"],
        )

    def test_runtime_understands_without_commands(self):
        with ColonyRuntime(db_path=":memory:") as runtime:
            self.assertIn("حفظتها عنك", runtime.handle("اسمي حسين"))
            self.assertEqual(runtime.missions.profile()["name"], "حسين")
            self.assertIn("سجلتها مهمة", runtime.handle("فكرني اشتري كشكول"))
            reply = runtime.handle("اختار بين الشغل ولا الدراسة")
            self.assertIn("بصراحة", reply)
            self.assertIn("مش ضمان", reply)


class BrainTests(unittest.TestCase):
    def test_simulation_picks_clear_winner(self):
        result = simulate_decision(
            [
                Option("safe", benefit=9, cost=2, risk=1, uncertainty=0.1),
                Option("reckless", benefit=6, cost=8, risk=9, uncertainty=0.1),
            ]
        )
        self.assertEqual(result.winner, "safe")
        self.assertGreater(result.win_probability, 0.8)

    def test_frank_about_uncertainty(self):
        result = simulate_decision(
            [
                Option("a", uncertainty=0.9),
                Option("b", uncertainty=0.9),
            ]
        )
        self.assertTrue(result.blind_spots)
        self.assertIn("مش ضمان", result.frank_verdict)

    def test_deterministic(self):
        options = [Option("a", benefit=7), Option("b", benefit=5)]
        self.assertEqual(
            simulate_decision(options).win_probability,
            simulate_decision(options).win_probability,
        )


if __name__ == "__main__":
    unittest.main()
