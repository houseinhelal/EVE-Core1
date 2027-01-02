"""Regression: La Liga standings refusal + leaked tool JSON.

Photo sequence being reproduced (fake model, labeled mock — no real
model, no network): owner asks «جدول ترتيب الدوري الاسباني», the
small model refused («للأسف كوني وكيل مستقل ليست لدي القدرة على
إنشاء أو عرض جداول…»), then on «السنة دي» it emitted raw
``JSON: {"tool":"research",...}`` which leaked to the owner.

Fixes covered: standings are time-sensitive auto-research with a
current-season query; ``parse_tool_calls`` accepts the ``JSON:``
prefix / embedded / prose+JSON forms; raw tool JSON never leaks
(retry, then strip or deterministic fallback); capability refusals
(ليست لدي القدرة / مش قادر / لا أستطيع) are retried once, then fall
back to auto-research instead of being shown.
"""

import unittest

from eve.conversation import (ConversationEngine, auto_research_trigger,
                              parse_tool_calls)
from eve.model_router import ModelRouter, OfflineProvider

MARK = "رد-النموذج-الوهمي"
REFUSAL = ("للأسف كوني وكيل مستقل ليست لدي القدرة على إنشاء أو "
           "عرض جداول ترتيب الدوري.")
LEAKED = ('JSON: {"tool":"research","arguments":'
          '{"query":"جدول ترتيب الدوري الإسباني 2027"}}')
LA_LIGA_QUERY = "La Liga standings current season"


class FakeModelProvider:
    """Scripted MOCK model (NOT a real model)."""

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
        text = self.script.pop(0) if self.script else MARK
        return {"ok": True, "text": text, "mode": "model",
                "provider": self.name, "model": "fake-mock:3b",
                "error": None}


class StubResearch:
    """Deterministic research double; records every query."""

    def __init__(self):
        self.queries = []

    def research(self, query):
        self.queries.append(query)
        return {"ok": True, "mode": "web", "errors": [],
                "sources": [{"title": "مصدر الترتيب",
                             "url": "https://x.test/standings"}],
                "summary": "جدول الترتيب من المصدر [1]: فريق أ أولًا."}


def make_engine(script):
    fake = FakeModelProvider(script)
    research = StubResearch()
    tools_run = []

    def tool_runner(tool, arg):
        tools_run.append((tool, arg))
        return {"tool": tool, "label": tool, "ok": True,
                "output": f"نتيجة {tool} عن {arg}", "error": None}

    engine = ConversationEngine(
        router=ModelRouter(providers=[fake, OfflineProvider()]),
        research_engine=research, tool_runner=tool_runner)
    return engine, fake, research, tools_run


class ParseToolCallsFormsTests(unittest.TestCase):
    def test_json_prefix_embedded_and_prose_forms(self):
        self.assertEqual(parse_tool_calls({"text": LEAKED}), [{
            "name": "research",
            "arguments": {"query": "جدول ترتيب الدوري الإسباني 2027"}}])
        prose = ('تمام، هدوّر دلوقتي {"tool":"research",'
                 '"arguments":{"query":"عسل"}} واستنى')
        self.assertEqual(parse_tool_calls({"text": prose}), [{
            "name": "research", "arguments": {"query": "عسل"}}])
        fenced = '```json\n{"tool":"marketing","arguments":{}}\n```'
        self.assertEqual(parse_tool_calls({"text": fenced})[0]["name"],
                         "marketing")
        labelled = 'TOOL_CALL: {"tool":"finance","arguments":{}}'
        self.assertEqual(
            parse_tool_calls({"text": labelled})[0]["name"], "finance")
        batch = ('كلام JSON: {"tool_calls":['
                 '{"tool":"research","arguments":{"query":"a"}},'
                 '{"name":"finance","arguments":{}}]}')
        self.assertEqual(
            [c["name"] for c in parse_tool_calls({"text": batch})],
            ["research", "finance"])

    def test_ordinary_or_unknown_json_is_not_a_call(self):
        self.assertEqual(parse_tool_calls(
            {"text": 'كلام عادي {"name":"حسين"} عن JSON'}), [])
        self.assertEqual(parse_tool_calls(
            {"text": 'JSON: {"tool":"not_a_tool","arguments":{}}'}), [])


class StandingsTriggerTests(unittest.TestCase):
    def test_standings_time_sensitive_even_with_model(self):
        for text in ("جدول ترتيب الدوري الاسباني",
                     "ترتيب الدوري الإسباني السنة دي",
                     "جدول الدوري الاسباني"):
            trigger = auto_research_trigger(text, model_available=True)
            self.assertEqual(trigger, {"kind": "recent_or_current",
                                       "query": LA_LIGA_QUERY}, text)
        self.assertEqual(
            auto_research_trigger("جدول الدوري الانجليزي",
                                  model_available=True)["query"],
            "Premier League standings current season")
        # Opinion about the table is conversation, not research.
        self.assertIsNone(auto_research_trigger(
            "ايه رأيك في جدول ترتيب الدوري الاسباني؟",
            model_available=True))


