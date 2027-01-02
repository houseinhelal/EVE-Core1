"""Tests for eve.research + eve.tool_creation (v0.31 worker B).

Fully offline and deterministic: research uses an injected mock
fetch (no network ever), tool creation runs in temp directories with
isolated subprocesses.  Covers the honesty contract (sources only
when fetched, fact/assumption/unknown separated, offline failure
without fabricated citations) and the full tool loop (detect ->
design -> generate -> sandbox -> measure -> bounded repair ->
register -> dispatch -> replace only when measurably better), plus
the minimal conversation wiring for both intents.
"""

import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from urllib.parse import urlsplit

from eve.research import (
    ALLOWED_HOSTS, ResearchEngine, default_fetch, render_research,
    sources_to_research_records,
)
from eve.self_model import SelfModel
from eve.tool_creation import ToolCreationEngine, match_template

FIXED_TIME = "2027-01-02T00:00:00+00:00"

WIKI_SEARCH = {"query": {"search": [
    {"title": "الذكاء الاصطناعي",
     "snippet": "الذكاء <span>الاصطناعي</span> فرع من علم الحاسوب."},
    {"title": "تعلم الآلة", "snippet": "تعلم الآلة فرع من الذكاء."},
]}}
WIKI_SUMMARY = {
    "title": "الذكاء الاصطناعي",
    "extract": "الذكاء الاصطناعي هو ذكاء الآلات.",
    "content_urls": {"desktop": {
        "page": "https://ar.wikipedia.org/wiki/الذكاء_الاصطناعي"}},
}
DDG = {
    "Heading": "Artificial intelligence",
    "AbstractText": "AI is intelligence demonstrated by machines.",
    "AbstractURL": "https://en.wikipedia.org/wiki/"
                   "Artificial_intelligence",
    "AbstractSource": "Wikipedia",
    "RelatedTopics": [],
}


def mock_fetch(url, timeout):
    assert urlsplit(url).hostname in ALLOWED_HOSTS, url
    if "list=search" in url:
        return json.dumps(WIKI_SEARCH).encode("utf-8")
    if "/page/summary/" in url:
        return WIKI_SUMMARY
    if "duckduckgo" in url:
        return DDG
    raise AssertionError(f"unexpected url {url}")


def failing_fetch(url, timeout):
    raise urllib.error.URLError("no network in tests")


