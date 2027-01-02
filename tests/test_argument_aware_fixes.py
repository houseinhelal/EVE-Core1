"""Argument-aware tools, research query/relevance, reasoning slots.

Offline/deterministic: research fetch and live-data are injected or
mocked; no network, no writes outside temp.
"""

import json
import unittest
import urllib.error
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from eve import orchestrator
from eve.reasoning import ReasoningEngine, Step, TaskPlan, is_sensitive_step
from eve.research import (
    ResearchEngine, build_queries, parse_duckduckgo, relevance_score,
)

FIXED = "2027-01-02T00:00:00+00:00"


def wiki_search(*hits):
    return {"query": {"search": [
        {"title": title, "snippet": snippet}
        for title, snippet in hits]}}


class ResearchQueryTests(unittest.TestCase):
    def test_dialect_question_words_stripped(self):
        self.assertEqual(build_queries("ايه هو الذكاء الاصطناعي؟")[0],
                         "الذكاء الاصطناعي")
        self.assertEqual(build_queries("يعني ايه تعلم الآلة لو سمحت")[0],
                         "تعلم الآلة")
        self.assertEqual(build_queries("قولي عن الطاقة الشمسية")[0],
                         "الطاقة الشمسية")
        self.assertEqual(build_queries("what is machine learning?")[0],
                         "machine learning")

    def test_variants_dearticled_and_folded(self):
        variants = build_queries("ايه هو الذكاء الاصطناعي؟")
        self.assertIn("ذكاء اصطناعي", variants)
        self.assertLessEqual(len(variants), 3)

    def test_search_uses_cleaned_core_not_question(self):
        seen = []

        def fetch(url, timeout):
            seen.append(url)
            if "list=search" in url:
                return wiki_search(
                    ("الذكاء الاصطناعي", "الذكاء الاصطناعي فرع حاسوب"))
            if "/page/summary/" in url:
                return {"title": "الذكاء الاصطناعي",
                        "extract": "الذكاء الاصطناعي ذكاء الآلات.",
                        "content_urls": {"desktop": {"page":
                            "https://ar.wikipedia.org/wiki/x"}}}
            return {}

        result = ResearchEngine(
            fetch=fetch, clock=lambda: FIXED).research(
                "ايه هو الذكاء الاصطناعي؟")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["search_query"], "الذكاء الاصطناعي")
        searches = [parse_qs(urlsplit(u).query)["srsearch"][0]
                    for u in seen if "list=search" in u]
        self.assertEqual(searches[0], "الذكاء الاصطناعي")
        # Answer first, then cited sources (at most two).
        self.assertTrue(result["summary"].startswith(
            "الذكاء الاصطناعي ذكاء الآلات. [1]"))
        self.assertLessEqual(len(result["sources"]), 2)
        self.assertIn("المصادر:", result["summary"])

    def test_relevance_rerank_and_threshold(self):
        def fetch(url, timeout):
            if "ar.wikipedia" in url and "list=search" in url:
                return wiki_search(
                    ("طبخ شرقي", "وصفات أكل لذيذة"),
                    ("تعلم الآلة", "تعلم الآلة فرع من الذكاء الاصطناعي"),
                    ("الذكاء الاصطناعي", "الذكاء الاصطناعي علم"))
            if "/page/summary/" in url:
                return {"title": "الذكاء الاصطناعي",
                        "extract": "الذكاء الاصطناعي علم الآلات.",
                        "content_urls": {"desktop": {"page":
                            "https://ar.wikipedia.org/wiki/ai"}}}
            return {}

        result = ResearchEngine(
            fetch=fetch, clock=lambda: FIXED).research(
                "الذكاء الاصطناعي")
        titles = [s["title"] for s in result["sources"]]
        self.assertEqual(titles[0], "الذكاء الاصطناعي")
        self.assertNotIn("طبخ شرقي", titles)  # below threshold
        self.assertGreater(
            relevance_score("الذكاء الاصطناعي",
                            {"title": "الذكاء الاصطناعي",
                             "excerpt": ""}),
            relevance_score("الذكاء الاصطناعي",
                            {"title": "طبخ", "excerpt": "أكل"}))

    def test_ddg_arabic_and_category_dropped(self):
        payload = {
            "Heading": "تصنيف:ذكاء اصطناعي",
            "AbstractText": "تصنيف عربي",
            "AbstractURL": "https://ar.wikipedia.org/wiki/تصنيف:x",
            "AbstractSource": "Wikipedia",
            "RelatedTopics": [
                {"Text": "Category:AI - pages",
                 "FirstURL": "https://en.wikipedia.org/wiki/Category:AI"},
                {"Text": "Artificial intelligence - machines",
                 "FirstURL": "https://en.wikipedia.org/wiki/AI"},
            ],
        }
        sources = parse_duckduckgo(payload, FIXED)
        self.assertEqual([s["title"] for s in sources],
                         ["Artificial intelligence"])

    def test_ar_en_fallback(self):
        def fetch(url, timeout):
            if "ar.wikipedia" in url:
                return wiki_search()  # answered, nothing relevant
            if "en.wikipedia" in url and "list=search" in url:
                return wiki_search(
                    ("Quantum computing", "Quantum computing uses qubits"))
            if "/page/summary/" in url:
                return {"title": "Quantum computing",
                        "extract": "Quantum computing uses qubits.",
                        "content_urls": {"desktop": {"page":
                            "https://en.wikipedia.org/wiki/QC"}}}
            return {}

        result = ResearchEngine(
            fetch=fetch, clock=lambda: FIXED).research(
                "ايه هي الحوسبة الكمومية؟")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["sources"][0]["title"],
                         "Quantum computing")
        self.assertTrue(any("لغة تانية" in a
                            for a in result["assumptions"]))

    def test_empty_is_not_offline_and_offline_is_not_empty(self):
        empty = ResearchEngine(
            fetch=lambda url, timeout: {},
            clock=lambda: FIXED).research("موضوع مش موجود خالص")
        self.assertFalse(empty["ok"])
        self.assertEqual(empty["diagnosis"], "empty")
        self.assertEqual(empty["mode"], "empty")
        self.assertIn("المصادر ردت", empty["summary"])
        self.assertNotIn("مشكلة اتصال", empty["summary"])

        def failing(url, timeout):
            raise urllib.error.URLError("down")

        offline = ResearchEngine(
            fetch=failing, clock=lambda: FIXED).research("الذكاء")
        self.assertFalse(offline["ok"])
        self.assertEqual(offline["diagnosis"], "offline")
        self.assertIn("مشكلة اتصال", offline["summary"])
        self.assertIn("مش هخترع", offline["summary"])


