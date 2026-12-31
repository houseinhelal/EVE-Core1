"""v0.13: marketing & content field."""

import unittest

from eve import marketing


class MarketingTests(unittest.TestCase):
    def test_losing_funnel_called_out(self):
        report = marketing.funnel(1000, cpc=5, conversion_rate=0.01, price=100)
        self.assertIn("بيخسر", report["verdict"])

    def test_campaign_simulation(self):
        report = marketing.simulate_campaign(
            1000, cpc=1, conversion_rate=0.05, price=100, product_cost=40)
        self.assertGreater(report["profit_probability"], 0.5)
        self.assertIn("ابدأ صغير", report["verdict"])

    def test_ab_test_noise_vs_real(self):
        noise = marketing.ab_test(100, 5, 100, 7)
        self.assertFalse(noise["significant"])
        real = marketing.ab_test(5000, 250, 5000, 400)
        self.assertTrue(real["significant"])

    def test_content_plan_and_headline(self):
        plan = marketing.content_plan("منظم مكتب", days=7)
        self.assertEqual(len(plan), 7)
        self.assertTrue(all("منظم مكتب" in item for item in plan))
        strong = marketing.headline_score("وفر ٣ ساعات أسبوعيًا بحل سهل؟")
        weak = marketing.headline_score("منتج")
        self.assertGreater(strong["score"], weak["score"])


if __name__ == "__main__":
    unittest.main()