class ResearchTests(unittest.TestCase):
    def engine(self, fetch=mock_fetch):
        return ResearchEngine(fetch=fetch, clock=lambda: FIXED_TIME)

    def test_sources_facts_assumptions_unknowns(self):
        result = self.engine().research("الذكاء الاصطناعي")
        self.assertTrue(result["ok"])
        self.assertEqual(result["mode"], "online")
        self.assertGreaterEqual(len(result["sources"]), 2)
        for source in result["sources"]:
            self.assertTrue(source["url"].startswith("https://"))
            self.assertEqual(source["fetched_at"], FIXED_TIME)
        # Facts are verbatim excerpts tied to a real source URL.
        source_urls = {s["url"] for s in result["sources"]}
        for fact in result["facts"]:
            self.assertEqual(fact["kind"], "fact")
            self.assertIn(fact["source_url"], source_urls)
        self.assertTrue(result["assumptions"])
        self.assertTrue(all(a.startswith("افتراض")
                            for a in result["assumptions"]))
        self.assertTrue(result["unknowns"])
        # Summary cites only URLs that were actually fetched.
        for source in result["sources"]:
            self.assertIn(source["url"], result["summary"])
        self.assertIn("مش معروف", result["summary"])

    def test_offline_failure_invents_nothing(self):
        engine = self.engine(fetch=failing_fetch)
        result = engine.research("الذكاء الاصطناعي")
        self.assertFalse(result["ok"])
        self.assertEqual(result["mode"], "offline")
        self.assertEqual(result["sources"], [])
        self.assertEqual(result["facts"], [])
        self.assertNotIn("http", result["summary"])
        self.assertIn("مش هخترع", result["summary"])
        self.assertTrue(result["errors"])
        self.assertEqual(engine.capability().status, "unknown")

    def test_partial_failure_keeps_real_sources(self):
        def fetch(url, timeout):
            if "duckduckgo" in url:
                raise urllib.error.URLError("ddg down")
            return mock_fetch(url, timeout)
        result = self.engine(fetch=fetch).research("الذكاء الاصطناعي")
        self.assertTrue(result["ok"])
        self.assertTrue(result["sources"])
        self.assertEqual([e["source"] for e in result["errors"]],
                         ["duckduckgo"])
        self.assertTrue(any("duckduckgo" in u
                            for u in result["unknowns"]))

    def test_empty_payloads_are_not_sources(self):
        result = self.engine(fetch=lambda url, timeout: {}).research(
            "موضوع مش موجود")
        self.assertFalse(result["ok"])
        self.assertEqual(result["sources"], [])

    def test_oversize_response_rejected(self):
        big = b"x" * 300_000
        result = self.engine(
            fetch=lambda url, timeout: big).research("موضوع")
        self.assertFalse(result["ok"])
        self.assertEqual(result["sources"], [])

    def test_allowlist_and_query_cannot_rewrite_host(self):
        seen = []

        def fetch(url, timeout):
            seen.append(url)
            return failing_fetch(url, timeout)
        self.engine(fetch=fetch).research("../../etc/passwd?x=1")
        for url in seen:
            self.assertIn(urlsplit(url).hostname, ALLOWED_HOSTS)
            self.assertEqual(urlsplit(url).scheme, "https")
        with self.assertRaises(ValueError):
            default_fetch("https://evil.example.com/steal", timeout=1)
        with self.assertRaises(ValueError):
            default_fetch("http://ar.wikipedia.org/wiki/x", timeout=1)

    def test_research_records_only_known_licences(self):
        result = self.engine().research("الذكاء الاصطناعي")
        records = sources_to_research_records(result)
        self.assertTrue(records)
        for record in records:
            self.assertEqual(record["license"], "CC BY-SA 4.0")
            self.assertIn("wikipedia.org", record["url"])
        # And they pass the Skill Factory provenance gate.
        from eve.skill_factory import validate_research
        self.assertEqual(len(validate_research(records)),
                         len(records))

    def test_capability_after_success_is_limited(self):
        engine = self.engine()
        self.assertEqual(engine.capability().status, "unknown")
        engine.research("الذكاء الاصطناعي")
        capability = engine.capability()
        self.assertEqual(capability.status, "limited")
        self.assertIn("internet_research", capability.name)

    def test_render_failure_has_no_citations(self):
        result = self.engine(fetch=failing_fetch).research("سؤال")
        self.assertNotIn("[1]", render_research(result))


class ToolCreationCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        self.self_model = SelfModel()
        self.engine = ToolCreationEngine(
            self.data, self_model=self.self_model)

    def tearDown(self):
        self.tmp.cleanup()


class DetectTests(ToolCreationCase):
    def test_missing_capability_detected(self):
        report = self.engine.detect_missing("عد الكلمات في نص")
        self.assertTrue(report["missing"])
        self.assertFalse(report["covered"])

    def test_builtin_capability_covered(self):
        report = self.engine.detect_missing("تسويق")
        self.assertTrue(report["covered"], report)
        self.assertFalse(report["missing"])

    def test_template_matching_arabic_and_english(self):
        self.assertEqual(match_template("عايز عد الكلمات")["name"],
                         "word_count")
        self.assertEqual(match_template("average of numbers")["name"],
                         "average_numbers")
        self.assertIsNone(match_template("ترجمة الشعر إلى موسيقى"))


