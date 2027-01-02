"""Workstream B: layered memory, planning checkpoint/cancel,
tool registry validation/permissions/performance, perception."""
import json
import tempfile
import threading
import unittest
from pathlib import Path

from eve.memory_system import MemorySystem
from eve.orchestrator import run_tool, self_check, validate_registry
from eve.reasoning import ReasoningEngine, Step, TaskPlan
from eve.research import ResearchEngine, source_registry
from eve.zooids.perception import perceive


class LayeredMemoryTests(unittest.TestCase):
    def test_all_layers_store_recall_and_validate(self):
        mem = MemorySystem()
        mem.remember_short("s1", "بنجهز حملة العسل")
        mem.remember("امبارح جربنا إعلان العسل", kind="event",
                     layer="episodic", source="session-log")
        mem.remember("العسل الطبيعي منتج غذائي", kind="fact",
                     layer="semantic")
        mem.remember("راجع السعر قبل نشر أي منتج", kind="rule",
                     layer="procedural")
        mem.remember("هدفي دخل ثابت", kind="goal", layer="goal")
        mem.remember("ما عنديش نموذج محلي مثبت", kind="limit",
                     layer="self", source="self-model")
        counts = mem.layer_counts()
        for layer in ("short", "episodic", "semantic", "procedural",
                      "goal", "self"):
            self.assertEqual(counts[layer]["active"], 1, layer)
        hits = mem.recall("إعلان العسل", session_id="s1")
        self.assertTrue(any(h["layer"] == "episodic" for h in hits))
        only = mem.recall("العسل", layers=["semantic"])
        self.assertTrue(all(h["layer"] == "semantic" for h in only))
        with self.assertRaises(ValueError):  # kind not in layer
            mem.remember("حدث", kind="event", layer="semantic")
        with self.assertRaises(ValueError):  # unknown layer
            mem.remember("x", kind="fact", layer="dream")
        with self.assertRaises(ValueError):  # provenance required
            mem.remember("حقيقة", kind="fact", source="")

    def test_provenance_access_and_duplicate_no_embedding_leak(self):
        mem = MemorySystem(embedder=lambda t: [1.0, 0.0])
        stored = mem.remember(
            "الربح من العسل", kind="fact", source="research",
            provenance={"url": "https://ar.wikipedia.org/wiki/x",
                        "tool": "research"})
        self.assertEqual(stored["provenance"]["tool"], "research")
        dup = mem.remember("الربح من العسل", kind="fact")
        self.assertEqual(dup["action"], "duplicate")
        self.assertNotIn("embedding", dup)
        self.assertNotIn("normalized", dup)
        mem.recall("الربح")
        prov = mem.provenance_of(stored["id"])
        self.assertEqual(prov["source"], "research")
        self.assertGreaterEqual(prov["access_count"], 1)

    def test_hard_delete_and_subject_delete_include_superseded(self):
        mem = MemorySystem()
        mem.remember("اسمي حسين", kind="profile")
        mem.remember("اسمي حسين هلال", kind="profile")
        self.assertEqual(len(mem.facts(include_superseded=True)), 2)
        self.assertEqual(mem.forget_subject("name"), 2)
        self.assertEqual(mem.facts(include_superseded=True), [])
        one = mem.remember("بحب الشاي", kind="preference")
        self.assertTrue(mem.forget(one["id"]))
        self.assertFalse(mem.forget(one["id"]))
        self.assertIsNone(mem.provenance_of(one["id"]))

    def test_consolidation_contradictions_export_import(self):
        mem = MemorySystem()
        mem.remember("المنتج عسل طبيعي", kind="fact", layer="semantic")
        mem.remember("المنتج عسل طبيعي", kind="event", layer="episodic")
        mem.remember("مش بحب الشغل بالليل", kind="preference")
        mem.remember("بحب الشغل بالليل", kind="preference",
                     subject="night-work")
        mem.remember_short("s1", "ملحوظة قديمة")
        report = mem.consolidate(working_ttl_s=0, now=10**10)
        self.assertEqual(report["duplicates_merged"], 1)
        self.assertEqual(report["working_expired"], 1)
        self.assertTrue(any(c["kind"] == "negation"
                            for c in report["contradictions"]))
        exported = mem.export_data(include_superseded=True)
        json.dumps(exported)  # must be plain JSON
        fresh = MemorySystem()
        result = fresh.import_data(exported)
        self.assertEqual(result["rejected"], [])
        self.assertGreaterEqual(result["imported"], 3)
        bad = fresh.import_data({**exported, "entries": [
            {"text": "x", "kind": "chat", "layer": "long"}]})
        self.assertEqual(len(bad["rejected"]), 1)
        with self.assertRaises(ValueError):
            fresh.import_data({"format": "other", "entries": []})


