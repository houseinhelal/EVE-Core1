"""Business engines: simulate/score/run/account, approval-gated."""

import dataclasses
import tempfile
import unittest
from pathlib import Path

from eve.business_engines import (
    ApprovalRequest,
    BusinessEngine,
    ClientEngine,
    DigitalTwin,
    FinancialEngine,
    GrowthEngine,
    OpportunityRadar,
    approval_request,
)

WINNING = {
    "name": "خدمة مونتاج",
    "months": 6,
    "upfront_cost": 300,
    "monthly_revenue": {"low": 800, "likely": 1500, "high": 3000},
    "monthly_costs": {"low": 100, "likely": 200, "high": 400},
    "assumptions": ["عميلين ثابتين من أول شهر"],
}
LOSING = {
    "name": "متجر خاسر",
    "months": 6,
    "monthly_revenue": (0, 100, 300),
    "monthly_costs": (400, 600, 900),
}


class ApprovalGateTests(unittest.TestCase):
    def test_gate_object_is_never_executed(self):
        gate = approval_request("money", "شراء عينة", amount=50)
        self.assertTrue(gate["requires_approval"])
        self.assertFalse(gate["executed"])
        self.assertEqual(gate["status"], "awaiting_approval")

    def test_gate_is_frozen_and_validated(self):
        request = ApprovalRequest(kind="publish", description="نشر")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            request.executed = True
        with self.assertRaises(ValueError):
            ApprovalRequest(kind="steal", description="x")
        with self.assertRaises(ValueError):
            ApprovalRequest(kind="money", description="x", amount=-1)
        with self.assertRaises(ValueError):
            ApprovalRequest(kind="money", description="  ")


class DigitalTwinTests(unittest.TestCase):
    def test_winning_scenario_probability_downside_assumptions(self):
        result = DigitalTwin(runs=2000).simulate(WINNING)
        self.assertGreater(result["probability_profit"], 0.9)
        self.assertAlmostEqual(
            result["probability_profit"] + result["probability_loss"],
            1.0, places=3)
        self.assertLessEqual(result["downside_p10"],
                             result["median_profit"])
        self.assertLessEqual(result["median_profit"],
                             result["upside_p90"])
        self.assertIn("عميلين ثابتين من أول شهر", result["assumptions"])
        self.assertIn("مفيش ضمان", result["note"])
        self.assertEqual(result["break_even_monthly_revenue"], 250.0)

    def test_upfront_cost_is_gated_not_spent(self):
        result = DigitalTwin(runs=500).simulate(WINNING)
        gate = result["spend_gate"]
        self.assertEqual(gate["kind"], "money")
        self.assertEqual(gate["amount"], 300.0)
        self.assertFalse(gate["executed"])
        no_cost = DigitalTwin(runs=500).simulate(LOSING)
        self.assertIsNone(no_cost["spend_gate"])

    def test_losing_scenario_is_frank(self):
        result = DigitalTwin(runs=2000).simulate(LOSING)
        self.assertLess(result["probability_profit"], 0.1)
        self.assertLess(result["downside_p10"], 0)
        self.assertIn("الأرقام ضدك", result["verdict"])

    def test_deterministic_for_same_seed(self):
        twin = DigitalTwin(runs=1000, seed=7)
        self.assertEqual(twin.simulate(WINNING)["median_profit"],
                         twin.simulate(WINNING)["median_profit"])

    def test_invalid_scenarios_return_errors(self):
        twin = DigitalTwin()
        bad = dict(WINNING, monthly_revenue={"low": 500, "likely": 100,
                                             "high": 900})
        self.assertIn("error", twin.simulate(bad))
        self.assertIn("error", twin.simulate(dict(WINNING, months=0)))
        self.assertIn("error", twin.simulate(dict(WINNING,
                                                  upfront_cost=-5)))
        self.assertIn("error", twin.simulate({"name": "x"}))
        self.assertIn("error", twin.simulate("not a dict"))
        with self.assertRaises(ValueError):
            DigitalTwin(runs="many")

    def test_compare_ranks_and_flags_close_calls(self):
        result = DigitalTwin(runs=2000).compare([LOSING, WINNING,
                                                 {"name": "ناقص"}])
        self.assertEqual(result["best"], "خدمة مونتاج")
        self.assertEqual(result["ranked"][0]["rank"], 1)
        self.assertEqual(len(result["invalid"]), 1)
        close = DigitalTwin(runs=2000).compare([WINNING, dict(WINNING)])
        self.assertIn("مش حاسم", close["note"])
        self.assertIn("error", DigitalTwin().compare([]))


