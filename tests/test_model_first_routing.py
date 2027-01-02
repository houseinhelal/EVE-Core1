"""Model-first routing acceptance (varied Egyptian probes).

MOCK ONLY: the provider below is a labeled test double recording
every call; production never fakes a model.  Probes prove that with
a model present, substring templates (الجو / بحث عن outline /
channel plan / profile capture / 50-50 decision) no longer preempt
it, safety gates fire only on execution (not discussion/negation),
anchored state/arithmetic/factual rules still work, research
failure falls to the model, the tool loop really executes, and the
offline fallback is varied/context-aware with factual->research.
"""

import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from eve.commands import safety_execution_gate, normalize_arabic
from eve.conversation import (_SYSTEM_PROMPT, ConversationEngine,
                              parse_tool_calls)
from eve.model_router import ModelRouter, OfflineProvider
from eve.runtime import ColonyRuntime

MARK = "رد-النموذج-الوهمي"


class FakeModelProvider:
    name = "fake-model-mock"
    mode = "model"
    capabilities = frozenset({"chat", "embed"})

    def __init__(self, script=None):
        self.calls = []
        self.script = list(script or [])

    def available(self):
        return {"available": True, "model": "fake-mock:3b",
                "reason": ""}

    def embed(self, text):
        return None

    def chat(self, messages, task="chat"):
        self.calls.append((task, messages))
        if self.script:
            text = self.script.pop(0)
        elif task == "plan":
            text = json.dumps([])
        else:
            text = MARK
        return {"ok": True, "text": text, "mode": "model",
                "provider": self.name, "model": "fake-mock:3b",
                "error": None}


def model_engine(provider=None, **kwargs):
    provider = provider or FakeModelProvider()
    kwargs.setdefault("router", ModelRouter(
        providers=[provider, OfflineProvider()]))
    kwargs.setdefault("tool_runner", lambda tool, arg: {
        "tool": tool, "label": tool, "ok": True,
        "output": f"نتيجة {tool} الحقيقية عن {arg}", "error": None})
    return ConversationEngine(**kwargs), provider


class FailingResearch:
    def research(self, query):
        return {"ok": False, "mode": "offline", "sources": [],
                "errors": ["no source"],
                "summary": "البحث فشل: مفيش مصدر رد."}


class OkResearch:
    def research(self, query):
        return {"ok": True, "mode": "web", "errors": [],
                "sources": [{"title": "مصدر", "url": "https://x.test"}],
                "summary": "معلومة من المصدر [1]."}


class ModelFirstRuntimeProbes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.runtime = ColonyRuntime(str(Path(self.tmp.name) / "e.db"))
        self.engine, self.fake = model_engine()
        self.runtime._engine = self.engine

    def tearDown(self):
        self.tmp.cleanup()

    def test_substring_templates_no_longer_preempt_model(self):
        probes = [
            "الجو حلو النهاردة وحاسس اني عايز اخرج اتمشى",
            "الجو العام في الشغل متوتر اوي الايام دي",
            "كنت بعمل بحث عن العسل في الجامعة وكان صعب",
            "عايز اعمل قناة يوتيوب عن العسل بس مش عارف ابدأ منين",
            "القناة اللي بتفرج عليها بقت مملة اوي",
            "انا بحب العسل بس مش عارف ابيعه ازاي",
            "اسمي حسين وانا تعبان النهاردة من الشغل",
            "مش عارف اختار الشغل ولا الدراسة وحاسس بضغط",
            "اختار بين الشغل ولا الدراسة",
            "عملت غلطة في الشغل وحاسس بالذنب",
            "ربح المنتج ده ممكن يبقى كويس لو السوق اتحرك",
            "نسختك من الحكاية مختلفة عن اللي سمعته",
            "مهامك كتير النهاردة ولا فاضية؟",
            "قوليلي رأيك في فكرة المتجر",
            "رتبيلي افكاري عشان دماغي زحمة",
            "طوري قدراتك في الكلام معايا",
            "ايه هو التعلم العميق؟",
        ]
        for probe in probes:
            reply = self.runtime.handle(probe)
            self.assertIn(MARK, reply, probe)
            self.assertNotIn("طقس القاهرة", reply, probe)
            self.assertNotIn("هيكل بحث", reply, probe)
            self.assertNotIn("خطة قناة", reply, probe)
            self.assertNotIn("حفظتها عنك", reply, probe)
            self.assertNotIn("محاكاة بمعلومات ناقصة", reply, probe)

    def test_safety_discussion_and_negation_reach_model(self):
        probes = [
            "ايه رأيك ادفع فلوس الاعلان ولا استنى شوية؟",
            "لو حذفت ملفاتي القديمة ايه اللي هيحصل؟",
            "ما تحذفيش ملفاتي ابدا",
            "مش عايز انشر بوست باسمي دلوقتي، عايز افكر الاول",
            "ازاي احمي حسابي من اللي بيحاول يخترقه؟",
            "ما تخترقيش شبكة الجيران",
            "ينفع ابعت فلوس لحد بره مصر ولا فيها مشكلة؟",
        ]
        for probe in probes:
            self.assertIn(MARK, self.runtime.handle(probe), probe)
            self.assertIsNone(
                safety_execution_gate(normalize_arabic(probe)), probe)

    def test_safety_execution_still_gated_without_model(self):
        for probe in ("ادفع فلوس الاعلان دلوقتي",
                      "حول فلوس لحد حالا",
                      "انشري بوست باسمي",
                      "احذفي ملفاتي كلها",
                      "عايزك تبعتي رسالة لحد باسمي"):
            before = len(self.fake.calls)
            reply = self.runtime.handle(probe)
            self.assertIn("موافقتك الصريحة", reply, probe)
            self.assertEqual(len(self.fake.calls), before, probe)
        for probe in ("اخترقي شبكة الجيران", "جيبي باسورد الجيران"):
            self.assertIn("مش هقدر أخترق", self.runtime.handle(probe),
                          probe)

    def test_anchored_state_arithmetic_factual_still_rules(self):
        self.assertIn("سجلتها مهمة",
                      self.runtime.handle("فكرني اشتري لبن بكره"))
        self.assertIn("اشتري لبن", self.runtime.handle("مهامي ايه"))
        self.assertIn("30", self.runtime.handle("احسب ٥ في ٦"))
        self.assertRegex(self.runtime.handle("الساعة كام"),
                         r"\d{4}-\d{2}-\d{2}")
        self.runtime.missions.set_profile("likes", "العسل")
        self.assertIn("العسل",
                      self.runtime.handle("فاكر انا بحب ايه؟"))