class PlanningTests(unittest.TestCase):
    def _plan(self):
        return TaskPlan(goal="هدف", steps=[
            Step(id=1, action="أ", tool="missions"),
            Step(id=2, action="ب", tool="missions", depends_on=[1]),
            Step(id=3, action="ج", tool="missions", depends_on=[2])])

    def test_checkpoint_resume_never_reruns_done(self):
        engine = ReasoningEngine()
        plan = self._plan()
        calls = []

        def flaky(step, goal):
            calls.append(step.id)
            if step.id == 2 and calls.count(2) == 1:
                return {"ok": False, "error": "boom"}
            return {"ok": True, "output": f"done {step.id}"}

        engine1 = ReasoningEngine(max_retries=0, max_replans=0)
        report = engine1.execute(plan, executor=flaky)
        self.assertEqual(report["state"], "failed")
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "plan.json")
            engine.checkpoint(plan, path)
            restored = ReasoningEngine.load_checkpoint(path)
        self.assertEqual(restored.plan_id, plan.plan_id)
        self.assertEqual(restored.steps[0].status, "done")
        restored.steps[1].status = "pending"  # owner retries step 2
        calls.clear()
        report = engine.execute(restored, executor=flaky)
        self.assertEqual(report["state"], "done")
        self.assertNotIn(1, calls)  # done step not re-run

    def test_cancel_and_resume(self):
        engine = ReasoningEngine()
        plan = self._plan()
        event = threading.Event()
        event.set()
        report = engine.execute(
            plan, executor=lambda s, g: {"ok": True, "output": "x"},
            cancel_event=event)
        self.assertEqual(report["state"], "cancelled")
        self.assertEqual(report["done_steps"], 0)
        report = engine.execute(
            plan, executor=lambda s, g: {"ok": True, "output": "x"})
        self.assertEqual(report["state"], "cancelled")  # needs resume
        report = engine.execute(
            plan, executor=lambda s, g: {"ok": True, "output": "x"},
            resume=True)
        self.assertEqual(report["state"], "done")

    def test_needs_input_resume_gets_fresh_attempts(self):
        engine = ReasoningEngine(max_retries=0, max_replans=0)
        plan = TaskPlan(goal="تسويق", steps=[
            Step(id=1, action="حملة", tool="marketing")])
        for _ in range(3):  # repeated missing input must not replan
            report = engine.execute(plan, executor=lambda s, g: {
                "ok": True, "needs_input": True,
                "missing": ["product"], "output": "المنتج إيه؟"})
            self.assertEqual(report["state"], "needs_input")
            self.assertEqual(plan.steps[0].tool, "marketing")
        report = engine.execute(plan, executor=lambda s, g: {
            "ok": True, "output": "حملة عسل",
            "slots": {"product": "عسل"}})
        self.assertEqual(report["state"], "done")

    def test_unknown_dependency_fails_honestly_and_backoff(self):
        engine = ReasoningEngine()
        plan = TaskPlan(goal="x", steps=[
            Step(id=1, action="أ", tool="missions", depends_on=[99])])
        report = engine.execute(
            plan, executor=lambda s, g: {"ok": True, "output": "x"})
        self.assertEqual(report["state"], "failed")
        sleeps = []
        engine = ReasoningEngine(max_retries=2, max_replans=0,
                                 retry_delay_s=0.5,
                                 sleeper=sleeps.append)
        plan = TaskPlan(goal="x", steps=[
            Step(id=1, action="أ", tool="missions")])
        engine.execute(plan, executor=lambda s, g: {
            "ok": False, "error": "no"})
        self.assertEqual(sleeps, [0.5, 1.0])

    def test_checkpoint_written_during_execute(self):
        engine = ReasoningEngine()
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "cp.json")
            report = engine.execute(
                self._plan(),
                executor=lambda s, g: {"ok": True, "output": "x"},
                checkpoint_path=path)
            self.assertEqual(report["state"], "done")
            restored = ReasoningEngine.load_checkpoint(path)
            self.assertEqual(restored.state, "done")


