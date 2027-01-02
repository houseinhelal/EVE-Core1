"""Tests for eve.self_model / temporal / belief / skill_factory."""

import json
import tempfile
import unittest
from pathlib import Path

from eve.belief import BeliefLineage, normalize
from eve.self_model import (
    Capability, SelfAssessment, SelfModel, assess_evidence,
    detect_resources, local_model_advice,
)
from eve.skill_factory import SkillFactory
from eve.temporal import TemporalSelf

DAY = 86_400.0


class FakeClock:
    def __init__(self, start=1_700_000_000.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


# ----------------------------------------------------------------------
class TestSelfModel(unittest.TestCase):
    def test_detect_resources_shape_and_honesty(self):
        res = detect_resources()
        for key in ("cpu_count", "ram_total_bytes", "ram_source",
                    "platform", "python_version"):
            self.assertIn(key, res)
        json.dumps(res)  # JSON-serializable
        if res["ram_total_bytes"] is not None:
            self.assertGreater(res["ram_total_bytes"], 0)
            self.assertAlmostEqual(
                res["ram_total_gb"],
                res["ram_total_bytes"] / 1024 ** 3, places=1)

    def test_unknown_capability_is_not_a_yes(self):
        model = SelfModel(resources=detect_resources())
        can, why = model.can_do("teleportation")
        self.assertFalse(can)
        self.assertIn("unknown", why)
        # Unprobed things stay unknown, not "available".
        self.assertEqual(model.capability("local_llm").status, "unknown")
        self.assertFalse(model.can_do("local_llm")[0])
        self.assertFalse(model.can_do("paid_services")[0])

    def test_register_and_describe(self):
        model = SelfModel(resources={"cpu_count": 4,
                                     "ram_total_bytes": 8 * 1024 ** 3,
                                     "ram_total_gb": 8.0,
                                     "python_version": "3.12"})
        model.register(Capability("voice", "limited",
                                  evidence="tts only",
                                  limits=("no real phone calls",)))
        can, why = model.can_do("voice")
        self.assertTrue(can)
        self.assertIn("limited", why)
        desc = model.describe()
        json.dumps(desc)
        self.assertTrue(any("voice" in limit for limit in desc["limits"]))
        self.assertTrue(any("Not a giant" in l for l in desc["limits"]))

    def test_capability_validation(self):
        with self.assertRaises(ValueError):
            Capability("x", "superb")
        with self.assertRaises(ValueError):
            Capability("  ")

    def test_local_model_advice_8gb_and_unknown(self):
        advice = local_model_advice(8 * 1024 ** 3)
        self.assertIn("3B", advice["max_params_class"])
        self.assertTrue(advice["estimate"])
        self.assertIsNone(local_model_advice(None)["max_params_class"])


class TestSelfAssessment(unittest.TestCase):
    def test_no_evidence_no_score(self):
        result = SelfAssessment().assess({})
        self.assertIsNone(result.overall)
        self.assertIn("insufficient evidence", result.verdict)
        self.assertIsNone(assess_evidence(None).overall)

    def test_flat_scores_weaknesses_worst_first(self):
        result = SelfAssessment().assess(
            {"language": 0.9, "memory": 0.4, "tools": 0.65})
        self.assertAlmostEqual(result.overall, (0.9 + 0.4 + 0.65) / 3)
        self.assertEqual([w["category"] for w in result.weaknesses],
                         ["memory", "tools"])
        self.assertEqual([s["category"] for s in result.strengths],
                         ["language"])

    def test_benchmark_and_test_evidence_dict(self):
        evidence = {
            "benchmark": {"axes": {
                "A": {"passed": 18, "total": 20},
                "C": {"passed": 5, "total": 20},
            }},
            "tests": {"passed": 392, "failed": 0},
        }
        result = SelfAssessment().assess(evidence)
        self.assertEqual(result.categories["benchmark:A"], 0.9)
        self.assertEqual(result.categories["benchmark:C"], 0.25)
        self.assertEqual(result.categories["tests"], 1.0)
        self.assertEqual(result.sample_size, 20 + 20 + 392)
        self.assertEqual(result.weaknesses[0]["category"], "benchmark:C")

    def test_unknown_expected_categories_named(self):
        result = SelfAssessment().assess(
            {"language": 0.8},
            expected_categories=["language", "security"])
        self.assertEqual(result.unknown, ["security"])
        self.assertIn("unmeasured", result.verdict)

    def test_weights(self):
        result = SelfAssessment().assess(
            {"a": 1.0, "b": 0.0}, weights={"a": 3.0, "b": 1.0})
        self.assertAlmostEqual(result.overall, 0.75)

    def test_bad_evidence_rejected_not_coerced(self):
        for bad in ({"a": 1.5}, {"a": -0.1}, {"a": True},
                    {"a": {"passed": 5, "total": 3}},
                    {"a": {"passed": 1, "total": 0}},
                    {"a": "great"}):
            with self.assertRaises(ValueError, msg=str(bad)):
                SelfAssessment().assess(bad)


# ----------------------------------------------------------------------
class TestTemporalSelf(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "nested" / "temporal.db"
        self.clock = FakeClock()

    def tearDown(self):
        self.tmp.cleanup()

    def test_context_tasks_decisions_roundtrip(self):
        with TemporalSelf(self.db, clock=self.clock) as ts:
            ts.set_context("goal", "ship v0.30")
            ts.set_context("state", {"step": 3, "tags": ["a"]})
            self.assertEqual(ts.get_context("goal"), "ship v0.30")
            self.assertEqual(ts.get_context("missing", "dflt"), "dflt")
            self.assertTrue(ts.delete_context("state"))
            self.assertFalse(ts.delete_context("state"))

            low = ts.add_task("low priority", priority=1)
            high = ts.add_task("high priority", priority=9)
            self.assertEqual([t["id"] for t in ts.open_tasks()],
                             [high["id"], low["id"]])
            ts.update_task_status(high["id"], "in_progress")
            done = ts.update_task_status(high["id"], "done")
            self.assertIsNotNone(done["completed_at"])
            self.assertEqual([t["id"] for t in ts.open_tasks()],
                             [low["id"]])

            d1 = ts.record_decision("use SQLite", "zero budget, local")
            d2 = ts.supersede_decision(d1["id"], "use SQLite + WAL",
                                       "concurrency")
            self.assertEqual(ts.get_decision(d1["id"])["status"],
                             "superseded")
            self.assertEqual(ts.get_decision(d1["id"])["superseded_by"],
                             d2["id"])
            self.assertEqual(
                [d["id"] for d in ts.list_decisions(status="active")],
                [d2["id"]])

    def test_restore_after_restart(self):
        ts = TemporalSelf(self.db, clock=self.clock)
        ts.set_context("current_goal", "cognitive layer")
        task = ts.add_task("write tests", priority=5)
        ts.update_task_status(task["id"], "in_progress")
        ts.record_decision("stdlib only", "zero budget")
        ts.checkpoint("before restart")
        ts.close()

        # A brand-new instance on the same file = a restarted EVE.
        with TemporalSelf(self.db, clock=self.clock) as revived:
            resumed = revived.resume()
            self.assertEqual(resumed["context"]["current_goal"],
                             "cognitive layer")
            self.assertEqual([t["title"] for t in resumed["open_tasks"]],
                             ["write tests"])
            self.assertEqual(resumed["open_tasks"][0]["status"],
                             "in_progress")
            self.assertEqual(
                resumed["active_decisions"][0]["title"], "stdlib only")
            checkpoint = revived.latest_checkpoint()
            self.assertEqual(checkpoint["label"], "before restart")
            self.assertEqual(
                checkpoint["snapshot"]["context"]["current_goal"],
                "cognitive layer")

    def test_validation(self):
        with TemporalSelf(":memory:") as ts:
            with self.assertRaises(ValueError):
                ts.add_task("   ")
            with self.assertRaises(ValueError):
                ts.set_context("", 1)
            with self.assertRaises(TypeError):
                ts.set_context("bad", object())
            task = ts.add_task("x")
            with self.assertRaises(ValueError):
                ts.update_task_status(task["id"], "exploded")
            with self.assertRaises(KeyError):
                ts.update_task_status(9999, "done")


# ----------------------------------------------------------------------
class TestBeliefLineage(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.beliefs = BeliefLineage(clock=self.clock)

    def tearDown(self):
        self.beliefs.close()

    def test_add_query_with_source_confidence_timestamp(self):
        b = self.beliefs.add_belief(
            "owner pc", "has 8 GB RAM", "owner said so", 0.95)
        self.assertEqual(b.status, "active")
        self.assertEqual(b.created_at, self.clock.now)
        found = self.beliefs.query(subject="Owner PC")  # normalized
        self.assertEqual([x.id for x in found], [b.id])
        self.assertEqual(self.beliefs.query(min_confidence=0.99), [])

    def test_validation(self):
        for args in (("", "s", "src", 0.5), ("s", "", "src", 0.5),
                     ("s", "s", "", 0.5), ("s", "s", "src", 1.2),
                     ("s", "s", "src", -0.1), ("s", "s", "src", True)):
            with self.assertRaises(ValueError, msg=str(args)):
                self.beliefs.add_belief(*args)

    def test_conflict_detection_and_resolution(self):
        a = self.beliefs.add_belief("ram", "8 GB", "owner", 0.9)
        self.beliefs.add_belief("ram", "8 GB.", "owner again", 0.8)
        self.assertEqual(self.beliefs.conflicts(), [])  # agreement
        b = self.beliefs.add_belief("RAM", "16 GB", "a guess", 0.3)
        conflicts = self.beliefs.conflicts()
        self.assertEqual(len(conflicts), 1)
        self.assertTrue(self.beliefs.has_conflict("ram"))
        self.assertIn(b.id, conflicts[0]["belief_ids"])

        self.beliefs.resolve_conflict(a.id)
        self.assertEqual(self.beliefs.conflicts(), [])
        self.assertEqual(self.beliefs.get(b.id).status, "superseded")
        self.assertEqual(self.beliefs.get(b.id).superseded_by, a.id)

    def test_supersede_keeps_lineage(self):
        old = self.beliefs.add_belief("model", "use 7B", "plan v1", 0.6)
        new = self.beliefs.supersede(old.id, "use 3B", "8 GB RAM", 0.9)
        self.assertEqual(new.supersedes, old.id)
        self.assertEqual(self.beliefs.get(old.id).status, "superseded")
        self.assertEqual([b.id for b in self.beliefs.query("model")],
                         [new.id])
        self.assertEqual([b.id for b in self.beliefs.history("model")],
                         [old.id, new.id])
        with self.assertRaises(ValueError):
            self.beliefs.supersede(old.id, "again", "x", 0.5)

    def test_freshness_decay_and_staleness(self):
        b = self.beliefs.add_belief("price", "100", "shop page", 0.8)
        self.assertFalse(self.beliefs.is_stale(b, max_age_days=30))
        self.clock.advance(30 * DAY)  # one half-life
        self.assertAlmostEqual(
            self.beliefs.effective_confidence(b, half_life_days=30),
            0.4, places=6)
        self.clock.advance(2 * DAY)
        self.assertTrue(self.beliefs.is_stale(b, max_age_days=30))
        self.assertEqual([x.id for x in self.beliefs.stale_beliefs(30)],
                         [b.id])
        report = self.beliefs.freshness_report()
        self.assertTrue(report[0]["stale"])
        self.assertLess(report[0]["effective_confidence"], 0.4)

    def test_retract_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "beliefs.db"
            store = BeliefLineage(db, clock=self.clock)
            b = store.add_belief("x", "y", "src", 0.5)
            store.retract(b.id)
            store.close()
            with BeliefLineage(db, clock=self.clock) as revived:
                self.assertEqual(revived.get(b.id).status, "retracted")
                self.assertEqual(revived.query("x"), [])
                self.assertEqual(len(revived.history("x")), 1)

    def test_normalize(self):
        self.assertEqual(normalize("  Has  8 GB! "), "has 8 gb")


# ----------------------------------------------------------------------
GOOD_CODE = "def add(a, b):\n    return a + b\n"
GOOD_TESTS = (
    "import unittest\n"
    "from skill import add\n\n"
    "class TestAdd(unittest.TestCase):\n"
    "    def test_add(self):\n"
    "        self.assertEqual(add(2, 3), 5)\n"
)
BAD_TESTS = GOOD_TESTS.replace("add(2, 3), 5", "add(2, 3), 6")


class TestSkillFactory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.factory = SkillFactory(Path(self.tmp.name) / "factory")

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_writes_code_and_manifest_in_sandbox(self):
        manifest = self.factory.create_skill(
            "adder", GOOD_CODE, GOOD_TESTS, description="adds numbers")
        self.assertEqual(manifest["version"], "0.1.0")
        self.assertEqual(manifest["status"], "draft")
        self.assertEqual(len(manifest["sha256"]), 64)
        version_dir = (Path(self.tmp.name) / "factory" / "skills"
                       / "adder" / "v0.1.0")
        self.assertTrue((version_dir / "skill.py").is_file())
        self.assertTrue((version_dir / "test_skill.py").is_file())
        self.assertTrue((version_dir / "manifest.json").is_file())
        # Creating never activates.
        self.assertIsNone(self.factory.active_version("adder"))

    def test_versioning_and_immutability(self):
        self.factory.create_skill("adder", GOOD_CODE, GOOD_TESTS)
        second = self.factory.create_skill("adder", GOOD_CODE, GOOD_TESTS)
        self.assertEqual(second["version"], "0.1.1")
        self.assertEqual(self.factory.list_versions("adder"),
                         ["0.1.0", "0.1.1"])
        with self.assertRaises(FileExistsError):
            self.factory.create_skill("adder", GOOD_CODE, GOOD_TESTS,
                                      version="0.1.0")
        with self.assertRaises(ValueError):
            self.factory.create_skill("adder", GOOD_CODE, GOOD_TESTS,
                                      version="../evil")

    def test_name_traversal_and_empty_rejected(self):
        for bad_name in ("../evil", "Bad Name", "a/b", "", "-x"):
            with self.assertRaises(ValueError, msg=bad_name):
                self.factory.create_skill(bad_name, GOOD_CODE, GOOD_TESTS)
        with self.assertRaises(ValueError):
            self.factory.create_skill("adder", "", GOOD_TESTS)
        with self.assertRaises(ValueError):
            self.factory.create_skill("adder", GOOD_CODE, "  ")

    def test_run_tests_pass_and_fail_recorded(self):
        self.factory.create_skill("adder", GOOD_CODE, GOOD_TESTS)
        result = self.factory.run_tests("adder", timeout=20)
        self.assertTrue(result.passed, result.stderr)
        self.assertEqual(result.returncode, 0)
        manifest = self.factory.get_manifest("adder")
        self.assertTrue(manifest["last_test"]["passed"])
        self.assertEqual(manifest["status"], "tested")

        self.factory.create_skill("broken", GOOD_CODE, BAD_TESTS)
        failed = self.factory.run_tests("broken", timeout=20)
        self.assertFalse(failed.passed)
        self.assertFalse(
            self.factory.get_manifest("broken")["last_test"]["passed"])

    def test_run_tests_timeout(self):
        slow_tests = (
            "import time, unittest\n"
            "class TestSlow(unittest.TestCase):\n"
            "    def test_slow(self):\n"
            "        time.sleep(30)\n")
        self.factory.create_skill("slow", GOOD_CODE, slow_tests)
        result = self.factory.run_tests("slow", timeout=1.0)
        self.assertTrue(result.timed_out)
        self.assertFalse(result.passed)
        self.assertLess(result.duration_seconds, 10)

    def test_activation_requires_approval_and_passing_tests(self):
        self.factory.create_skill("adder", GOOD_CODE, GOOD_TESTS)
        with self.assertRaises(PermissionError):
            self.factory.activate("adder")  # no approval
        with self.assertRaises(RuntimeError):
            self.factory.activate("adder", approved=True)  # untested
        self.factory.run_tests("adder", timeout=20)
        outcome = self.factory.activate("adder", approved=True)
        self.assertEqual(outcome["active"], "0.1.0")
        self.assertEqual(self.factory.active_version("adder"), "0.1.0")
        self.assertEqual(self.factory.get_manifest("adder")["status"],
                         "active")

    def test_failing_skill_cannot_activate(self):
        self.factory.create_skill("broken", GOOD_CODE, BAD_TESTS)
        self.factory.run_tests("broken", timeout=20)
        with self.assertRaises(RuntimeError):
            self.factory.activate("broken", approved=True)

    def test_rollback_and_deactivate(self):
        self.factory.create_skill("adder", GOOD_CODE, GOOD_TESTS)
        self.factory.run_tests("adder", "0.1.0", timeout=20)
        self.factory.activate("adder", "0.1.0", approved=True)
        self.factory.create_skill(
            "adder", GOOD_CODE + "\n# v2\n", GOOD_TESTS)
        self.factory.run_tests("adder", "0.1.1", timeout=20)
        self.factory.activate("adder", "0.1.1", approved=True)
        self.assertEqual(self.factory.active_version("adder"), "0.1.1")
        self.assertEqual(
            self.factory.get_manifest("adder", "0.1.0")["status"],
            "superseded")

        with self.assertRaises(PermissionError):
            self.factory.rollback("adder")  # approval-gated too
        outcome = self.factory.rollback("adder", approved=True)
        self.assertEqual(outcome["active"], "0.1.0")
        self.assertEqual(self.factory.active_version("adder"), "0.1.0")

        self.factory.deactivate("adder", approved=True)
        self.assertIsNone(self.factory.active_version("adder"))
        described = self.factory.describe("adder")
        self.assertEqual(len(described["versions"]), 2)
        self.assertTrue(described["history"])

    def test_rollback_without_previous_raises(self):
        self.factory.create_skill("adder", GOOD_CODE, GOOD_TESTS)
        with self.assertRaises(RuntimeError):
            self.factory.rollback("adder", approved=True)


if __name__ == "__main__":
    unittest.main()

class FirstRunTests(unittest.TestCase):
    def test_wizard_honest_and_completes(self):
        import tempfile
        from eve.first_run import wizard_plan, complete_step, update_plan
        with tempfile.TemporaryDirectory() as d:
            plan = wizard_plan(d)
            self.assertFalse(plan["standalone_without_model"])
            self.assertGreater(plan["model_download_gb"], 2)
            for s in ("model","memory","pairing","autostart"):
                st = complete_step(d, s)
            self.assertTrue(st["done"])
            self.assertTrue(update_plan("0.29.0","0.30.0")["keeps_data"])
