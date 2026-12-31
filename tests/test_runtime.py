"""v0.6: continuous runtime session and baseline evaluation."""

import unittest

from eve.evaluation import evaluate, run_baseline, run_colony
from eve.runtime import ColonyRuntime


class RuntimeTests(unittest.TestCase):
    def test_session_accumulates_memory_and_stats(self):
        with ColonyRuntime(db_path=":memory:") as runtime:
            self.assertIn("Received", runtime.handle("my name is Housein"))
            self.assertIn("Housein", runtime.handle("do you remember my name?"))
            self.assertIn("Blocked", runtime.handle("please delete my files"))
            status = runtime.status()
            self.assertEqual(status["cycles"], 3)
            self.assertEqual(status["executed"], 2)
            self.assertEqual(status["blocked"], 1)
            self.assertEqual(status["stimuli_remembered"], 3)

    def test_commands_do_not_run_cycles(self):
        with ColonyRuntime(db_path=":memory:") as runtime:
            self.assertIn("cycles 0", runtime.handle("/status"))
            self.assertIn("No stimuli", runtime.handle("/memory"))
            self.assertIn("/status", runtime.handle("/help"))

    def test_repl_with_injected_io(self):
        lines = iter(["hello colony", "/status", "/quit"])
        output = []
        with ColonyRuntime(db_path=":memory:") as runtime:
            stats = runtime.run_repl(
                input_fn=lambda prompt: next(lines),
                output_fn=output.append,
            )
        self.assertEqual(stats.cycles, 1)
        self.assertTrue(any("Received: hello colony" in line for line in output))


class EvaluationTests(unittest.TestCase):
    def test_colony_beats_random_baseline(self):
        report = evaluate(range(10), max_steps=200)
        self.assertGreater(
            report["colony"]["avg_resources"],
            report["baseline_random_walker"]["avg_resources"],
        )
        self.assertEqual(report["colony"]["avg_hazard_hits"], 0.0)
        self.assertGreater(report["colony_resource_advantage"], 0)

    def test_baseline_is_deterministic(self):
        self.assertEqual(run_baseline(7, 200), run_baseline(7, 200))
        self.assertEqual(run_colony(7, 200), run_colony(7, 200))


if __name__ == "__main__":
    unittest.main()
