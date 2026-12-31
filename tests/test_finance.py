"""v0.12: money & business field."""

import unittest

from eve import finance
from eve.runtime import ColonyRuntime


class FinanceTests(unittest.TestCase):
    def test_budget_frank_when_overspending(self):
        report = finance.budget(1000, {"rent": 700, "food": 500})
        self.assertLess(report["remaining"], 0)
        self.assertIn("بصراحة", report["verdict"])

    def test_compound_growth(self):
        report = finance.compound_growth(1000, 0.12, 1)
        self.assertGreater(report["final"], 1100)

    def test_loan_cost_shows_interest(self):
        report = finance.loan_cost(12000, 0.12, 12)
        self.assertGreater(report["total_interest"], 0)
        self.assertIn("زيادة", report["verdict"])

    def test_break_even_and_roi(self):
        self.assertEqual(finance.break_even(1000, 50, 30)["units_needed"], 50.0)
        self.assertIn("error", finance.break_even(1000, 20, 30))
        self.assertEqual(finance.roi(150, 100)["roi_percent"], 50.0)

    def test_savings_simulation_probability(self):
        report = finance.simulate_savings_goal(12000, 1000, 12)
        self.assertGreater(report["success_probability"], 0.5)
        self.assertIn("مش وعد", report["verdict"])

    def test_arabic_routing(self):
        with ColonyRuntime(db_path=":memory:") as runtime:
            self.assertIn("القسط", runtime.handle("قرض 12000 فايدة 12 على 12 شهر"))
            self.assertIn("احتمال", runtime.handle("هدف ادخار 12000 أوفر 1000 في 12"))


if __name__ == "__main__":
    unittest.main()