class PhotoSequenceTests(unittest.TestCase):
    def test_standings_then_current_year_no_refusal_no_leak(self):
        engine, fake, research, _tools = make_engine([
            "توليف الجدول من المصدر [1]",   # standings synthesis
            LEAKED,                          # «السنة دي»: raw JSON call
            "جدول السنة دي من المصدر [1]",   # synthesis after tool
        ])
        first = engine.respond("جدول ترتيب الدوري الاسباني")
        self.assertEqual(first["act"], "research")
        self.assertEqual(first["tools_used"], ["research"])
        self.assertIn("توليف الجدول من المصدر", first["reply"])
        self.assertIn("https://x.test/standings", first["reply"])
        self.assertNotIn("ليست لدي القدرة", first["reply"])

        second = engine.respond("السنة دي")
        self.assertEqual(second["tools_used"], ["research"])
        self.assertIn("جدول السنة دي من المصدر", second["reply"])
        for reply in (first["reply"], second["reply"]):
            self.assertNotIn("JSON:", reply)
            self.assertNotIn('{"tool"', reply)
        # Both searches pinned to the current season, never «2027».
        self.assertEqual(research.queries,
                         [LA_LIGA_QUERY, LA_LIGA_QUERY])

    def test_refusal_in_standings_synthesis_is_deterministic(self):
        engine, _fake, research, _tools = make_engine(
            [REFUSAL, REFUSAL])
        result = engine.respond("جدول ترتيب الدوري الاسباني")
        self.assertEqual(research.queries, [LA_LIGA_QUERY])
        self.assertIn("جدول الترتيب من المصدر", result["reply"])
        self.assertNotIn("ليست لدي القدرة", result["reply"])
        self.assertEqual(result["mode"], "offline")  # declared


class RefusalGuardTests(unittest.TestCase):
    def test_refusal_retried_once_then_model_answers(self):
        engine, fake, research, _tools = make_engine([REFUSAL, MARK])
        result = engine.respond("اعرض لي معلومات عن كوكب المريخ")
        self.assertEqual(result["reply"], MARK)
        self.assertEqual(len(fake.calls), 2)
        self.assertIn("تصحيح إلزامي", fake.calls[1][1][0]["content"])
        self.assertEqual(research.queries, [])

    def test_persistent_refusal_falls_back_to_auto_research(self):
        for refusal in (REFUSAL,
                        "مش قادر أعرض لك المعلومات دي.",
                        "لا أستطيع إنشاء أو عرض ده."):
            with self.subTest(refusal=refusal):
                engine, fake, research, _tools = make_engine(
                    [refusal, refusal, MARK + " من المصادر [1]"])
                result = engine.respond(
                    "اعرض لي معلومات عن كوكب المريخ")
                self.assertEqual(result["tools_used"], ["research"])
                self.assertEqual(
                    research.queries,
                    ["اعرض لي معلومات عن كوكب المريخ"])
                self.assertIn(MARK, result["reply"])
                self.assertNotIn(refusal, result["reply"])
                self.assertNotIn("ليست لدي القدرة", result["reply"])
                self.assertNotIn("مش قادر", result["reply"])
                self.assertNotIn("لا أستطيع", result["reply"])
                self.assertEqual(len(fake.calls), 3)  # retry+synthesis

    def test_self_described_inability_is_not_researched(self):
        # «مش قادر أركز» is the owner describing himself; a model
        # echoing it is retried/dropped, never turned into research.
        echo = "لو مش قادر تركز خد بريك صغير."
        engine, _fake, research, _tools = make_engine([echo, echo])
        result = engine.respond("مش قادر اركز النهاردة، اعمل ايه؟")
        self.assertEqual(research.queries, [])
        self.assertNotIn(echo, result["reply"])


class RawToolJsonNeverLeaksTests(unittest.TestCase):
    def test_prose_plus_valid_json_executes_tool(self):
        engine, _fake, _research, tools_run = make_engine([
            'تمام هدوّر: {"tool":"marketing",'
            '"arguments":{"argument":"عسل"}}', MARK])
        result = engine.respond("اعملي تسويق لمنتج عسل")
        self.assertEqual(result["tools_used"], ["marketing"])
        self.assertEqual(tools_run, [("marketing", "عسل")])
        self.assertEqual(result["reply"], MARK)
        self.assertNotIn('{"tool"', result["reply"])

    def test_unknown_tool_json_retried_then_deterministic(self):
        bad = 'JSON: {"tool":"not_a_tool","arguments":{}}'
        engine, fake, _research, tools_run = make_engine([bad, bad])
        result = engine.respond("اعملي تسويق لمنتج عسل")
        self.assertEqual(len(fake.calls), 2)
        self.assertIn("تصحيح أداة", fake.calls[1][1][0]["content"])
        self.assertEqual(result["tools_used"], [])
        self.assertEqual(tools_run, [])
        self.assertNotIn("JSON:", result["reply"])
        self.assertNotIn("not_a_tool", result["reply"])
        self.assertNotIn('{"tool"', result["reply"])

    def test_prose_salvaged_json_stripped_after_retry(self):
        engine, _fake, _research, _tools = make_engine([
            '{"tool":"not_a_tool","arguments":{}}',
            'دي إجابة عادية من غير أداة JSON: {"tool":"nope"}'])
        result = engine.respond("اعملي تسويق لمنتج عسل")
        self.assertIn("دي إجابة عادية من غير أداة", result["reply"])
        self.assertNotIn("JSON:", result["reply"])
        self.assertNotIn('{"tool"', result["reply"])


if __name__ == "__main__":
    unittest.main()