class OpportunityRadarTests(unittest.TestCase):
    def test_score_rank_and_no_guarantee(self):
        radar = OpportunityRadar()
        strong = {"name": "قوية", "demand": 9, "competition": 2,
                  "margin": 9, "ease": 8, "repeat_buying": 8,
                  "cost_ease": 10}
        weak = {"name": "ضعيفة", "demand": 2, "competition": 9,
                "margin": 2, "ease": 3, "repeat_buying": 1,
                "cost_ease": 2, "startup_cost": 2000}
        ranked = radar.rank([weak, strong])
        self.assertEqual(ranked[0]["name"], "قوية")
        self.assertEqual(ranked[0]["rank"], 1)
        self.assertGreater(ranked[0]["score"], ranked[1]["score"])
        for item in ranked:
            self.assertFalse(item["guaranteed"])
            self.assertIn("مفيش ضمان", item["note"])
            self.assertEqual(
                item["data_source"], "supplied_by_owner_or_free_data")
        self.assertIsNone(ranked[0]["spend_gate"])
        self.assertFalse(ranked[1]["spend_gate"]["executed"])
        self.assertEqual(ranked[1]["spend_gate"]["amount"], 2000.0)

    def test_missing_fields_are_reported_not_invented(self):
        result = OpportunityRadar().score({"name": "جزئية",
                                           "demand": 8})
        self.assertIn("margin", result["missing_fields"])
        self.assertNotIn("demand", result["missing_fields"])
        self.assertTrue(0 <= result["score"] <= 100)

    def test_inputs_clamped_and_invalid_rejected(self):
        radar = OpportunityRadar()
        result = radar.score({"name": "مبالغة", "demand": 999,
                              "competition": -50, "margin": 10,
                              "ease": 10, "repeat_buying": 10,
                              "cost_ease": 10})
        self.assertLessEqual(result["score"], 100)
        self.assertIn("error", radar.score({"demand": 5}))
        self.assertIn("error", radar.score({"name": "x",
                                            "demand": "عالي"}))
        self.assertIn("error", radar.score({"name": "x",
                                            "startup_cost": -1}))
        self.assertEqual(radar.rank([]), [])


