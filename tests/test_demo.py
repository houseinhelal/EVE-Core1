"""v0.9: one-command demo and release documents."""

import unittest
from pathlib import Path

from eve.demo import run_demo

ROOT = Path(__file__).resolve().parent.parent


class DemoTests(unittest.TestCase):
    def test_demo_runs_every_mission(self):
        lines = []
        results = run_demo(output_fn=lines.append)
        transcript = "\n".join(lines)
        self.assertIn("Blocked by the Critic", transcript)
        self.assertIn("Correct!", transcript)
        self.assertTrue(results["guardian_healthy"])
        self.assertGreater(
            results["evaluation"]["colony"]["avg_resources"],
            results["evaluation"]["baseline_random_walker"]["avg_resources"],
        )

    def test_release_documents_exist(self):
        for name in ("CHANGELOG.md", "docs/v1.0-readiness.md"):
            self.assertTrue((ROOT / name).exists(), name)


if __name__ == "__main__":
    unittest.main()
