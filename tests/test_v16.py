"""v0.16: antivirus, coder, deeper commerce."""

import tempfile
import unittest
from pathlib import Path

from eve import antivirus, coder
from eve.commerce import niche_score


class AntivirusTests(unittest.TestCase):
    def test_malicious_patterns_flagged(self):
        with tempfile.TemporaryDirectory() as folder:
            evil = Path(folder) / "update.ps1"
            evil.write_text(
                "powershell -EncodedCommand AAA; Invoke-Expression $x",
                encoding="utf-8")
            report = antivirus.scan_file(str(evil))
            self.assertEqual(report["risk"], "عالي")
            clean = Path(folder) / "notes.txt"
            clean.write_text("قائمة مشتريات", encoding="utf-8")
            self.assertEqual(antivirus.scan_file(str(clean))["risk"], "منخفض")
            folder_report = antivirus.scan_folder(folder)
            self.assertEqual(len(folder_report["suspicious"]), 1)


class CoderTests(unittest.TestCase):
    def test_scaffold_generates_runnable_files(self):
        project = coder.scaffold_project("my app", "python-cli")
        self.assertIn("my_app/main.py", project["files"])
        compile(project["files"]["my_app/main.py"], "main.py", "exec")

    def test_review_catches_real_defects(self):
        report = coder.review_code(
            "def f(items=[]):\n    try:\n        eval('1')\n"
            "    except:\n        pass\n")
        self.assertFalse(report["healthy"])
        self.assertGreaterEqual(len(report["findings"]), 3)
        self.assertTrue(coder.review_code("x = 1\n")["healthy"])


class CommerceDeepTests(unittest.TestCase):
    def test_niche_score_frank(self):
        strong = niche_score(9, 2, 9, 8, 7)
        weak = niche_score(2, 9, 2, 2, 1)
        self.assertGreater(strong["score"], weak["score"])
        self.assertIn("وهم", weak["verdict"])


if __name__ == "__main__":
    unittest.main()