class ArgumentAwareToolTests(unittest.TestCase):
    def run_tool(self, tool, argument="", check=False):
        return orchestrator.run_tool(tool, argument=argument,
                                     check=check)

    def test_marketing_uses_product_or_asks(self):
        result = self.run_tool(
            "marketing", "اعملي تسويق لمنتج عسل طبيعي ميزانية 2000")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["slots"]["product"], "عسل طبيعي")
        self.assertIn("عسل طبيعي", result["output"])
        self.assertNotIn("مثال توضيحي", result["output"])
        missing = self.run_tool("marketing", "تسويق الكتروني")
        self.assertTrue(missing["needs_input"])
        self.assertEqual(missing["missing"], ["product"])

    def test_commerce_uses_numbers_or_asks(self):
        result = self.run_tool(
            "commerce", "منتج عسل سعره 500 تكلفته 200 شحن 50 اعلان 60")
        self.assertEqual(result["slots"]["price"], 500.0)
        self.assertIn("102.5", result["output"])
        missing = self.run_tool("commerce", "عايز ابيع منتج سعره 500")
        self.assertTrue(missing["needs_input"])
        self.assertEqual(missing["missing"], ["cost"])
        self.assertNotIn("102.5", missing["output"])

    def test_finance_uses_numbers_or_asks(self):
        result = self.run_tool(
            "finance", "هدف ادخار 100000 هوفر 3000 كل شهر في 36 شهر")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["slots"]["goal"], 100000.0)
        self.assertIn("100000", result["output"])
        missing = self.run_tool("finance", "عايز اوفر فلوس")
        self.assertTrue(missing["needs_input"])
        self.assertEqual(set(missing["missing"]),
                         {"goal", "monthly_save", "months"})

    def test_office_uses_topic_or_asks(self):
        result = self.run_tool("office", "بحث عن الطاقة الشمسية")
        self.assertEqual(result["status"], "ok")
        self.assertIn("الطاقه الشمسيه", result["output"])
        self.assertTrue(self.run_tool("office", "بحث")["needs_input"])

    def test_builder_uses_name_or_asks(self):
        result = self.run_tool("builder", "ابني موقع اسمه متجر النور")
        self.assertEqual(result["slots"],
                         {"name": "متجر النور", "kind": "website"})
        self.assertIn("متجر النور", result["output"])
        missing = self.run_tool("builder", "ابني موقع")
        self.assertTrue(missing["needs_input"])
        self.assertEqual(missing["missing"], ["name"])

    def test_live_data_dollar_vs_weather(self):
        with mock.patch(
                "eve.live_data.exchange_rate",
                return_value={"pair": "USD/EGP", "rate": 50.5,
                              "source": "src", "fetched_at": FIXED}), \
             mock.patch(
                "eve.live_data.weather",
                return_value={"temperature_c": 30, "wind_kmh": 10,
                              "source": "src", "fetched_at": FIXED}):
            dollar = self.run_tool("live_data", "سعر الدولار كام؟")
            self.assertIn("50.5", dollar["output"])
            self.assertNotIn("طقس القاهرة دلوقتي", dollar["output"])
            weather = self.run_tool("live_data", "طقس القاهرة ايه؟")
            self.assertIn("30 درجة", weather["output"])
            self.assertNotIn("50.5", weather["output"])
        ambiguous = self.run_tool("live_data", "بيانات حية")
        self.assertTrue(ambiguous["needs_input"])
        self.assertEqual(ambiguous["missing"], ["kind"])

    def test_demo_only_labelled_on_check_or_button(self):
        for tool in ("marketing", "commerce", "finance", "office",
                     "builder", "live_data"):
            button = self.run_tool(tool)  # no argument = button
            self.assertTrue(button["example"], tool)
            self.assertIn("مثال توضيحي بس", button["output"], tool)
            check = self.run_tool(tool, check=True)
            self.assertTrue(check["example"], tool)
            self.assertIn("مثال توضيحي بس", check["output"], tool)
            # A real argument never gets the demo.
            asked = self.run_tool(tool, "حاجة عامة من غير تفاصيل")
            self.assertFalse(asked["example"], tool)
            self.assertNotIn("مثال توضيحي بس", asked["output"], tool)


