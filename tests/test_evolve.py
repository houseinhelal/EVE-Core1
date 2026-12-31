"""v0.15: governed self-development."""

import unittest

from eve.evolve import audit_self, daily_self_report
from eve.runtime import ColonyRuntime


class EvolveTests(unittest.TestCase):
    def test_self_audit_healthy_repo(self):
        audit = audit_self(root=".", run_tests=False)
        self.assertTrue(audit.healthy)
        self.assertIn("موافقتك", audit.report)

    def test_daily_report_structure(self):
        report = daily_self_report(live=False)
        self.assertIn("تقرير EVE عن نفسها", report)

    def test_arabic_routing(self):
        with ColonyRuntime(db_path=":memory:") as runtime:
            self.assertIn("فحصت نفسي", runtime.handle("افحصي نفسك"))


if __name__ == "__main__":
    unittest.main()
