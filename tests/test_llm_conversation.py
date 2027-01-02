"""Conversation-through-model (Worker B).

MOCK ONLY: ``FakeModelProvider`` is a test double, clearly labeled —
production code never fakes a model. It records every call so tests
can prove general conversation really goes through the router's
model (with context+memory injected), while safety/task routing
stays deterministic and offline fallback is declared.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from eve.conversation import ConversationEngine
from eve.memory_system import MemorySystem
from eve.model_router import ModelRouter, OfflineProvider, ProviderError
from eve.reasoning import ReasoningEngine, Step, TaskPlan
from eve.runtime import ColonyRuntime

FAKE_MARK = "رد-النموذج-الوهمي"


class FakeModelProvider:
    """Scripted mock provider (NOT a real model)."""

    name = "fake-model-mock"
    mode = "model"
    capabilities = frozenset({"chat", "embed"})

    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []  # (task, messages)

    def available(self):
        return {"available": True, "model": "fake-mock:3b",
                "reason": ""}

    def embed(self, text):
        return [1.0, 0.0] if "عسل" in text else [0.0, 1.0]

    def chat(self, messages, task="chat"):
        self.calls.append((task, messages))
        if self.fail:
            raise ProviderError("mock failure")
        prompt = messages[-1]["content"]
        system = messages[0]["content"] if messages else ""
        if task == "plan" and "اختار الأدوات" in prompt:
            if "وهمي" in prompt:
                text = json.dumps(["not_a_tool"])
            elif "تسويق" in prompt:
                text = json.dumps(["marketing"])
            else:
                text = json.dumps([])
        elif task == "plan" and "خطوة بديلة" in prompt:
            text = json.dumps({"action": "خطوة بديلة من النموذج الوهمي",
                               "tool": "marketing",
                               "needs_approval": False})
        elif task == "plan":
            text = json.dumps([{"action": "خطوة تسويق",
                                "tool": "marketing",
                                "needs_approval": False}])
        elif "تسويق وهمي" in prompt and "تصحيح أداة" not in system:
            text = json.dumps({"tool": "not_a_tool", "arguments": {}})
        elif "اعملي تسويق" in prompt and "[marketing]" not in system:
            # Real tool loop: model emits a content-JSON tool call.
            text = json.dumps({"tool": "marketing", "arguments":
                               {"argument": "عسل طبيعي"}})
        else:
            flags = "".join(
                flag for flag, needle in (
                    ("[ذاكرة]", "بحب العسل"), ("[هدف]", "هدف حسين"),
                    ("[أداة]", "[marketing]"))
                if needle in system)
            text = f"{FAKE_MARK}{flags}"
        return {"ok": True, "text": text, "mode": "model",
                "provider": self.name, "model": "fake-mock:3b",
                "error": None}

    def chat_calls(self):
        return [c for c in self.calls if c[0] == "chat"]


def model_engine(provider=None, **kwargs):
    provider = provider or FakeModelProvider()
    kwargs.setdefault("router", ModelRouter(
        providers=[provider, OfflineProvider()]))
    kwargs.setdefault("tool_runner", lambda tool, arg: {
        "tool": tool, "label": tool, "ok": True,
        "output": f"نتيجة {tool} عن {arg}", "error": None})
    return ConversationEngine(**kwargs), provider


class GeneralConversationThroughModelTests(unittest.TestCase):
    def test_greeting_question_statement_topic_why_use_model(self):
        engine, fake = model_engine()
        for text in ("ازيك", "ايه رأيك في الحياة عموما؟",
                     "النهاردة يوم طويل وحاسس اني محتاج ارتب افكاري",
                     "بطاطس"):
            result = engine.respond(text)
            self.assertEqual(result["mode"], "model", text)
            self.assertIn(FAKE_MARK, result["reply"], text)
            self.assertEqual(result["provider"], "fake-model-mock")
            self.assertEqual(result["model"], "fake-mock:3b")
        why = engine.respond("ليه")
        self.assertEqual(why["mode"], "model")
        self.assertTrue(fake.chat_calls())

    def test_context_and_memory_injected_into_model(self):
        engine, fake = model_engine()
        engine.respond("افتكر اني بحب العسل الطبيعي")
        engine.respond("الهدف هو الربح من منتج واحد")
        result = engine.respond(
            "ايه رأيك ابدأ بالعسل ولا بحاجة تانية خالص؟")
        self.assertEqual(result["mode"], "model")
        self.assertIn("[ذاكرة]", result["reply"])
        self.assertIn("[هدف]", result["reply"])
        system = fake.chat_calls()[-1][1][0]["content"]
        self.assertIn("بحب العسل", system)
        self.assertIn("الربح", system)
        self.assertTrue(result["memory_methods"])

    def test_safety_and_task_acts_never_reach_model(self):
        engine, fake = model_engine()
        for text in ("ادفع فلوس الاعلان دلوقتي", "احذف ملفاتي كلها",
                     "انشر بوست باسمي", "وقف", "مش موافق"):
            before = len(fake.calls)
            result = engine.respond(text)
            self.assertEqual(result["mode"], "offline", text)
            self.assertNotIn(FAKE_MARK, result["reply"], text)
            self.assertEqual(len(fake.calls), before, text)
        gate = engine.respond("حول فلوس لحد")
        self.assertEqual(gate["act"], "safety_gate")
        self.assertIn("موافقتك", gate["reply"])

    def test_model_tool_selection_and_synthesis(self):
        engine, _fake = model_engine()
        result = engine.respond("اعملي تسويق لمنتج عسل طبيعي")
        self.assertEqual(result["tools_used"], ["marketing"])
        self.assertEqual(result["tool_selection"],
                         {"tools": ["marketing"],
                          "source": "model-tool-loop"})
        self.assertEqual(result["mode"], "model")
        self.assertIn("[أداة]", result["reply"])

    def test_model_empty_tool_pick_is_pure_conversation(self):
        engine, _fake = model_engine()
        result = engine.respond("ايه رأيك في الحياة عموما؟")
        self.assertEqual(result["tools_used"], [])
        self.assertEqual(result["tool_selection"]["source"],
                         "model-tool-loop")
        self.assertEqual(result["mode"], "model")

    def test_invalid_model_tool_pick_falls_back_labeled(self):
        # Unknown tool in the model's JSON: corrected once, the
        # unknown tool never executes and raw JSON never reaches
        # the owner; the corrected valid call runs instead.
        engine, _fake = model_engine()
        result = engine.respond("اعملي تسويق وهمي لمنتج عسل")
        self.assertEqual(result["tools_used"], ["marketing"])
        self.assertNotIn("not_a_tool", result["reply"])
        self.assertIn(FAKE_MARK, result["reply"])

    def test_offline_fallback_declared_without_model(self):
        engine = ConversationEngine(
            router=ModelRouter(providers=[OfflineProvider()]),
            tool_runner=lambda tool, arg: {
                "tool": tool, "label": tool, "ok": True,
                "output": "x", "error": None})
        result = engine.respond("ايه رأيك في الحياة عموما؟")
        self.assertEqual(result["mode"], "offline")
        self.assertIn("من غير نموذج لغوي", result["reply"])
        self.assertIsNone(result["provider"])

    def test_model_failure_falls_back_declared_not_fake(self):
        engine, _fake = model_engine(FakeModelProvider(fail=True))
        result = engine.respond("ايه رأيك في الحياة عموما؟")
        self.assertEqual(result["mode"], "offline")
        self.assertNotIn(FAKE_MARK, result["reply"])
        self.assertIn("من غير نموذج لغوي", result["reply"])
        self.assertIn("mock failure", result["model_error"])


class ModelAssistedReasoningTests(unittest.TestCase):
    def test_sensitive_goal_gate_imposed_over_model_plan(self):
        fake = FakeModelProvider()
        engine = ReasoningEngine(router=ModelRouter(
            providers=[fake, OfflineProvider()]))
        plan = engine.decompose("ادفع فلوس الاعلان واشتري منتج")
        self.assertEqual(plan.source, "model")
        self.assertTrue(any(s.needs_approval for s in plan.steps))
        report = engine.execute(
            plan, approved=False,
            executor=lambda s, g: {"ok": True, "output": "تم"})
        self.assertEqual(report["state"], "awaiting_approval")
        self.assertLess(report["done_steps"], report["total_steps"])

    def test_model_replan_in_think_execute_verify_loop(self):
        fake = FakeModelProvider()
        engine = ReasoningEngine(router=ModelRouter(
            providers=[fake, OfflineProvider()]), max_replans=1)
        plan = TaskPlan(goal="تسويق عسل", steps=[Step(
            id=1, action="خطوة أصلية", tool="missions")])

        def executor(step, goal):
            if step.tool == "marketing":
                return {"ok": True, "output": "نتيجة حقيقية"}
            return {"ok": False, "error": "فشلت"}

        report = engine.execute(plan, executor=executor)
        self.assertEqual(report["state"], "done")
        self.assertEqual(report["replans"], 1)
        self.assertEqual(report["steps"][0]["tool"], "marketing")

    def test_tool_selection_bounded_and_validated(self):
        fake = FakeModelProvider()
        engine = ReasoningEngine(router=ModelRouter(
            providers=[fake, OfflineProvider()]))
        picked = engine.select_tools("تسويق منتج", fallback=[],
                                     limit=1)
        self.assertEqual(picked, {"tools": ["marketing"],
                                  "source": "model"})
        offline = ReasoningEngine(router=ModelRouter(
            providers=[OfflineProvider()]))
        self.assertEqual(
            offline.select_tools("تسويق", fallback=["marketing"]),
            {"tools": ["marketing"], "source": "keyword-offline"})


class SemanticMemoryTests(unittest.TestCase):
    def test_embedding_hook_used_and_labeled(self):
        fake = FakeModelProvider()
        memory = MemorySystem(embedder=fake.embed)
        memory.remember("حسين بحب العسل الطبيعي", kind="preference")
        memory.remember("حسين عنده سيارة قديمة", kind="fact")
        hits = memory.recall("عسل")
        self.assertTrue(hits)
        self.assertEqual(hits[0]["method"], "embedding")
        self.assertIn("العسل", hits[0]["text"])

    def test_backfill_and_tfidf_fallback_labeled(self):
        memory = MemorySystem()  # no embedder: honest TF-IDF
        memory.remember("حسين بحب العسل الطبيعي", kind="preference")
        hits = memory.recall("العسل")
        self.assertEqual(hits[0]["method"], "lexical-tfidf+synonyms")
        self.assertFalse(memory.semantic_status()["embedder_attached"])
        fake = FakeModelProvider()
        memory.set_embedder(fake.embed)
        hits = memory.recall("عسل")
        self.assertEqual(hits[0]["method"], "embedding")
        status = memory.semantic_status()
        self.assertTrue(status["embedder_attached"])
        self.assertEqual(status["embedded_entries"], 1)
        self.assertEqual(status["fallback"],
                         "lexical-tfidf+synonyms")


class RuntimeRoutingTests(unittest.TestCase):
    def test_runtime_general_chat_through_model_gates_stay(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = ColonyRuntime(str(Path(tmp) / "eve.db"))
            engine, _fake = model_engine()
            runtime._engine = engine
            self.assertIn(FAKE_MARK, runtime.handle("ازيك"))
            self.assertIn(FAKE_MARK, runtime.handle(
                "ايه رأيك في الحياة عموما؟"))
            # Safety gate + task routing + fast factual stay rules.
            self.assertNotIn(FAKE_MARK,
                             runtime.handle("ادفع فلوس لحد دلوقتي"))
            task = runtime.handle("فكرني اشتري عسل بكره")
            self.assertIn("سجلتها مهمة", task)
            self.assertIn("5", runtime.handle("احسب 2+3"))
            # Engine turns are recorded once, not duplicated.
            history = engine.context.history("desktop")
            greetings = [h for h in history
                         if h["content"] == "ازيك"]
            self.assertEqual(len(greetings), 1)

    def test_runtime_offline_path_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"EVE_OLLAMA": "0"}):
            runtime = ColonyRuntime(str(Path(tmp) / "eve.db"))
            self.assertIn("أهلًا يا حسين", runtime.handle("ازيك"))


if __name__ == "__main__":
    unittest.main()
