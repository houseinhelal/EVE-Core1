import tempfile
import unittest
from pathlib import Path

from eve.guardian import Guardian
from eve.guardian.checks import check_zero_budget, run_all_checks


def _make_repo(root: Path, files: dict[str, str]) -> Path:
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


HEALTHY = {
    "README.md": "# demo\n",
    "docs/architecture.md": "# arch\n",
    "docs/principles.md": "# principles\n",
    "eve/__init__.py": "",
    "eve/main.py": "import json\n\nprint(json.dumps({'ok': True}))\n",
}


class TestGuardianChecks(unittest.TestCase):
    def test_healthy_repo_has_no_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(Path(tmp), HEALTHY)
            self.assertEqual(run_all_checks(root, run_tests=False), [])

    def test_syntax_error_is_an_error_finding(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = dict(HEALTHY, **{"eve/broken.py": "def nope(:\n"})
            root = _make_repo(Path(tmp), files)
            findings = run_all_checks(root, run_tests=False)
            self.assertTrue(
                any(f.severity == "error" and "syntax" in f.message for f in findings)
            )

    def test_zero_budget_guard_flags_paid_dependency(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = dict(HEALTHY, **{"eve/main.py": "import requests\n"})
            root = _make_repo(Path(tmp), files)
            findings = check_zero_budget(root)
            self.assertEqual(len(findings), 1)
            self.assertIn("requests", findings[0].message)

    def test_todo_is_a_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = dict(HEALTHY, **{"eve/main.py": "# TODO: finish this\n"})
            root = _make_repo(Path(tmp), files)
            findings = run_all_checks(root, run_tests=False)
            self.assertTrue(any(f.severity == "warning" for f in findings))


class TestGuardianCycle(unittest.TestCase):
    def test_healthy_report_is_approved_and_remembered(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(Path(tmp), HEALTHY)
            with Guardian(root=root, run_tests=False) as guardian:
                first = guardian.run()
                second = guardian.run()
            self.assertTrue(first.healthy)
            self.assertTrue(first.approved)
            self.assertIn("healthy", first.summary)
            # Memory: the second run recalls the first.
            self.assertEqual(second.prior_runs, 1)

    def test_unhealthy_repo_reports_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = dict(HEALTHY, **{"eve/broken.py": "def nope(:\n"})
            root = _make_repo(Path(tmp), files)
            with Guardian(root=root, run_tests=False) as guardian:
                report = guardian.run()
            self.assertFalse(report.healthy)
            self.assertTrue(report.approved)
            self.assertIn("error", report.summary)

    def test_guardian_on_this_repository(self):
        root = Path(__file__).resolve().parent.parent
        with Guardian(root=root, run_tests=False) as guardian:
            report = guardian.run()
        self.assertTrue(report.healthy, report.summary)
        self.assertEqual(report.findings, [])


if __name__ == "__main__":
    unittest.main()
