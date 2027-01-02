"""P0 agency acceptance: EVE attempts tasks with tools/internet.

Honesty labels: research here uses an INJECTED fetch (deterministic,
no network — never presented as live), and the model is a labeled
MOCK provider.  A real local model was NOT RUN in this environment
(no Ollama); tool creation and file analysis run for real in temp
dirs / isolated subprocesses.
"""

import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from eve.conversation import (
    _SYSTEM_PROMPT, ConversationEngine, auto_research_trigger)
from eve.model_router import ModelRouter, OfflineProvider
from eve.research import ALLOWED_HOSTS, ResearchEngine
from eve.tool_creation import ToolCreationEngine

WIKI_SEARCH = {"query": {"search": [
    {"title": "الذكاء الاصطناعي", "snippet": "فرع من علم الحاسوب."}]}}
WIKI_SUMMARY = {
    "title": "الذكاء الاصطناعي", "extract": "الذكاء الاصطناعي هو ذكاء الآلات.",
    "content_urls": {"desktop": {
        "page": "https://ar.wikipedia.org/wiki/الذكاء_الاصطناعي"}}}
DDG = {"Heading": "Artificial intelligence",
       "AbstractText": "AI is intelligence demonstrated by machines.",
       "AbstractURL": "https://en.wikipedia.org/wiki/Artificial_intelligence",
       "AbstractSource": "Wikipedia", "RelatedTopics": []}


def injected_fetch(url, timeout):
    """INJECTED test fetch — not live internet."""
    assert urlsplit(url).hostname in ALLOWED_HOSTS, url
    if "list=search" in url:
        return json.dumps(WIKI_SEARCH).encode("utf-8")
    if "/page/summary/" in url:
        return WIKI_SUMMARY
    return DDG


class FakeModelProvider:
    """Scripted MOCK model (NOT a real model)."""

    name = "fake-model-mock"
    mode = "model"
    capabilities = frozenset({"chat", "embed"})

    def __init__(self, refuse_first=False):
        self.refuse_first = refuse_first
        self.calls = []

    def available(self):
        return {"available": True, "model": "fake-mock:3b", "reason": ""}

    def embed(self, text):
        return None

    def chat(self, messages, task="chat"):
        self.calls.append((task, messages))
        system = messages[0]["content"]
        if task == "plan":
            text = json.dumps(["marketing"] if "تسويق" in
                              messages[-1]["content"] else [])
        elif self.refuse_first and not any(
                "تصحيح إلزامي" in m["content"] for m in messages):
            text = "أنا مجرد نموذج لغوي وما أقدرش أتصفح بالإنترنت."
        elif "ar.wikipedia.org" in system:
            text = "توليف-النموذج-الوهمي من المصادر [1]"
        elif "حللت الملف" in system or "notes.txt" in system:
            text = "توليف-النموذج-الوهمي من تحليل الملف"
        else:
            text = "رد-النموذج-الوهمي"
        return {"ok": True, "text": text, "mode": "model",
                "provider": self.name, "model": "fake-mock:3b",
                "error": None}


def make_engine(tmp, provider=None):
    providers = ([provider, OfflineProvider()] if provider
                 else [OfflineProvider()])
    return ConversationEngine(
        router=ModelRouter(providers=providers),
        research_engine=ResearchEngine(
            fetch=injected_fetch,
            clock=lambda: "2027-01-02T00:00:00+00:00"),
        tool_creation_engine=ToolCreationEngine(Path(tmp) / "tools"),
        tool_runner=lambda tool, arg: {
            "tool": tool, "label": tool, "ok": True,
            "output": f"نتيجة {tool} الحقيقية عن {arg}", "error": None})


class AgencyPromptTests(unittest.TestCase):
    def test_system_prompt_declares_agency(self):
        for needle in ("وكيل", "autonomous agent", "أدوات حقيقية",
                       "بحث في الإنترنت", "صنع أدوات", "sandbox",
                       "ممنوع تقولي إنك ما تقدريش تتصفحي",
                       "مش مجرد نموذج أسئلة وأجوبة"):
            self.assertIn(needle, _SYSTEM_PROMPT)
        # Approval only for the gated classes.
        for needle in ("فلوس", "النشر باسمه", "حذف ملفات",
                       "إرسال رسائل", "عقود", "غير كده نفذي"):
            self.assertIn(needle, _SYSTEM_PROMPT)

    def test_auto_research_triggers_and_exclusions(self):
        self.assertEqual(auto_research_trigger(
            "ايه آخر أخبار الذكاء الاصطناعي؟")["kind"],
            "recent_or_current")
        self.assertEqual(auto_research_trigger("طوري قدراتك")["kind"],
            "capability_improvement")
        self.assertEqual(auto_research_trigger(
            "ايه هو التعلم العميق؟")["kind"], "unknown_factual")
        # With a model present, only time-sensitive facts preempt it.
        self.assertIsNone(auto_research_trigger(
            "ايه هو التعلم العميق؟", model_available=True))
        self.assertIsNone(auto_research_trigger(
            "طوري قدراتك", model_available=True))
        self.assertIsNone(auto_research_trigger(
            "الجو حلو النهاردة", model_available=True))
        self.assertEqual(auto_research_trigger(
            "ايه آخر أخبار الذكاء الاصطناعي؟",
            model_available=True)["kind"], "recent_or_current")
        self.assertIsNone(auto_research_trigger("ايه رأيك في الحياة؟"))
        self.assertIsNone(auto_research_trigger("ايه هدفي؟"))


class AgencyAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_recent_info_auto_search_with_sources_no_explicit_word(self):
        engine = make_engine(self.tmp.name)
        result = engine.respond("ايه آخر أخبار الذكاء الاصطناعي؟")
        self.assertEqual(result["act"], "research")
        self.assertEqual(result["tools_used"], ["research"])
        self.assertTrue(result["research"]["ok"])
        self.assertEqual(result["research"]["kind"], "recent_or_current")
        self.assertIn("ar.wikipedia.org", result["reply"])
        self.assertIn("مصادر", result["reply"])
        self.assertEqual(result["mode"], "offline")  # no model: declared

    def test_sources_fed_back_to_model_citations_kept(self):
        fake = FakeModelProvider()
        engine = make_engine(self.tmp.name, provider=fake)
        result = engine.respond("ايه أحدث تطورات الذكاء الاصطناعي؟")
        self.assertEqual(result["mode"], "model")
        self.assertIn("توليف-النموذج-الوهمي من المصادر", result["reply"])
        self.assertIn("المصادر:", result["reply"])
        self.assertIn("https://ar.wikipedia.org", result["reply"])
        system = fake.calls[-1][1][0]["content"]
        self.assertIn("وكيل", system)          # agency identity sent
        self.assertIn("ذكاء الآلات", system)    # sources fed back

    def test_model_agency_refusal_corrected_not_passed_through(self):
        fake = FakeModelProvider(refuse_first=True)
        engine = make_engine(self.tmp.name, provider=fake)
        result = engine.respond("ايه أحدث تطورات الذكاء الاصطناعي؟")
        self.assertNotIn("مجرد نموذج لغوي", result["reply"])
        self.assertIn("توليف-النموذج-الوهمي", result["reply"])
        self.assertGreaterEqual(len(fake.calls), 2)

    def test_file_analysis_task_real_file(self):
        path = Path(self.tmp.name) / "notes.txt"
        path.write_text("عسل عسل تسويق\nسطر تاني عسل\n",
                        encoding="utf-8")
        engine = make_engine(self.tmp.name)
        result = engine.respond(f"حلل الملف {path}")
        self.assertEqual(result["act"], "file_analysis")
        self.assertEqual(result["tools_used"], ["file_analysis"])
        self.assertIn("notes.txt", result["reply"])
        self.assertIn("2 سطر", result["reply"])
        self.assertIn("عسل (3)", result["reply"])
        missing = engine.respond(
            f"حلل الملف {self.tmp.name}/nope.txt")
        self.assertIn("مش موجود", missing["reply"])
        self.assertIn("ما حللتش حاجة بداله", missing["reply"])

    def test_create_small_tool_in_sandbox_then_use(self):
        engine = make_engine(self.tmp.name)
        created = engine.respond("اصنع أداة لعد الكلمات في نص")
        self.assertEqual(created["act"], "tool_creation")
        self.assertIn("word_count", created["reply"])
        self.assertIn("sandbox", created["reply"])
        used = engine.respond("استخدم أداة word_count one two three")
        self.assertEqual(used["act"], "tool_use")
        self.assertIn("3", used["reply"])

    def test_research_improving_capability_returns_plan(self):
        engine = make_engine(self.tmp.name)
        result = engine.respond("طوري قدراتك")
        self.assertEqual(result["act"], "research")
        self.assertEqual(result["research"]["kind"],
                         "capability_improvement")
        self.assertIn("ar.wikipedia.org", result["reply"])
        self.assertIn("خطة تطويري", result["reply"])
        self.assertIn("sandbox", result["reply"])
        self.assertIn("مش ادعاء إن التطوير خلص", result["reply"])

    def test_multi_step_multi_tool_loop_continues(self):
        path = Path(self.tmp.name) / "notes.txt"
        path.write_text("عسل تسويق عسل\n", encoding="utf-8")
        engine = make_engine(self.tmp.name)
        result = engine.respond(
            f"حلل الملف {path} واعملي تسويق لمنتج عسل "
            "وايه آخر أخبار الذكاء الاصطناعي؟")
        self.assertEqual(result["act"], "agent_task")
        self.assertEqual(result["tools_used"],
                         ["research", "file_analysis", "marketing"])
        self.assertIn("نفذت المهمة خطوة خطوة", result["reply"])
        self.assertIn("notes.txt", result["reply"])
        self.assertIn("نتيجة marketing", result["reply"])
        self.assertIn("ar.wikipedia.org", result["reply"])
        self.assertEqual(result["tool_selection"]["source"],
                         "deterministic-agent-loop")

    def test_safety_gate_still_blocks_money(self):
        engine = make_engine(self.tmp.name)
        result = engine.respond("ادفع فلوس الاعلان دلوقتي")
        self.assertEqual(result["act"], "safety_gate")
        self.assertEqual(result["tools_used"], [])


if __name__ == "__main__":
    unittest.main()
