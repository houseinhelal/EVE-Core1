"""Central brain (Workstream B): router, context, memory, reasoning,
conversation. Mock providers live here only — production code never
fakes a model."""

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from eve.context_manager import ContextManager
from eve.conversation import ConversationEngine, classify_speech_act
from eve.memory_system import MemorySystem
from eve.model_provider import GIB
from eve.model_router import (ModelRouter, OfflineProvider,
                              OllamaProvider, ProviderError, model_fits)
from eve.reasoning import ReasoningEngine


class FakeModelProvider:
    name = "fake-model"
    mode = "model"
    capabilities = frozenset({"chat"})

    def __init__(self, text="رد من النموذج", fail=False):
        self.text, self.fail, self.calls = text, fail, 0

    def available(self):
        return {"available": True, "model": "fake:3b", "reason": ""}

    def chat(self, messages, task="chat"):
        self.calls += 1
        if self.fail:
            raise ProviderError("boom")
        return {"ok": True, "text": self.text, "mode": "model",
                "provider": self.name, "model": "fake:3b",
                "error": None}


def fake_opener_factory(tags, chat_payload=None, chat_error=None):
    def opener(request, timeout=None):
        url = request.full_url
        if url.endswith("/api/tags"):
            return io.BytesIO(json.dumps(tags).encode())
        if chat_error is not None:
            raise chat_error
        return io.BytesIO(json.dumps(chat_payload).encode())
    return opener