class BusinessEngineTests(unittest.TestCase):
    def setUp(self):
        self.engine = BusinessEngine()

    def tearDown(self):
        self.engine.close()

    def test_project_tasks_pipeline(self):
        pid = self.engine.create_project("قناة مونتاج", goal="دخل شهري")
        other = self.engine.create_project("متجر", stage="validating")
        task = self.engine.add_task(pid, "تصوير أول فيديو", priority=5)
        self.engine.add_task(pid, "كتابة وصف القناة")
        self.engine.set_task_status(task, "done")
        project = self.engine.project(pid)
        self.assertEqual(project["ref"], f"own:{pid}")
        self.assertEqual(project["scope"], "own")
        self.assertEqual(project["progress_percent"], 50.0)
        self.assertEqual(len(self.engine.tasks(pid, status="todo")), 1)
        pipeline = self.engine.pipeline()
        self.assertEqual(pipeline["total_projects"], 2)
        self.assertEqual(pipeline["by_stage"]["idea"], 1)
        self.assertEqual(pipeline["by_stage"]["validating"], 1)
        self.assertEqual(len(self.engine.projects(stage="idea")), 1)
        self.assertIsNotNone(self.engine.project(other))

    def test_stage_transitions_are_governed(self):
        pid = self.engine.create_project("مشروع")
        with self.assertRaises(ValueError):
            self.engine.set_stage(pid, "launched")  # skips the pipeline
        self.engine.set_stage(pid, "validating")
        self.engine.set_stage(pid, "building")
        self.engine.set_stage(pid, "launched")
        self.engine.set_stage(pid, "growing")
        self.engine.set_stage(pid, "closed")
        with self.assertRaises(ValueError):
            self.engine.set_stage(pid, "idea")  # closed is terminal
        with self.assertRaises(ValueError):
            self.engine.set_stage(pid, "nonsense")
        with self.assertRaises(ValueError):
            self.engine.create_project("x", stage="nonsense")

    def test_unknown_project_and_empty_names_rejected(self):
        with self.assertRaises(ValueError):
            self.engine.add_task(999, "مهمة")
        with self.assertRaises(ValueError):
            self.engine.create_project("   ")
        self.assertIsNone(self.engine.project(999))

    def test_proposals_are_gated_and_change_nothing(self):
        pid = self.engine.create_project("مشروع")
        for gate in (self.engine.propose_spend(pid, 100, "شراء أداة"),
                     self.engine.propose_publish(pid, "نشر إعلان"),
                     self.engine.propose_contract(pid, "عقد مورد")):
            self.assertTrue(gate["requires_approval"])
            self.assertFalse(gate["executed"])
            self.assertEqual(gate["scope"], "own")
        project = self.engine.project(pid)
        self.assertEqual(project["stage"], "idea")
        self.assertEqual(project["tasks_total"], 0)


class ClientEngineTests(unittest.TestCase):
    def setUp(self):
        self.engine = ClientEngine()

    def tearDown(self):
        self.engine.close()

    def test_client_project_checklist(self):
        client = self.engine.add_client("عميل أ", contact="a@example.com")
        pid = self.engine.create_project(
            client, "فيديو تعريفي",
            deliverables=["مونتاج", "ترجمة", "صورة مصغرة"])
        checklist = self.engine.checklist(pid)
        self.assertFalse(checklist["ready_to_deliver"])
        self.assertEqual(len(checklist["missing"]), 3)
        for item in checklist["items"]:
            self.engine.set_deliverable_status(item["id"], "delivered")
        checklist = self.engine.checklist(pid)
        self.assertTrue(checklist["ready_to_deliver"])
        self.assertEqual(checklist["missing"], [])
        project = self.engine.project(pid)
        self.assertEqual(project["scope"], "client")
        self.assertEqual(project["client_name"], "عميل أ")
        self.assertEqual(project["progress_percent"], 100.0)
        self.assertEqual(len(self.engine.projects(client_id=client)), 1)
        self.assertEqual(len(self.engine.clients()), 1)

    def test_client_validation(self):
        with self.assertRaises(ValueError):
            self.engine.create_project(999, "مشروع")
        with self.assertRaises(ValueError):
            self.engine.add_client("")
        client = self.engine.add_client("عميل")
        pid = self.engine.create_project(client, "مشروع")
        deliverable = self.engine.add_deliverable(pid, "تسليم")
        with self.assertRaises(ValueError):
            self.engine.set_deliverable_status(deliverable, "shipped")
        with self.assertRaises(ValueError):
            self.engine.checklist(999)

    def test_client_proposals_are_gated(self):
        client = self.engine.add_client("عميل")
        pid = self.engine.create_project(client, "مشروع",
                                         deliverables=["ملف"])
        for gate in (self.engine.propose_invoice(pid, 500, "فاتورة"),
                     self.engine.propose_contract(pid, "عقد عمل"),
                     self.engine.propose_publish(pid, "تسليم العمل")):
            self.assertFalse(gate["executed"])
            self.assertEqual(gate["scope"], "client")
        # Proposing delivery does not mark anything delivered.
        self.assertFalse(self.engine.checklist(pid)["ready_to_deliver"])


