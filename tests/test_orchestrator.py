"""v0.21: the brain conducts every tool."""

import unittest

from eve import orchestrator
from eve.runtime import ColonyRuntime


class OrchestratorTests(unittest.TestCase):
    def test_all_tools_healthy(self):
        report = orchestrator.health()
        self.assertEqual(report["broken"], [])
        self.assertGreaterEqual(report["tools"], 20)

    def test_plan_is_governed(self):
        steps = orchestrator.plan("ابني متجر إلكتروني")
        self.assertTrue(any("الناقد" in step for step in steps))
        self.assertTrue(any("موافقتك" in step for step in steps))

    def test_speech_reaches_brain(self):
        rt = ColonyRuntime(":memory:")
        self.assertIn("أداة", rt.handle("ايه أدواتك؟"))
        self.assertIn("خطة محكومة", rt.handle("اعملي خطة ابني متجر"))


if __name__ == "__main__":
    unittest.main()