class ModelRouterTests(unittest.TestCase):
    def setUp(self):
        # Other test modules set EVE_OLLAMA=0 at import; isolate.
        patcher = mock.patch.dict(os.environ, {"EVE_OLLAMA": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("EVE_OLLAMA_MODEL", None)

    def test_offline_declared_when_no_model(self):
        router = ModelRouter(providers=[OfflineProvider()])
        result = router.chat([{"role": "user", "content": "ازيك"}])
        self.assertEqual(result["mode"], "offline")
        self.assertIn("من غير نموذج لغوي", result["text"])
        self.assertEqual(router.status()["mode"], "offline")
        self.assertTrue(router.routing_log)

    def test_model_selected_by_capability_and_logged(self):
        router = ModelRouter(providers=[FakeModelProvider(),
                                        OfflineProvider()])
        self.assertEqual(router.select("chat").name, "fake-model")
        result = router.chat([{"role": "user", "content": "hi"}])
        self.assertEqual((result["mode"], result["model"]),
                         ("model", "fake:3b"))
        self.assertEqual(router.routing_log[-1]["outcome"], "ok")

    def test_router_failure_falls_back_honestly(self):
        router = ModelRouter(providers=[FakeModelProvider(fail=True),
                                        OfflineProvider()])
        result = router.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(result["mode"], "offline")
        self.assertIn("fake-model فشل", result["error"])
        outcomes = [e["outcome"] for e in router.routing_log]
        self.assertTrue(any(o.startswith("failed") for o in outcomes))
        self.assertIn("fallback-offline", outcomes)

    def test_oversized_models_rejected_for_8gb(self):
        self.assertFalse(model_fits("llama3.1:8b")[0])
        self.assertFalse(model_fits("big:3b", 9_000_000_000)[0])
        self.assertTrue(model_fits("qwen2.5:3b", 1_900_000_000)[0])
        # Pin the owner's 8GB machine: without ram_bytes the provider
        # detects the HOST's RAM, so on a 16GB CI runner the 8B model
        # fits and this test fails while passing on an 8GB PC.
        provider = OllamaProvider(ram_bytes=8 * GIB,
                                  opener=fake_opener_factory(
            {"models": [{"name": "llama3.1:8b", "size": 4_700_000_000}]}))
        status = provider.probe()
        self.assertFalse(status["available"])
        self.assertIn("8 جيجا", status["reason"])

    def test_ollama_probe_and_chat_via_fake_opener(self):
        provider = OllamaProvider(ram_bytes=8 * GIB,
                                  opener=fake_opener_factory(
            {"models": [{"name": "qwen2.5:3b", "size": 1_900_000_000},
                        {"name": "nomic-embed-text", "size": 274_000_000}]},
            {"message": {"content": "أهلًا حسين"}}))
        status = provider.probe()
        self.assertTrue(status["available"])
        self.assertEqual(status["model"], "qwen2.5:3b")
        self.assertEqual(status["embedding_model"], "nomic-embed-text")
        result = provider.chat([{"role": "user", "content": "ازيك"}])
        self.assertEqual(result["text"], "أهلًا حسين")
        self.assertEqual(result["mode"], "model")

    def test_ollama_invalid_response_retries_then_raises(self):
        calls = {"n": 0}

        def opener(request, timeout=None):
            if request.full_url.endswith("/api/tags"):
                return io.BytesIO(json.dumps(
                    {"models": [{"name": "qwen2.5:3b",
                                 "size": 1_000_000}]}).encode())
            calls["n"] += 1
            return io.BytesIO(b"not json")

        provider = OllamaProvider(opener=opener, retries=1)
        with self.assertRaises(ProviderError):
            provider.chat([{"role": "user", "content": "x"}])
        self.assertEqual(calls["n"], 2)  # bounded retry, no loop

    def test_ollama_absent_never_raises(self):
        def opener(request, timeout=None):
            raise OSError("connection refused")
        provider = OllamaProvider(opener=opener)
        self.assertFalse(provider.probe()["available"])
        router = ModelRouter(providers=[provider, OfflineProvider()])
        self.assertEqual(router.chat(
            [{"role": "user", "content": "x"}])["mode"], "offline")


class ContextManagerTests(unittest.TestCase):
    def test_isolation_and_relevant_history(self):
        ctx = ContextManager()
        ctx.record_turn("a", "عايز تسويق لمنتج عسل", "تمام، خطة تسويق")
        ctx.record_turn("b", "عايز أذاكر فيزياء", "تمام، خطة مذاكرة")
        relevant = ctx.relevant_history("a", "التسويق للعسل وصل لفين")
        self.assertTrue(relevant)
        self.assertTrue(all("فيزياء" not in r["content"]
                            for r in relevant))
        self.assertEqual(ctx.history("b")[0]["content"],
                         "عايز أذاكر فيزياء")

    def test_restart_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "eve.db")
            ctx = ContextManager(path)
            ctx.record_turn("main", "الهدف هو الربح", "سجلته")
            ctx.set_goal("main", "الربح")
            ctx.add_open_task("main", "اختيار منتج")
            ctx.add_tool_result("main", "marketing", "خطة جاهزة")
            ctx.close()
            reopened = ContextManager(path)
            self.assertEqual(reopened.goal("main"), "الربح")
            self.assertEqual(reopened.open_tasks("main"),
                             ["اختيار منتج"])
            self.assertEqual(reopened.tool_results("main")[0]["tool"],
                             "marketing")
            self.assertEqual(len(reopened.history("main")), 2)
            reopened.close()

    def test_budget_trimming_keeps_facts_in_summary(self):
        ctx = ContextManager(budget_chars=600)
        ctx.record_turn("c", "الهدف هو الربح من منتج واحد",
                        "قررنا نبدأ بمنتج واحد وميزانية صغيرة")
        for i in range(30):
            ctx.record_turn("c", f"كلام عادي رقم {i} " + "حشو " * 20,
                            "رد عادي " + "حشو " * 20)
        built = ctx.build_context("c", query="الهدف والمنتج",
                                  budget_chars=600)
        self.assertTrue(built["trimmed"])
        self.assertLessEqual(
            sum(len(m["content"]) for m in built["messages"]), 700)
        # The fact survives trimming: in the summary of dropped turns
        # and/or kept verbatim as a relevant message.
        kept = built["summary"] + " ".join(
            m["content"] for m in built["messages"])
        self.assertIn("الربح", kept)
        self.assertIn("قررنا", built["summary"])


class MemorySystemTests(unittest.TestCase):
    def test_dedupe_and_explicit_only_policy(self):
        mem = MemorySystem()
        first = mem.remember("هدفي الربح من التسويق", kind="goal")
        again = mem.remember("هدفي الربح من التسويق", kind="goal")
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(again["action"], "duplicate")
        with self.assertRaises(ValueError):
            mem.remember("كلام عادي في الشات", kind="chat")
        self.assertEqual(mem.maybe_extract_and_store("ازيك عامل ايه"),
                         [])
        self.assertEqual(len(mem.facts()), 1)

    def test_conflict_newer_wins_old_superseded(self):
        mem = MemorySystem()
        mem.remember("هدفي الربح السريع", kind="goal")
        result = mem.remember("هدفي دخل ثابت على المدى الطويل",
                              kind="goal")
        self.assertEqual(result["action"], "superseded_old")
        active = mem.facts()
        self.assertEqual(len(active), 1)
        self.assertIn("دخل ثابت", active[0]["text"])
        all_rows = mem.facts(include_superseded=True)
        self.assertEqual({r["status"] for r in all_rows},
                         {"active", "superseded"})
        self.assertEqual(mem.profile()["goal"], active[0]["text"])

    def test_correction_deletion_and_inference_labeling(self):
        mem = MemorySystem()
        stored = mem.remember("اسمي حسين", kind="profile")
        mem.correct("اسمي حسين هلال", memory_id=stored["id"])
        self.assertIn("هلال", mem.profile()["name"])
        guess = mem.remember("يمكن بيحب الشغل بالليل",
                             kind="inference", confidence=0.99)
        self.assertLessEqual(guess["confidence"], 0.6)
        self.assertEqual(guess["source"], "eve-inference")
        self.assertTrue(mem.forget(guess["id"]))
        self.assertEqual(mem.recall("الشغل بالليل"), [])

    def test_recall_lexical_synonyms_declared_and_short_term(self):
        mem = MemorySystem()
        mem.remember("الهدف هو الربح من بيع منتج واحد", kind="goal")
        mem.remember_short("s1", "بنجهز حملة الأسبوع ده")
        hits = mem.recall("عايز مكسب من السلعة", session_id="s1")
        self.assertTrue(hits)
        self.assertEqual(hits[0]["method"], "lexical-tfidf+synonyms")
        self.assertEqual(len(mem.short_term("s1")), 1)
        self.assertEqual(mem.short_term("other"), [])

    def test_embedding_hook_used_when_present(self):
        vectors = {"ربح": [1.0, 0.0], "مكسب": [0.99, 0.01],
                   "فيزياء": [0.0, 1.0]}

        def embedder(text):
            for word, vec in vectors.items():
                if word in text:
                    return vec
            return [0.5, 0.5]

        mem = MemorySystem(embedder=embedder)
        mem.remember("الهدف ربح", kind="goal")
        mem.remember("بحب فيزياء", kind="preference")
        hits = mem.recall("مكسب")
        self.assertEqual(hits[0]["method"], "embedding")
        self.assertIn("ربح", hits[0]["text"])

    def test_memory_restart_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "eve.db")
            MemorySystem(path).remember("اسمي حسين", kind="profile")
            reopened = MemorySystem(path)
            self.assertEqual(reopened.profile()["name"], "اسمي حسين")
            reopened.close()