class FullLoopTests(ToolCreationCase):
    def test_create_register_dispatch_and_reuse(self):
        report = self.engine.create_tool(
            "عد الكلمات في نص", approved=True,
            use_args=["one two three"])
        self.assertEqual(report["status"], "created_active", report)
        self.assertEqual(report["tool"], "word_count")
        self.assertEqual(report["active_version"], "0.1.0")
        self.assertEqual(report["measure"]["accuracy"], 1.0)
        self.assertEqual(len(report["attempts"]), 1)
        self.assertEqual(report["dispatch"]["result"], 3)
        # Library: SQLite + JSON mirror + factory files, in data dir.
        self.assertTrue((self.data / "tools.db").is_file())
        library = json.loads(
            (self.data / "library.json").read_text(encoding="utf-8"))
        self.assertEqual(library["tools"][0]["name"], "word_count")
        self.assertEqual(
            library["tools"][0]["active_version"], "0.1.0")
        # SelfModel learned the capability.
        can, _why = self.self_model.can_do("word_count")
        self.assertTrue(can)
        # Auto-use dispatch by name and by capability.
        self.assertEqual(
            self.engine.dispatch("word_count", "a b")["result"], 2)
        self.assertEqual(
            self.engine.dispatch("عد الكلمات في نص", "a b c")["result"],
            3)
        # Second request reuses the existing tool, no new version.
        again = self.engine.create_tool(
            "عد الكلمات في نص", approved=True, use_args=["x y"])
        self.assertEqual(again["status"], "exists")
        self.assertEqual(again["dispatch"]["result"], 2)
        self.assertEqual(
            len(self.engine.library.get("word_count")["versions"]), 1)

    def test_unapproved_tool_registered_but_not_dispatchable(self):
        report = self.engine.create_tool("متوسط الأرقام")
        self.assertEqual(report["status"],
                         "created_pending_approval")
        self.assertTrue(report["pending_approval"])
        result = self.engine.dispatch("average_numbers", [2, 4])
        self.assertFalse(result["ok"])
        self.assertIn("موافقتك", result["error"])

    def test_unknown_capability_needs_code_not_fabrication(self):
        report = self.engine.create_tool(
            "ترجمة الشعر إلى موسيقى", approved=True)
        self.assertEqual(report["status"], "needs_code")
        self.assertEqual(self.engine.list_tools(), [])
        self.assertTrue(report["design"]["name"])
        self.assertTrue(report["known_templates"])

    def test_dispatch_unknown_tool(self):
        result = self.engine.dispatch("no_such_tool", 1)
        self.assertFalse(result["ok"])

    def test_research_provenance_attached_at_registration(self):
        research = ResearchEngine(
            fetch=mock_fetch, clock=lambda: FIXED_TIME).research(
                "الذكاء الاصطناعي")
        report = self.engine.create_tool(
            "عد الكلمات", approved=True, research_result=research)
        self.assertEqual(report["status"], "created_active")
        manifest = self.engine.factory.get_manifest("word_count")
        self.assertTrue(manifest["research"])
        self.assertTrue(all(
            s["license"] == "CC BY-SA 4.0"
            for s in manifest["research"]))


BUGGY = {"code": "def run(n=0):\n    return n + 1\n",
         "test_code": (
             "import unittest\nfrom skill import run\n\n\n"
             "class TestDouble(unittest.TestCase):\n"
             "    def test_double(self):\n"
             "        self.assertEqual(run(3), 6)\n"),
         "benchmark_cases": [{"name": "three", "function": "run",
                              "args": [3], "expected": 6}]}
FIXED = {**BUGGY, "code": "def run(n=0):\n    return n * 2\n"}


class RepairTests(ToolCreationCase):
    def test_repair_loop_uses_feedback_then_registers(self):
        feedback_seen = []

        def generator(design, feedback):
            feedback_seen.append(feedback)
            return BUGGY if feedback is None else FIXED

        engine = ToolCreationEngine(
            Path(self.tmp.name) / "repair", code_generator=generator)
        report = engine.create_tool("double a number", approved=True,
                                    use_args=[21])
        self.assertEqual(report["status"], "created_active", report)
        self.assertEqual(len(report["attempts"]), 2)
        self.assertFalse(report["attempts"][0]["ok"])
        self.assertTrue(feedback_seen[1])  # failure fed back
        self.assertEqual(report["dispatch"]["result"], 42)

    def test_repair_loop_is_bounded_and_registers_nothing(self):
        counter = {"n": 0}

        def generator(design, feedback):
            counter["n"] += 1
            return {**BUGGY,
                    "code": f"# try {counter['n']}\n"
                            "def run(n=0):\n    return n + 1\n"}

        engine = ToolCreationEngine(
            Path(self.tmp.name) / "bounded",
            code_generator=generator, max_repairs=2)
        report = engine.create_tool("double a number", approved=True)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(len(report["attempts"]), 3)  # 1 + 2 repairs
        self.assertEqual(engine.list_tools(), [])

    def test_safety_scan_blocks_dangerous_code(self):
        engine = ToolCreationEngine(
            Path(self.tmp.name) / "unsafe", max_repairs=0)
        report = engine.create_tool(
            "run a shell command", approved=True,
            code="import subprocess\n\n\n"
                 "def run(cmd=''):\n"
                 "    return subprocess.run(cmd, shell=True)\n",
            test_code=BUGGY["test_code"])
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["attempts"][0]["stage"],
                         "safety_scan")
        self.assertEqual(engine.list_tools(), [])

    def test_markdown_fences_repaired_deterministically(self):
        engine = ToolCreationEngine(
            Path(self.tmp.name) / "fences", max_repairs=1)
        report = engine.create_tool(
            "double a number", approved=True,
            code="```python\ndef run(n=0):\n    return n * 2\n```",
            test_code=BUGGY["test_code"],
            benchmark_cases=BUGGY["benchmark_cases"])
        self.assertEqual(report["status"], "created_active", report)
        self.assertEqual(len(report["attempts"]), 2)