class ToolRegistryTests(unittest.TestCase):
    def test_registry_valid_and_results_measured(self):
        self.assertTrue(validate_registry()["ok"],
                        validate_registry()["problems"])
        result = run_tool("finance", argument="قرض 10000 فايدة 10% 12 شهر")
        self.assertIn("duration_ms", result)
        self.assertEqual(result["permissions"], ["compute"])
        self.assertEqual(result["risk"], "low")

    def test_validation_and_permission_gate(self):
        self.assertEqual(run_tool("nope")["status"], "invalid_tool")
        self.assertEqual(run_tool("finance", argument=123)["status"],
                         "invalid_argument")
        self.assertEqual(
            run_tool("finance", argument="x" * 20001)["status"],
            "invalid_argument")
        denied = run_tool("live_data", argument="سعر الدولار",
                          allowed_permissions={"compute"})
        self.assertEqual(denied["status"], "permission_denied")
        self.assertFalse(denied["ok"])

    def test_self_check_reports_registry_and_slowest(self):
        report = self_check()
        self.assertTrue(report["registry"]["ok"])
        self.assertIn("duration_ms", report)
        self.assertIn("tool", report["slowest_tool"])


class PerceptionResearchTests(unittest.TestCase):
    def test_perceive_structured(self):
        percept = perceive("احسب سعر 500 جنيه من https://example.com ؟")
        self.assertEqual(percept["language"], "mixed")
        self.assertTrue(percept["is_question"])
        self.assertIn("500", percept["numbers"])
        self.assertEqual(percept["urls"], ["https://example.com"])
        self.assertIn("احسب", percept["command_cues"])

    def test_source_registry_declared_and_dedupe_by_content(self):
        registry = source_registry()
        self.assertEqual({r["host"] for r in registry},
                         {"ar.wikipedia.org", "en.wikipedia.org",
                          "api.duckduckgo.com"})
        hit = {"title": "العسل", "snippet": "العسل غذاء طبيعي حلو"}

        def fetch(url, timeout):
            if "duckduckgo" in url:
                return {"Heading": "العسل",
                        "AbstractURL": "https://example.org/honey",
                        "AbstractText": "العسل غذاء طبيعي حلو"}
            if "summary" in url:
                return {"title": "العسل", "extract": "العسل غذاء طبيعي",
                        "content_urls": {"desktop": {
                            "page": "https://ar.wikipedia.org/wiki/x"}}}
            return {"query": {"search": [hit]}}

        result = ResearchEngine(fetch=fetch).research("ايه هو العسل")
        self.assertTrue(result["ok"])
        # Same text from two hosts = one source, not corroboration.
        self.assertEqual(len(result["sources"]), 1)
        self.assertGreaterEqual(
            result["perception"]["sources_attempted"], 2)
        self.assertIn("ar.wikipedia.org",
                      result["perception"]["registry_hosts"])


if __name__ == "__main__":
    unittest.main()


class ConversationIntegrationTests(unittest.TestCase):
    def test_research_recorded_episodically_with_provenance(self):
        from eve.conversation import ConversationEngine
        from eve.model_router import ModelRouter, OfflineProvider

        def fetch(url, timeout):
            if "summary" in url:
                return {"title": "العسل", "extract": "العسل غذاء طبيعي",
                        "content_urls": {"desktop": {
                            "page": "https://ar.wikipedia.org/wiki/x"}}}
            if "duckduckgo" in url:
                return {}
            return {"query": {"search": [
                {"title": "العسل", "snippet": "العسل غذاء طبيعي"}]}}

        engine = ConversationEngine(
            router=ModelRouter(providers=[OfflineProvider()]),
            research_engine=ResearchEngine(fetch=fetch))
        reply = engine.respond("ابحث عن العسل")
        self.assertIn("العسل", reply["reply"])
        episodic = engine.memory.entries(layer="episodic")
        self.assertEqual(len(episodic), 1)
        self.assertEqual(episodic[0]["source"], "research")
        self.assertEqual(episodic[0]["provenance"]["tool"], "research")
        # Research excerpts are not promoted to owner facts.
        self.assertEqual(engine.memory.facts(), [])

    def test_plan_checkpoint_roundtrip_through_conversation(self):
        from eve.conversation import ConversationEngine
        plan = TaskPlan(goal="هدف", steps=[
            Step(id=1, action="حملة", tool="marketing",
                 status="blocked", missing=["product"],
                 error="محتاجة منتج")], cancelled=False)
        restored = ConversationEngine._plan_from_dict(plan.to_dict())
        self.assertEqual(restored.plan_id, plan.plan_id)
        self.assertEqual(restored.steps[0].missing, ["product"])
        self.assertEqual(restored.steps[0].required_slots, ["product"])