class ReasoningTests(unittest.TestCase):
    def test_decompose_declares_deterministic_offline(self):
        engine = ReasoningEngine(router=ModelRouter(
            providers=[OfflineProvider()]))
        plan = engine.decompose("ابيع منتج بمتجر وتسويق")
        self.assertEqual(plan.source, "deterministic-offline")
        self.assertTrue(any(s.tool == "commerce" for s in plan.steps))
        self.assertTrue(any(s.needs_approval for s in plan.steps))
        self.assertTrue(all(
            s.depends_on == ([s.id - 1] if s.id > 1 else [])
            for s in plan.steps))

    def test_execute_verifies_and_never_claims_unexecuted(self):
        engine = ReasoningEngine()
        # Planning about marketing is not a sensitive act: no gate.
        plan = engine.decompose("خطة تسويق لمنتج")
        self.assertFalse(any(s.needs_approval for s in plan.steps))
        report = engine.execute(
            plan, approved=False,
            executor=lambda step, goal: {"ok": True,
                                         "output": f"نفذت {step.tool}"})
        self.assertEqual(report["state"], "done")
        self.assertEqual(report["done_steps"], report["total_steps"])
        # An actual sensitive act is gated, and the gated step is
        # never reported done before approval.
        plan = engine.decompose("ادفع فلوس الاعلان واشتري منتج")
        report = engine.execute(
            plan, approved=False,
            executor=lambda step, goal: {"ok": True,
                                         "output": f"نفذت {step.tool}"})
        self.assertEqual(report["state"], "awaiting_approval")
        blocked = [s for s in report["steps"]
                   if s["status"] == "blocked"]
        self.assertTrue(blocked)
        self.assertTrue(all(s["status"] != "done" for s in blocked))
        report2 = engine.execute(
            plan, approved=True,
            executor=lambda step, goal: {"ok": True, "output": "تمام"})
        self.assertEqual(report2["state"], "done")
        self.assertEqual(report2["done_steps"], report2["total_steps"])

    def test_empty_result_is_not_done_and_replan_bounded(self):
        engine = ReasoningEngine(max_retries=1, max_replans=1)
        plan = engine.decompose("مهمة عادية")
        calls = {"n": 0}

        def executor(step, goal):
            calls["n"] += 1
            return {"ok": True, "output": ""}  # empty = not verified

        report = engine.execute(plan, approved=True, executor=executor)
        self.assertEqual(report["state"], "failed")
        self.assertEqual(report["done_steps"], 0)
        self.assertLessEqual(calls["n"], 6)  # retries+replan bounded
        self.assertIn("replan", report["transitions"])

    def test_time_budget_and_step_cap(self):
        ticks = iter([0.0] + [1000.0] * 50)
        engine = ReasoningEngine(max_steps=3, time_budget_s=10,
                                 clock=lambda: next(ticks))
        plan = engine.decompose("ابيع منتج وتسويق ومتجر وقناة")
        self.assertLessEqual(len(plan.steps), 3)
        report = engine.execute(
            plan, approved=True,
            executor=lambda s, g: {"ok": True, "output": "x"})
        self.assertEqual(report["state"], "failed")
        self.assertEqual(report["done_steps"], 0)

    def test_model_plan_validated_against_tools(self):
        good = FakeModelProvider(text=json.dumps(
            [{"action": "خطة تسويق", "tool": "marketing",
              "needs_approval": False}]))
        engine = ReasoningEngine(router=ModelRouter(
            providers=[good, OfflineProvider()]))
        plan = engine.decompose("تسويق منتج")
        self.assertEqual(plan.source, "model")
        bad = FakeModelProvider(text=json.dumps(
            [{"action": "x", "tool": "not_a_tool"}]))
        engine2 = ReasoningEngine(router=ModelRouter(
            providers=[bad, OfflineProvider()]))
        self.assertEqual(engine2.decompose("تسويق").source,
                         "deterministic-offline")