class SeparationTests(unittest.TestCase):
    def test_same_database_file_never_mixes_own_and_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "eve.db")
            business = BusinessEngine(db)
            clients = ClientEngine(db)
            finance = FinancialEngine(db)
            try:
                own_id = business.create_project("مشروعي")
                client_id = clients.add_client("عميل")
                client_project = clients.create_project(
                    client_id, "مشروع العميل", deliverables=["ملف"])
                # Same numeric ids, different worlds.
                self.assertEqual(
                    [p["name"] for p in business.projects()],
                    ["مشروعي"])
                self.assertEqual(
                    [p["name"] for p in clients.projects()],
                    ["مشروع العميل"])
                self.assertEqual(business.project(own_id)["scope"],
                                 "own")
                self.assertEqual(
                    clients.project(client_project)["scope"], "client")
                finance.record("own", "revenue", 100, project_id=own_id)
                finance.record("client", "revenue", 900,
                               project_id=client_project)
                summaries = finance.summaries()
                self.assertEqual(summaries["own"]["revenue"], 100.0)
                self.assertEqual(summaries["client"]["revenue"], 900.0)
                self.assertNotIn("total", summaries)
            finally:
                business.close()
                clients.close()
                finance.close()


class FinancialEngineTests(unittest.TestCase):
    def setUp(self):
        self.finance = FinancialEngine()

    def tearDown(self):
        self.finance.close()

    def test_exact_ledger_no_float_drift(self):
        self.finance.record("own", "revenue", 0.10)
        self.finance.record("own", "revenue", 0.20)
        self.finance.record("own", "cost", "0.05")
        summary = self.finance.summary("own")
        self.assertEqual(summary["revenue_cents"], 30)
        self.assertEqual(summary["profit_cents"], 25)
        self.assertEqual(summary["profit"], 0.25)
        self.assertEqual(summary["entries"], 3)

    def test_scopes_and_projects_stay_separate(self):
        self.finance.record("own", "revenue", 1000, project_id=1)
        self.finance.record("own", "cost", 250, project_id=1)
        self.finance.record("own", "cost", 50, project_id=2)
        self.finance.record("client", "revenue", 5000, project_id=1)
        own = self.finance.summary("own")
        self.assertEqual((own["revenue"], own["costs"], own["profit"]),
                         (1000.0, 300.0, 700.0))
        self.assertEqual(own["margin"], 0.7)
        project_one = self.finance.summary("own", project_id=1)
        self.assertEqual(project_one["profit"], 750.0)
        self.assertEqual(self.finance.summary("client")["profit"],
                         5000.0)
        self.assertEqual(len(self.finance.ledger(scope="client")), 1)

    def test_budgets_track_spending_per_category(self):
        self.finance.set_budget("own", 200, category="ads")
        self.finance.record("own", "cost", 150, category="ads")
        self.finance.record("own", "cost", 100, category="ads")
        self.finance.record("own", "cost", 999, category="other")
        budgets = self.finance.summary("own")["budgets"]
        self.assertEqual(len(budgets), 1)
        self.assertEqual(budgets[0]["spent"], 250.0)
        self.assertEqual(budgets[0]["remaining"], -50.0)
        self.assertTrue(budgets[0]["over_budget"])

    def test_reversal_is_append_only_and_exact(self):
        entry = self.finance.record("client", "revenue", 400)
        reversal = self.finance.reverse(entry, note="غلطة إدخال")
        self.assertEqual(self.finance.summary("client")["profit"], 0.0)
        self.assertEqual(len(self.finance.ledger(scope="client")), 2)
        with self.assertRaises(ValueError):
            self.finance.reverse(entry)       # already reversed
        with self.assertRaises(ValueError):
            self.finance.reverse(reversal)    # cannot reverse reversal
        with self.assertRaises(ValueError):
            self.finance.reverse(999)

    def test_invalid_money_and_scope_rejected(self):
        for bad in (0, -10, 10.005, float("inf"), "abc", True, None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.finance.record("own", "revenue", bad)
        with self.assertRaises(ValueError):
            self.finance.record("shared", "revenue", 10)
        with self.assertRaises(ValueError):
            self.finance.record("own", "profit", 10)
        with self.assertRaises(ValueError):
            self.finance.record("own", "revenue", 10,
                                entry_date="32/13/2027")
        self.assertEqual(self.finance.summary("own")["entries"], 0)

    def test_propose_spend_records_nothing(self):
        gate = self.finance.propose_spend("client", 75, "أداة للعميل",
                                          project_id=3)
        self.assertFalse(gate["executed"])
        self.assertEqual(gate["ref"], "client:3")
        self.assertEqual(self.finance.ledger(), [])


class GrowthEngineTests(unittest.TestCase):
    def setUp(self):
        self.growth = GrowthEngine()

    def test_funnel_rates_and_weak_signup_experiment(self):
        result = self.growth.analyze({
            "visitors": 1000, "signups": 20, "customers": 10,
            "revenue": 500, "ad_spend": 100})
        self.assertEqual(result["funnel"]["visitor_to_signup"], 0.02)
        self.assertEqual(result["funnel"]["signup_to_customer"], 0.5)
        self.assertEqual(result["cac"], 10.0)
        self.assertEqual(result["revenue_per_customer"], 50.0)
        names = [e["name"] for e in result["experiments"]]
        self.assertIn("توضيح العرض في أول الصفحة", names)
        publish_gate = result["experiments"][0]["approval_gate"]
        self.assertEqual(publish_gate["kind"], "publish")
        self.assertFalse(publish_gate["executed"])

    def test_losing_ads_are_called_out(self):
        result = self.growth.analyze({
            "visitors": 5000, "signups": 500, "customers": 50,
            "revenue": 1000, "ad_spend": 2000})
        self.assertEqual(result["cac"], 40.0)
        self.assertTrue(any("بتخسرك" in f for f in result["findings"]))
        self.assertTrue(any("إيقاف الصرف" in e["name"]
                            for e in result["experiments"]))

    def test_small_sample_and_zero_metrics_do_not_crash(self):
        result = self.growth.analyze({"visitors": 10})
        self.assertTrue(any("ضجيج" in f for f in result["findings"]))
        empty = self.growth.analyze({})
        self.assertIsNone(empty["funnel"]["visitor_to_signup"])
        self.assertIsNone(empty["cac"])
        self.assertTrue(empty["experiments"])
        self.assertIn("error", self.growth.analyze({"visitors": -1}))
        self.assertIn("error", self.growth.analyze("nope"))

    def test_previous_comparison_and_history_trend(self):
        result = self.growth.analyze({
            "visitors": 2000, "signups": 200, "customers": 40,
            "revenue": 800,
            "previous": {"visitors": 1000, "signups": 100,
                         "customers": 30, "revenue": 1000}})
        self.assertEqual(result["changes_vs_previous"]["visitors"], 1.0)
        self.assertTrue(any("الإيراد نازل" in f
                            for f in result["findings"]))
        history = self.growth.analyze_history([
            {"visitors": 100, "revenue": 50},
            {"visitors": 300, "revenue": 200}])
        self.assertEqual(history["trends"]["visitors"]["direction"],
                         "up")
        self.assertEqual(history["periods"], 2)
        self.assertIn("error", self.growth.analyze_history(
            [{"visitors": 1}]))


if __name__ == "__main__":
    unittest.main()