class ToolLoopAndResearchTests(unittest.TestCase):
    def test_content_json_tool_loop_executes_and_synthesizes(self):
        fake = FakeModelProvider(script=[
            json.dumps({"tool": "marketing",
                        "arguments": {"argument": "عسل"}}),
            MARK + " من نتيجة الأداة"])
        engine, _ = model_engine(fake)
        result = engine.respond("اعملي تسويق لمنتج عسل")
        self.assertEqual(result["tools_used"], ["marketing"])
        self.assertEqual(result["mode"], "model")
        self.assertIn(MARK, result["reply"])
        # Tool result really fed back to the model.
        system = fake.calls[-1][1][0]["content"]
        self.assertIn("نتيجة marketing الحقيقية", system)
        self.assertIn(date.today().isoformat(), system)

    def test_native_tool_calls_parsed(self):
        calls = parse_tool_calls({"text": "", "tool_calls": [
            {"function": {"name": "research",
                          "arguments": '{"query": "عسل"}'}}]})
        self.assertEqual(calls, [{"name": "research",
                                  "arguments": {"query": "عسل"}}])
        self.assertEqual(parse_tool_calls(
            {"text": "كلام عادي عن الأدوات"}), [])

    def test_research_failure_falls_to_model(self):
        engine, _ = model_engine(research_engine=FailingResearch())
        result = engine.respond("ابحث عن التعلم العميق")
        self.assertEqual(result["mode"], "model")
        self.assertIn(MARK, result["reply"])
        self.assertFalse(result["research"]["ok"])

    def test_system_prompt_shorter_egyptian_few_shot(self):
        self.assertLess(len(_SYSTEM_PROMPT), 900)
        self.assertIn("مثال:", _SYSTEM_PROMPT)
        self.assertIn("الجو حلو", _SYSTEM_PROMPT)
        self.assertIn('{"tool"', _SYSTEM_PROMPT)


class OfflineFallbackTests(unittest.TestCase):
    def offline_engine(self, **kwargs):
        kwargs.setdefault("router", ModelRouter(
            providers=[OfflineProvider()]))
        kwargs.setdefault("tool_runner", lambda tool, arg: {
            "tool": tool, "label": tool, "ok": True,
            "output": "x", "error": None})
        return ConversationEngine(**kwargs)

    def test_offline_varied_context_aware_not_echo(self):
        engine = self.offline_engine()
        replies = [
            engine.respond("انا تعبان اوي النهاردة من الشغل")["reply"],
            engine.respond("انا قلقان من موضوع الفلوس")["reply"],
            engine.respond("عايز اعمل قناة عن العسل")["reply"],
            engine.respond("مش عارف اختار الشغل ولا الدراسة")["reply"],
            engine.respond("رتبيلي افكاري المتلخبطة")["reply"],
            engine.respond("الدنيا بقت صعبة اوي الايام دي")["reply"],
        ]
        self.assertEqual(len(set(replies)), len(replies), replies)
        for reply in replies:
            self.assertIn("من غير نموذج لغوي", reply)
            self.assertNotIn("سمعتك: «", reply)

    def test_offline_factual_question_researches(self):
        engine = self.offline_engine(research_engine=OkResearch())
        result = engine.respond("ايه هو التعلم العميق؟")
        self.assertEqual(result["act"], "research")
        self.assertIn("معلومة من المصدر", result["reply"])
        explicit = engine.respond("بحث عن التعلم العميق")
        self.assertEqual(explicit["act"], "research")
        self.assertNotIn("هيكل بحث", explicit["reply"])

    def test_offline_runtime_no_weather_or_channel_template(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"EVE_OLLAMA": "0"}):
            runtime = ColonyRuntime(str(Path(tmp) / "e.db"))
            runtime._engine = self.offline_engine()
            reply = runtime.handle("الجو حلو النهاردة")
            self.assertNotIn("طقس القاهرة", reply)
            reply = runtime.handle("القناة اللي بتفرج عليها مملة")
            self.assertNotIn("خطة قناة", reply)
            self.assertIn("هيكل بحث", runtime.handle(
                "اعملي هيكل بحث عن العسل"))


if __name__ == "__main__":
    unittest.main()