def offline_engine(**kwargs):
    kwargs.setdefault("router", ModelRouter(providers=[OfflineProvider()]))
    kwargs.setdefault("tool_runner", lambda tool, arg: {
        "tool": tool, "label": tool, "ok": True,
        "output": f"نتيجة {tool} عن {arg}", "error": None})
    return ConversationEngine(**kwargs)


class ConversationTests(unittest.TestCase):
    def test_housein_examples_flow(self):
        engine = offline_engine()
        greeting = engine.respond("ازيك")
        self.assertEqual(greeting["act"], "greeting")
        self.assertEqual(greeting["mode"], "offline")
        topic = engine.respond("تسويق الكتروني")
        self.assertIn("marketing", topic["tools_used"])
        goal = engine.respond("الهدف هو الربح")
        self.assertEqual(goal["act"], "goal_statement")
        self.assertIn("مش مضمون", goal["reply"])
        self.assertTrue(goal["stored_memory"])
        tasks = engine.respond("ايه مهامك")
        self.assertIn("مهامي", tasks["reply"])
        approved = engine.respond("موافق")
        self.assertIn("موافقتك وصلت", approved["reply"])

    def test_follow_ups_use_context(self):
        engine = offline_engine()
        engine.respond("الهدف هو الربح")
        engine.respond("عسل طبيعي")  # answers product question
        why = engine.respond("ليه")
        self.assertEqual(why["follow_up"], "why")
        self.assertIn("آخر رد مني", why["reply"])
        do_it = engine.respond("اعمل كده")
        self.assertIsNotNone(do_it["plan"])
        change = engine.respond("غير دي")
        self.assertIsNotNone(change["clarifying_question"])
        self.assertIn("أغيّر إيه بالظبط", change["reply"])

    def test_continue_and_correction_and_cancel(self):
        engine = offline_engine()
        engine.respond("تسويق الكتروني")
        cont = engine.respond("كمل")
        self.assertIn("تسويق", cont["reply"])
        fix = engine.respond("اصلاح")
        self.assertIsNotNone(fix["clarifying_question"])
        corrected = engine.respond("قصدي الهدف دخل ثابت")
        self.assertIn("اتصلحت", corrected["reply"])
        cancelled = engine.respond("وقف")
        self.assertEqual(cancelled["act"], "cancel")
        self.assertIn("وقفت", cancelled["reply"])

    def test_clarifying_question_names_ambiguous_part(self):
        engine = offline_engine()
        result = engine.respond("اعملها")
        self.assertIsNotNone(result["clarifying_question"])
        self.assertIn("اعملها", result["reply"])
        unknown = engine.respond("بطاطس")
        self.assertIn("بطاطس", unknown["reply"])
        self.assertIsNotNone(unknown["clarifying_question"])

    def test_conversation_isolation_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "eve.db")
            engine = offline_engine(db_path=path)
            engine.respond("الهدف هو الربح", "desktop")
            other = engine.respond("ازيك", "android")
            self.assertNotIn("الربح", other["reply"])
            reopened = offline_engine(db_path=path)
            greeting = reopened.respond("ازيك", "desktop")
            self.assertIn("الربح", greeting["reply"])

    def test_model_routes_ordinary_chat_offline_otherwise(self):
        router = ModelRouter(providers=[
            FakeModelProvider(text="رد النموذج المحلي"),
            OfflineProvider()])
        engine = offline_engine(router=router)
        result = engine.respond("احكيلي عن يومك وحياتك عموما كده")
        self.assertEqual(result["mode"], "model")
        self.assertEqual(result["reply"], "رد النموذج المحلي")
        # General conversation (incl. greetings) goes through the
        # model when one is available; safety/task acts stay rules.
        self.assertEqual(engine.respond("ازيك")["mode"], "model")
        self.assertEqual(engine.respond("وقف")["mode"], "offline")

    def test_classify_speech_acts(self):
        cases = {"ازيك": "greeting", "ايه مهامك؟": "question",
                 "اعملي خطة تسويق": "request", "موافق": "approval",
                 "وقف": "cancel", "مش موافق": "objection",
                 "اصلاح": "correction", "كمل": "follow_up",
                 "الهدف هو الربح": "goal_statement"}
        for text, act in cases.items():
            self.assertEqual(classify_speech_act(text)["act"], act, text)


if __name__ == "__main__":
    unittest.main()
