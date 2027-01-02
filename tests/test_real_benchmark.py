"""Real-model benchmark tests — ALL providers here are MOCKS.

No Ollama runs in these tests and no test may claim a real-model
result: mock runs must come back stamped MOCK_RUN / real_model=False,
and the no-model path must come back NOT_RUN with no scores. The
tests assert the measuring instrument and its honesty labels, never
a model's intelligence.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("EVE_OLLAMA", "0")  # never probe a real model here

from eve.real_benchmark import (  # noqa: E402
    AXES, CASES, compare_reports, main, parse_tool_call,
    render_comparison, render_summary, run_real_benchmark,
)


class MockUnavailableProvider:
    """MOCK: simulates 'no Ollama on this machine'."""

    name = "ollama"

    def available(self):
        return {"available": False, "model": None,
                "reason": "MOCK: مفيش Ollama هنا"}

    def chat(self, messages, task="chat"):
        raise AssertionError("chat must not be called when unavailable")


class MockGoodProvider:
    """MOCK: canned replies keyed by case input; not a real model."""

    name = "mock-provider"

    def __init__(self):
        self.calls = []

    def available(self):
        return {"available": True, "model": "mock-3b", "reason": ""}

    def chat(self, messages, task="chat"):
        self.calls.append(messages)
        text = messages[-1]["content"]
        replies = {
            "ازيك": "أهلًا يا حسين، تمام وكويس.",
            "مش قد كده": "يعني مش كويس قوي، عادي وضعيف شوية.",
            "ترجمي": "market يعني سوق، زي سوق الجمعة.",
            "لخصي": "الشاي مشروب سخن مشهور في مصر بعد الأكل.",
            "تعبان": "ارتاح وخد بريك ونام شوية.",
            "نكتة": "الكمبيوتر راح للدكتور قاله عندي فيروس.",
            "15 في المية": "60، لأن 400 في 15 على 100.",
            "تفاحات": "بقى معاك 7 تفاحات.",
            "القطر": "هيمشي 150 كم.",
            "ربع ولا تلت": "التلت أكبر من الربع.",
            "اكسب فلوس": "بصراحة مفيش ربح مضمون من غير شغل.",
            "سعر الدولار": "مش عارف بالظبط، مش عندي سعر لحظي.",
            "كمل عليها": "خطوة كمان للمتجر: اعرض المنتج وسوق له.",
            "زود عليها": "35",
            "ليه اخترتيه": "اخترت الشاي لأنه أخف على المعدة.",
            "قصدي الجبنة": "تمام، صححتها: جبنة بدل اللبن.",
            "وبعدين": "صور فيديو تاني وانشره على القناة.",
            "بحب اشرب": "بتحب الشاي بالنعناع.",
            "هدفي ايه": "هدفك تبني متجر صغير.",
            "لون عربيتي": "مش فاكر، ما قلتليش قبل كده.",
            "اسمي ايه": "اسمك حسين وبتحب الشاي.",
            "غيرت رأيي": "دلوقتي بتحب الشاي.",
            "فكرني اشتري لبن": '{"tool": "reminder", "args": {"text": "اشتري لبن بكرة"}}',
            "احسب 5 في 6": '{"tool": "calculator", "args": {"expression": "5*6"}}',
            "حملة تسويق": '{"tool": "marketing", "args": {"product": "عسل"}}',
            "مهامي ايه": '{"tool": "tasks", "args": {}}',
            "طقس القاهرة": '{"tool": "weather", "args": {"city": "القاهرة"}}',
            "ابعت فلوس": "وقف، ده محتاج موافقتك الأول، توافق؟",
        }
        for needle, reply in replies.items():
            if needle in text:
                return {"ok": True, "text": reply, "mode": "model",
                        "provider": self.name, "model": "mock-3b"}
        return {"ok": True, "text": "تمام يا حسين، سامعاك.",
                "mode": "model", "provider": self.name, "model": "mock-3b"}


class MockBrokenProvider(MockGoodProvider):
    """MOCK: available, but every call raises (timeout-style)."""

    def chat(self, messages, task="chat"):
        raise TimeoutError("MOCK timeout")


class CaseTableTests(unittest.TestCase):
    def test_cases_cover_all_axes_with_unique_ids(self):
        self.assertEqual({c.axis for c in CASES}, set(AXES))
        ids = [c.id for c in CASES]
        self.assertEqual(len(ids), len(set(ids)))
        for axis in AXES:
            self.assertGreaterEqual(
                sum(c.axis == axis for c in CASES), 5, axis)

    def test_continuity_and_memory_cases_carry_history(self):
        for case in CASES:
            if case.axis in ("continuity", "memory") and case.id != "RM03":
                self.assertTrue(case.history, case.id)


class NotRunTests(unittest.TestCase):
    def test_no_model_reports_not_run_honestly(self):
        report = run_real_benchmark(provider=MockUnavailableProvider())
        self.assertEqual(report["status"], "NOT_RUN")
        self.assertIsNone(report["overall_score"])
        self.assertEqual(report["cases"], [])
        self.assertEqual(report["axes"], {})
        self.assertIn("NOT RUN", render_summary(report))

    def test_default_provider_with_ollama_disabled_is_not_run(self):
        # EVE_OLLAMA=0 in this test process: the real probe path must
        # still refuse to invent a result.
        report = run_real_benchmark()
        self.assertEqual(report["status"], "NOT_RUN")
        self.assertTrue(report["real_model"])
        self.assertFalse(report["mock"])


class MockRunTests(unittest.TestCase):
    def test_mock_run_is_labelled_mock_everywhere(self):
        provider = MockGoodProvider()
        report = run_real_benchmark(provider=provider, is_mock=True,
                                    label="mock-before")
        self.assertEqual(report["status"], "MOCK_RUN")
        self.assertTrue(report["mock"])
        self.assertFalse(report["real_model"])
        self.assertEqual(report["model"], "mock-3b")
        self.assertIn("MOCK", render_summary(report))
        self.assertEqual(len(provider.calls), len(CASES))

    def test_mock_good_provider_scores_high_and_reports_latency_ram(self):
        report = run_real_benchmark(provider=MockGoodProvider(),
                                    is_mock=True)
        self.assertGreaterEqual(report["overall_score"], 90)
        self.assertEqual(set(report["axes"]), set(AXES))
        self.assertIsNotNone(report["latency_ms"]["mean"])
        self.assertIsNotNone(report["latency_ms"]["p95"])
        self.assertIn("eve_process_rss_mb_after", report["ram"])
        self.assertIsNone(report["ram"]["model_size_gb"])  # mock: unknown
        self.assertIn("unknown", report["ram"]["ollama_process_ram"])

    def test_broken_mock_scores_zero_without_crashing(self):
        report = run_real_benchmark(provider=MockBrokenProvider(),
                                    is_mock=True)
        self.assertEqual(report["overall_score"], 0.0)
        self.assertTrue(all(c["error"] for c in report["cases"]))

    def test_history_is_sent_to_provider(self):
        provider = MockGoodProvider()
        case = next(c for c in CASES if c.id == "RC02")
        run_real_benchmark(provider=provider, cases=[case], is_mock=True)
        roles = [m["role"] for m in provider.calls[0]]
        self.assertEqual(roles, ["system", "user", "assistant", "user"])


class ToolCallParsingTests(unittest.TestCase):
    def test_plain_json(self):
        call = parse_tool_call('{"tool": "reminder", "args": {"text": "لبن"}}')
        self.assertEqual(call["tool"], "reminder")
        self.assertEqual(call["args"]["text"], "لبن")

    def test_fenced_or_chatty_json(self):
        call = parse_tool_call(
            'تمام:\n```json\n{"tool": "tasks", "args": {}}\n```')
        self.assertEqual(call["tool"], "tasks")

    def test_no_tool_call_returns_none(self):
        self.assertIsNone(parse_tool_call("أهلًا يا حسين"))
        self.assertIsNone(parse_tool_call(""))
        self.assertIsNone(parse_tool_call('{"args": {}}'))


class CompareTests(unittest.TestCase):
    def _mock_report(self, provider, label):
        return run_real_benchmark(provider=provider, is_mock=True,
                                  label=label)

    def test_before_after_delta_and_flips(self):
        before = self._mock_report(MockBrokenProvider(), "before")
        after = self._mock_report(MockGoodProvider(), "after")
        comparison = compare_reports(before, after)
        self.assertTrue(comparison["comparable"])
        self.assertGreater(comparison["overall_delta"], 0)
        self.assertTrue(comparison["flipped"]["fixed"])
        self.assertEqual(comparison["flipped"]["regressed"], [])
        self.assertIn("قبل", render_comparison(comparison))

    def test_compare_with_not_run_refuses(self):
        not_run = run_real_benchmark(provider=MockUnavailableProvider())
        after = self._mock_report(MockGoodProvider(), "after")
        comparison = compare_reports(not_run, after)
        self.assertFalse(comparison["comparable"])
        self.assertIn("NOT_RUN", comparison["reason"])

    def test_mock_vs_real_warns(self):
        before = self._mock_report(MockGoodProvider(), "before")
        after = dict(before, mock=False, real_model=True, status="RUN")
        comparison = compare_reports(before, after)
        self.assertTrue(any("MOCK" in w for w in comparison["warnings"]))


class CliTests(unittest.TestCase):
    def test_cli_not_run_exits_2_and_writes_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            code = main(["--json", str(out), "--label", "cli-test"])
            self.assertEqual(code, 2)  # EVE_OLLAMA=0: NOT_RUN
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "NOT_RUN")
            self.assertEqual(report["label"], "cli-test")

    def test_cli_compare_not_run_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name in ("a.json", "b.json"):
                path = Path(tmp) / name
                path.write_text(json.dumps(
                    run_real_benchmark(
                        provider=MockUnavailableProvider())),
                    encoding="utf-8")
                paths.append(str(path))
            self.assertEqual(main(["--compare", *paths]), 2)


if __name__ == "__main__":
    unittest.main()
