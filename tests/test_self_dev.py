"""Governed self-development: no approval, no apply. Ever."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

from eve.self_dev import SelfDevError, SelfDevPipeline

TOOL_V1 = 'def greet():\n    return "hello"\n'
TOOL_V2 = 'def greet():\n    return "ahlan"\n'
TEST_TOOL = (
    "import unittest\n"
    "from eve.tool import greet\n\n"
    "class ToolTests(unittest.TestCase):\n"
    "    def test_greet(self):\n"
    "        self.assertIn(greet(), ('hello', 'ahlan'))\n"
)


class SelfDevTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "eve").mkdir()
        (self.root / "tests").mkdir()
        (self.root / "eve" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "tests" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "eve" / "tool.py").write_text(TOOL_V1, encoding="utf-8")
        (self.root / "tests" / "test_tool.py").write_text(
            TEST_TOOL, encoding="utf-8")
        self.db = str(self.root / "state.db")
        self.pipe = SelfDevPipeline(root=str(self.root), db_path=self.db)

    def tearDown(self):
        self.pipe.close()
        self.tmp.cleanup()

    def _proposal(self, files=None):
        return self.pipe.create_proposal(
            "تحسين التحية", "سبب", files or {"eve/tool.py": TOOL_V2})

    def _approved(self, files=None):
        proposal = self._proposal(files)
        proposal = self.pipe.run_sandbox(proposal.id)
        self.assertEqual(proposal.status, "sandbox_passed",
                         proposal.sandbox)
        return self.pipe.approve(proposal.id, "Housein", proposal.digest)

    # -- the core guarantees ------------------------------------------------

    def test_no_apply_without_approval(self):
        proposal = self._proposal()
        with self.assertRaises(SelfDevError):  # draft
            self.pipe.apply(proposal.id)
        with self.assertRaises(SelfDevError):  # approve before sandbox
            self.pipe.approve(proposal.id, "Housein", proposal.digest)
        proposal = self.pipe.run_sandbox(proposal.id)
        self.assertEqual(proposal.status, "sandbox_passed")
        with self.assertRaises(SelfDevError):  # tested but not approved
            self.pipe.apply(proposal.id)
        with self.assertRaises(SelfDevError):  # wrong digest approved
            self.pipe.approve(proposal.id, "Housein", "0" * 64)
        with self.assertRaises(SelfDevError):  # anonymous approval
            self.pipe.approve(proposal.id, "  ", proposal.digest)
        self.assertEqual(
            (self.root / "eve" / "tool.py").read_text(encoding="utf-8"),
            TOOL_V1)

    def test_sandbox_failure_blocks_approval_and_apply(self):
        broken = self._proposal(
            {"eve/tool.py": 'def greet():\n    return "broken"\n'})
        broken = self.pipe.run_sandbox(broken.id)
        self.assertEqual(broken.status, "sandbox_failed")
        self.assertFalse(broken.sandbox["ok"])
        with self.assertRaises(SelfDevError):
            self.pipe.approve(broken.id, "Housein", broken.digest)
        with self.assertRaises(SelfDevError):
            self.pipe.apply(broken.id)
        # Real tree untouched by the sandbox run.
        self.assertEqual(
            (self.root / "eve" / "tool.py").read_text(encoding="utf-8"),
            TOOL_V1)
        # Syntax errors fail the sandbox too, and amend + retest recovers.
        syntax = self._proposal({"eve/tool.py": "def greet(:\n"})
        syntax = self.pipe.run_sandbox(syntax.id)
        self.assertEqual(syntax.status, "sandbox_failed")
        self.pipe.amend_proposal(syntax.id, {"eve/tool.py": TOOL_V2})
        fixed = self.pipe.run_sandbox(syntax.id)
        self.assertEqual(fixed.status, "sandbox_passed", fixed.sandbox)

    def test_apply_with_backup_then_rollback_restores(self):
        proposal = self._approved({
            "eve/tool.py": TOOL_V2,
            "eve/extra.py": "VALUE = 1\n",
        })
        applied = self.pipe.apply(proposal.id)
        self.assertEqual(applied.status, "applied")
        self.assertEqual(
            (self.root / "eve" / "tool.py").read_text(encoding="utf-8"),
            TOOL_V2)
        self.assertTrue((self.root / "eve" / "extra.py").is_file())
        manifest = json.loads(
            (Path(applied.backup_dir) / "manifest.json").read_text(
                encoding="utf-8"))
        self.assertTrue(manifest["files"]["eve/tool.py"]["existed"])
        self.assertFalse(manifest["files"]["eve/extra.py"]["existed"])

        rolled = self.pipe.rollback(proposal.id)
        self.assertEqual(rolled.status, "rolled_back")
        self.assertEqual(
            (self.root / "eve" / "tool.py").read_text(encoding="utf-8"),
            TOOL_V1)
        self.assertFalse((self.root / "eve" / "extra.py").exists())
        with self.assertRaises(SelfDevError):  # no double rollback
            self.pipe.rollback(proposal.id)
        events = [e["event"] for e in self.pipe.events(proposal.id)]
        self.assertEqual(events, ["created", "sandbox_passed", "approved",
                                  "applied", "rolled_back"])

    # -- guardrails ----------------------------------------------------------

    def test_protected_and_escaping_paths_refused(self):
        for bad in ("../outside.py", "/abs.py", "eve/self_dev.py",
                    "eve/evolve.py", "tests/test_self_dev.py", ".env",
                    "eve/secret_key.py", "data/x.py", "eve/blob.exe"):
            with self.assertRaises(SelfDevError, msg=bad):
                self.pipe.create_proposal("x", "y", {bad: "x = 1\n"})

    def test_stale_base_blocks_apply(self):
        proposal = self._approved()
        (self.root / "eve" / "tool.py").write_text(
            'def greet():\n    return "changed meanwhile"\n',
            encoding="utf-8")
        with self.assertRaises(SelfDevError):
            self.pipe.apply(proposal.id)

    def test_rollback_refuses_to_clobber_later_edits(self):
        proposal = self._approved()
        self.pipe.apply(proposal.id)
        (self.root / "eve" / "tool.py").write_text(
            'def greet():\n    return "owner edit"\n', encoding="utf-8")
        with self.assertRaises(SelfDevError):
            self.pipe.rollback(proposal.id)
        self.pipe.rollback(proposal.id, force=True)
        self.assertEqual(
            (self.root / "eve" / "tool.py").read_text(encoding="utf-8"),
            TOOL_V1)

    def test_sandbox_timeout_fails_closed(self):
        pipe = SelfDevPipeline(
            root=str(self.root), db_path=":memory:",
            test_command=[sys.executable, "-c",
                          "import time; time.sleep(10)"],
            sandbox_timeout=0.5)
        try:
            proposal = pipe.create_proposal(
                "بطيء", "سبب", {"eve/tool.py": TOOL_V2})
            result = pipe.run_sandbox(proposal.id)
            self.assertEqual(result.status, "sandbox_failed")
            self.assertIn("الحد الزمني", result.sandbox["error"])
        finally:
            pipe.close()

    def test_state_persists_across_restart(self):
        proposal = self._approved()
        self.pipe.close()
        self.pipe = SelfDevPipeline(root=str(self.root), db_path=self.db)
        loaded = self.pipe.get(proposal.id)
        self.assertEqual(loaded.status, "approved")
        self.assertEqual(loaded.approver, "Housein")
        self.assertEqual(loaded.approved_digest, loaded.digest)
        self.pipe.apply(proposal.id)  # approval survives restart
        self.assertEqual(
            (self.root / "eve" / "tool.py").read_text(encoding="utf-8"),
            TOOL_V2)

    def test_prepare_tool_proposal_requires_test(self):
        with self.assertRaises(SelfDevError):
            self.pipe.prepare_tool_proposal(
                "newtool", "VALUE = 1\n", "# no tests here\n")
        proposal = self.pipe.prepare_tool_proposal(
            "newtool", "def value():\n    return 1\n",
            "import unittest\nfrom eve.newtool import value\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_value(self):\n"
            "        self.assertEqual(value(), 1)\n")
        self.assertEqual(proposal.kind, "tool")
        result = self.pipe.run_sandbox(proposal.id)
        self.assertEqual(result.status, "sandbox_passed", result.sandbox)
        self.assertFalse((self.root / "eve" / "newtool.py").exists())

    def test_idea_draft_cannot_be_applied(self):
        idea = self.pipe.create_proposal("فكرة", "من الفحص الذاتي", {},
                                         kind="deepen")
        result = self.pipe.run_sandbox(idea.id)
        self.assertEqual(result.status, "sandbox_failed")
        with self.assertRaises(SelfDevError):
            self.pipe.apply(idea.id)

    def test_research_is_read_only_and_allowlisted(self):
        seen = {}

        def fake_fetcher(url):
            seen["url"] = url
            return {"title": "ذكاء اصطناعي", "extract": "ملخص نصي."}

        result = self.pipe.research("ذكاء اصطناعي", fetcher=fake_fetcher)
        self.assertEqual(result["excerpt"], "ملخص نصي.")
        self.assertTrue(seen["url"].startswith("https://ar.wikipedia.org/"))
        refused = self.pipe.research("x", source="random_site",
                                     fetcher=fake_fetcher)
        self.assertIn("error", refused)
        failed = self.pipe.research(
            "x", fetcher=lambda url: (_ for _ in ()).throw(OSError("down")))
        self.assertIn("error", failed)  # honest failure, no invented text
        self.assertEqual(self.pipe.list_proposals(), [])  # nothing created


if __name__ == "__main__":
    unittest.main()