SLOW = ("import time\n\n\n"
        "def run(n=0):\n"
        "    time.sleep(0.05)\n"
        "    return n * 2\n")
FAST = "def run(n=0):\n    return n * 2\n"


class VersionReplaceTests(ToolCreationCase):
    def test_better_version_replaces_incumbent(self):
        first = self.engine.create_tool(
            "double a number", name="doubler", approved=True,
            code=SLOW, test_code=BUGGY["test_code"],
            benchmark_cases=BUGGY["benchmark_cases"])
        self.assertEqual(first["status"], "created_active", first)
        second = self.engine.improve_tool(
            "double a number", name="doubler", approved=True,
            code=FAST, test_code=BUGGY["test_code"],
            benchmark_cases=BUGGY["benchmark_cases"])
        self.assertEqual(second["status"], "replaced_incumbent",
                         second)
        self.assertEqual(second["active_version"], "0.1.1")
        self.assertEqual(
            self.engine.dispatch("doubler", 5)["result"], 10)
        self.assertEqual(
            self.engine.library.get("doubler")["active_version"],
            "0.1.1")

    def test_not_better_version_keeps_incumbent(self):
        self.engine.create_tool("عد الكلمات", approved=True)
        again = self.engine.improve_tool("عد الكلمات", approved=True)
        self.assertEqual(again["status"], "kept_incumbent", again)
        self.assertEqual(again["active_version"], "0.1.0")
        self.assertEqual(again["version"], "0.1.1")
        self.assertEqual(
            self.engine.dispatch("word_count", "a b")["result"], 2)

    def test_propose_to_self_dev_is_draft_only(self):
        from eve.self_dev import SelfDevPipeline
        self.engine.create_tool("عد الكلمات", approved=True)
        root = Path(self.tmp.name) / "project"
        root.mkdir()
        with SelfDevPipeline(root=str(root),
                             db_path=":memory:") as pipeline:
            proposal = self.engine.propose_to_self_dev(
                "word_count", pipeline)
        self.assertEqual(proposal["status"], "draft")
        self.assertFalse((root / "eve" / "word_count.py").exists())


class ConversationWiringTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        from eve.conversation import ConversationEngine
        from eve.model_router import ModelRouter, OfflineProvider
        self.engine = ConversationEngine(
            router=ModelRouter(providers=[OfflineProvider()]),
            research_engine=ResearchEngine(
                fetch=mock_fetch, clock=lambda: FIXED_TIME),
            tool_creation_engine=ToolCreationEngine(
                Path(self.tmp.name) / "tools"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_research_intent(self):
        result = self.engine.respond("ابحث عن الذكاء الاصطناعي")
        self.assertEqual(result["act"], "research")
        self.assertIn("research", result["tools_used"])
        self.assertIn("ar.wikipedia.org", result["reply"])
        self.assertIn("مش معروف", result["reply"])

    def test_tool_creation_and_use_intents(self):
        created = self.engine.respond("اصنع أداة لعد الكلمات في نص")
        self.assertEqual(created["act"], "tool_creation")
        self.assertIn("word_count", created["reply"])
        used = self.engine.respond(
            "استخدم أداة word_count one two three")
        self.assertEqual(used["act"], "tool_use")
        self.assertIn("3", used["reply"])

    def test_tool_creation_unknown_is_honest(self):
        result = self.engine.respond(
            "اصنع أداة لترجمة الشعر إلى موسيقى")
        self.assertEqual(result["act"], "tool_creation")
        self.assertIn("ما اخترعتش كود", result["reply"])


if __name__ == "__main__":
    unittest.main()
