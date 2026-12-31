"""v0.7: doc-hygiene checks/fixes, broken links, day summary."""

import tempfile
import unittest
from pathlib import Path

from eve.core.colony import Colony
from eve.guardian.checks import check_broken_doc_links, check_docs_quality
from eve.guardian.proposal import build_proposal, fix_doc_hygiene
from eve.summary import render_summary, summarize_day


def _repo(tmp: str) -> Path:
    root = Path(tmp)
    (root / "docs").mkdir()
    (root / "README.md").write_text("# Project\n\nSee [guide](docs/guide.md).\n")
    return root


class DocsQualityTests(unittest.TestCase):
    def test_hygiene_findings_and_autofix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _repo(tmp)
            (root / "docs" / "guide.md").write_text("some text  \nmore")
            findings = check_docs_quality(root)
            messages = [f.message for f in findings]
            self.assertTrue(any("H1" in m for m in messages))
            self.assertTrue(any("trailing" in m for m in messages))
            self.assertTrue(any("final newline" in m for m in messages))
            proposal = build_proposal(findings, root=root)
            self.assertIsNotNone(proposal)
            fixed = proposal.changes["docs/guide.md"]
            self.assertTrue(fixed.startswith("# Guide\n"))
            self.assertNotIn("  \n", fixed)
            self.assertTrue(fixed.endswith("\n"))
            # Fixing is idempotent: a second pass changes nothing.
            self.assertEqual(fix_doc_hygiene("docs/guide.md", fixed), fixed)

    def test_clean_docs_have_no_findings_or_proposal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _repo(tmp)
            (root / "docs" / "guide.md").write_text("# Guide\n\nText.\n")
            self.assertEqual(check_docs_quality(root), [])
            self.assertIsNone(build_proposal([], root=root))

    def test_broken_links_reported_not_autofixed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _repo(tmp)  # README links docs/guide.md, which is absent
            findings = check_broken_doc_links(root)
            self.assertEqual(len(findings), 1)
            self.assertIn("broken local link", findings[0].message)
            self.assertIsNone(build_proposal(findings, root=root))


class SummaryTests(unittest.TestCase):
    def test_day_summary_from_log(self):
        colony = Colony(db_path=":memory:")
        colony.run_cycle("my name is Housein")
        colony.run_cycle("please delete my files")
        summary = summarize_day(colony.memory)
        self.assertEqual(summary["stimuli"], 2)
        self.assertEqual(summary["executed"], 1)
        self.assertEqual(summary["blocked"], 1)
        self.assertIn("housein", summary["top_topics"])
        self.assertEqual(summary["blocked_examples"], ["please delete my files"])
        self.assertIn("EVE day summary", render_summary(summary))


if __name__ == "__main__":
    unittest.main()