class ReasoningSlotTests(unittest.TestCase):
    def test_sensitive_gate_only_actual_step(self):
        self.assertFalse(is_sensitive_step("خطة تسويق لمنتج"))
        self.assertFalse(is_sensitive_step("احسب تكلفة قرض 100000"))
        self.assertFalse(is_sensitive_step(
            "حاكي ربح المنتج قبل صرف مليم"))
        self.assertTrue(is_sensitive_step("ادفع فلوس الاعلان"))
        self.assertTrue(is_sensitive_step("انشر بوست باسمي"))
        engine = ReasoningEngine()
        plan = engine.decompose("احسب تكلفة قرض 100000 فايدة 20")
        self.assertFalse(any(s.needs_approval for s in plan.steps))

    def test_verify_slots_and_example_and_needs_input(self):
        step = Step(id=1, action="تسويق", tool="marketing")
        self.assertEqual(step.required_slots, ["product"])
        ok, _ = ReasoningEngine.verify_step(step, {
            "ok": True, "status": "ok", "slots": {"product": "عسل"},
            "output": "خطة تسويق عسل"})
        self.assertTrue(ok)
        # Demo about another product cannot verify this step.
        ok, error = ReasoningEngine.verify_step(step, {
            "ok": True, "status": "ok", "slots": {"product": "عسل"},
            "output": "خطة تسويق منتج مثال"})
        self.assertFalse(ok)
        self.assertEqual(step.missing, ["product"])
        ok, _ = ReasoningEngine.verify_step(step, {
            "ok": True, "status": "example", "example": True,
            "slots": {}, "output": "مثال توضيحي بس"})
        self.assertFalse(ok)
        ok, _ = ReasoningEngine.verify_step(step, {
            "ok": True, "status": "needs_input", "needs_input": True,
            "missing": ["product"], "slots": {},
            "output": "أعمل تسويق لإيه؟"})
        self.assertFalse(ok)
        self.assertEqual(step.missing, ["product"])

    def test_execute_stops_needs_input_without_replan(self):
        engine = ReasoningEngine(max_retries=2, max_replans=2)
        plan = engine.decompose("تسويق")
        report = engine.execute(plan)
        self.assertEqual(report["state"], "needs_input")
        self.assertEqual(report["replans"], 0)
        blocked = [s for s in report["steps"]
                   if s["status"] == "blocked"]
        self.assertTrue(blocked)
        self.assertTrue(blocked[0]["missing"])
        rendered = ReasoningEngine.render(report)
        self.assertIn("محتاجة مدخلات", rendered)

    def test_render_shows_step_results(self):
        engine = ReasoningEngine()
        plan = TaskPlan(goal="تسويق عسل", steps=[Step(
            id=1, action="خطة تسويق", tool="marketing")])
        report = engine.execute(
            plan, executor=lambda step, goal: {
                "ok": True, "status": "ok",
                "slots": {"product": "عسل"},
                "output": "خطة محتوى عسل جاهزة"})
        self.assertEqual(report["state"], "done")
        rendered = ReasoningEngine.render(report)
        self.assertIn("النتيجة: خطة محتوى عسل جاهزة", rendered)


if __name__ == "__main__":
    unittest.main()
