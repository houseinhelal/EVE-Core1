"""Tests for the governed Skill Factory upgrade (v0.31 stage).

Covers: need analysis, research license provenance, design +
permission-expansion ban, AST safety scan, sandbox build/test,
benchmark + compare/replace decision, versioning/deps/backup/
rollback file restore, and origin honesty (no fake independence).
Legacy API behaviour is covered by tests/test_cognitive.py.
"""

import json
import tempfile
import unittest
from pathlib import Path

from eve.skill_factory import (
    SkillFactory, SkillFactoryError, analyze_need, safety_scan,
    validate_design, validate_research,
)

GOOD_CODE = "def add(a, b):\n    return a + b\n"
GOOD_TESTS = (
    "import unittest\n"
    "from skill import add\n\n"
    "class TestAdd(unittest.TestCase):\n"
    "    def test_add(self):\n"
    "        self.assertEqual(add(2, 3), 5)\n"
)
SLOW_CODE = (
    "import time\n\n"
    "def add(a, b):\n"
    "    time.sleep(0.03)\n"
    "    return a + b\n"
)
DESIGN = {
    "inputs": [{"name": "a", "type": "number"}, "b"],
    "outputs": ["sum"],
    "dependencies": [],
    "permissions": ["compute"],
}
RESEARCH = [{"title": "Python docs: functions", "license": "PSF-2.0",
             "url": "https://docs.python.org/3/tutorial/"}]


class FactoryCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "factory"
        self.factory = SkillFactory(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def build_adder(self, code=GOOD_CODE, **kwargs):
        kwargs.setdefault("origin", "eve-built")
        return self.factory.build_skill(
            "adder", code, GOOD_TESTS, capabilities=["add numbers"],
            **kwargs)


class TestAnalyzeNeed(unittest.TestCase):
    def test_covered_by_existing_tool(self):
        report = analyze_need(
            "send email",
            [{"name": "mailer", "capabilities": ["send email"]}])
        self.assertTrue(report["covered"])
        self.assertFalse(report["gap"])
        self.assertEqual(report["severity"], "none")
        self.assertEqual(report["recommendation"], "reuse_existing")
        self.assertEqual(report["covering_tools"][0]["tool"], "mailer")

    def test_partial_match_is_low_severity_gap(self):
        report = analyze_need(
            "send email report",
            [{"name": "mailer", "capabilities": ["sending emails"]}])
        self.assertFalse(report["covered"])
        self.assertTrue(report["partial_matches"])
        self.assertIn(report["severity"], ("low", "medium"))

    def test_no_match_and_criticality_escalates(self):
        report = analyze_need(
            {"name": "translate sign language", "criticality": "critical"},
            [{"name": "mailer", "capabilities": ["send email"]}])
        self.assertFalse(report["covered"])
        self.assertEqual(report["severity"], "critical")
        self.assertEqual(report["severity_score"], 4)
        self.assertEqual(report["recommendation"], "build_new")

    def test_empty_capability_rejected(self):
        with self.assertRaises(ValueError):
            analyze_need("   ", [])

    def test_factory_defaults_to_own_skills(self):
        with tempfile.TemporaryDirectory() as tmp:
            factory = SkillFactory(Path(tmp) / "f")
            factory.create_skill("adder", GOOD_CODE, GOOD_TESTS,
                                 capabilities=["add numbers"])
            report = factory.analyze_need("add numbers")
            self.assertTrue(report["covered"])


class TestResearchProvenance(FactoryCase):
    def test_missing_license_rejected(self):
        for sources in (
                [{"title": "x", "url": "https://example.org"}],
                [{"title": "x", "license": "unknown",
                  "url": "https://example.org"}],
                [{"title": "x", "license": "  ", "note": "n"}],
                [{"license": "MIT", "url": "https://example.org"}],
                [{"title": "x", "license": "MIT"}],
                []):
            with self.assertRaises(ValueError, msg=str(sources)):
                validate_research(sources)
            with self.assertRaises(ValueError, msg=str(sources)):
                self.factory.attach_research("adder", sources)

    def test_attach_before_build_folds_into_manifest(self):
        outcome = self.factory.attach_research("adder", RESEARCH)
        self.assertTrue(outcome["pending"])
        manifest = self.build_adder()
        self.assertEqual(manifest["research"][0]["license"], "PSF-2.0")
        self.assertTrue(manifest["pipeline"]["stages"]["research"])

    def test_attach_to_existing_version(self):
        self.build_adder()
        outcome = self.factory.attach_research(
            "adder", [{"title": "Notes", "license": "CC0",
                       "note": "owner notes"}])
        self.assertEqual(outcome["version"], "0.1.0")
        self.assertEqual(
            self.factory.get_manifest("adder")["research"][0]["license"],
            "CC0")


class TestDesign(FactoryCase):
    def test_valid_design_normalized(self):
        design = validate_design(DESIGN, ["compute", "read_files"])
        self.assertEqual(design["permissions"], ["compute"])
        self.assertEqual(design["allowed_permissions"],
                         ["compute", "read_files"])

    def test_permission_expansion_forbidden(self):
        with self.assertRaises(PermissionError):
            validate_design(DESIGN, [])  # nothing allowed
        with self.assertRaises(PermissionError):
            validate_design(
                {**DESIGN, "permissions": ["compute", "network"]},
                ["compute"])
        with self.assertRaises(PermissionError):
            self.factory.design_skill("adder", DESIGN,
                                      allowed_permissions=[])

    def test_design_requires_inputs_and_outputs(self):
        with self.assertRaises(ValueError):
            validate_design({"inputs": [], "outputs": ["x"]}, [])
        with self.assertRaises(ValueError):
            validate_design({"inputs": ["x"]}, [])

    def test_design_record_pending_then_built(self):
        self.factory.design_skill("adder", DESIGN,
                                  allowed_permissions=["compute"])
        manifest = self.build_adder()
        self.assertEqual(manifest["design"]["permissions"], ["compute"])
        self.assertEqual(manifest["permissions"], ["compute"])

    def test_build_with_expanding_permissions_writes_nothing(self):
        with self.assertRaises(PermissionError):
            self.factory.build_skill(
                "adder", GOOD_CODE, GOOD_TESTS, design=DESIGN,
                allowed_permissions=[])
        self.assertEqual(self.factory.list_versions("adder"), [])


class TestSafetyScan(unittest.TestCase):
    def assert_rejected(self, code):
        scan = safety_scan(code)
        self.assertFalse(scan["ok"], code)
        self.assertTrue(scan["violations"])

    def test_rejects_process_and_dynamic_code(self):
        for code in (
                "import os\ndef f():\n    os.system('ls')\n",
                "import subprocess\ndef f():\n    subprocess.run(['ls'])\n",
                "def f(x):\n    return eval(x)\n",
                "def f(x):\n    exec(x)\n",
                "def f(x):\n    return compile(x, 's', 'eval')\n",
                "def f():\n    return __import__('os')\n",
                "from os import system\ndef f():\n    system('ls')\n",
                "import importlib\ndef f():\n    return importlib\n",
                "def f(x):\n    return x.__class__.__subclasses__()\n",
        ):
            self.assert_rejected(code)

    def test_rejects_network_imports(self):
        for code in ("import socket\n", "import urllib.request\n",
                     "import requests\n", "from http import client\n"):
            self.assert_rejected(code)

    def test_rejects_open_write_outside_sandbox(self):
        for code in (
                "def f():\n    open('/etc/passwd', 'w')\n",
                "def f():\n    open('../evil.txt', 'w')\n",
                "def f(p):\n    open(p, 'w')\n",
                "def f(p):\n    open('out.txt', p)\n",
                "def f():\n    open('/etc/passwd').read()\n",
        ):
            self.assert_rejected(code)

    def test_allows_pure_code_and_sandbox_relative_write(self):
        scan = safety_scan(
            "import json\n"
            "def save(data):\n"
            "    with open('out.json', 'w') as fh:\n"
            "        fh.write(json.dumps(data))\n"
            "    return len(data)\n")
        self.assertTrue(scan["ok"], scan)
        self.assertEqual(scan["imports"], ["json"])

    def test_dangerous_words_in_strings_are_not_false_positives(self):
        scan = safety_scan(
            "TEXT = 'os.system eval subprocess'\n"
            "def f():\n    return TEXT\n")
        self.assertTrue(scan["ok"], scan)

    def test_syntax_error_reported(self):
        scan = safety_scan("def broken(:\n")
        self.assertFalse(scan["ok"])
        self.assertEqual(scan["violations"][0]["rule"], "syntax")


class TestBuildSandbox(FactoryCase):
    def test_rejected_code_leaves_no_directory(self):
        with self.assertRaises(SkillFactoryError):
            self.factory.build_skill(
                "evil", "import os\ndef f():\n    os.system('ls')\n",
                GOOD_TESTS)
        self.assertEqual(self.factory.list_versions("evil"), [])
        self.assertFalse((self.root / "skills" / "evil").exists())

    def test_build_writes_only_inside_sandbox(self):
        manifest = self.build_adder(design=DESIGN,
                                    allowed_permissions=["compute"],
                                    research=RESEARCH)
        version_dir = self.root / "skills" / "adder" / "v0.1.0"
        self.assertTrue((version_dir / "skill.py").is_file())
        self.assertEqual(manifest["status"], "draft")  # never auto-active
        self.assertIsNone(self.factory.active_version("adder"))
        self.assertTrue(manifest["safety_scan"]["ok"])
        self.assertEqual(manifest["pipeline"]["missing"],
                         ["need_analysis", "sandbox_test", "benchmark"])

    def test_require_design_and_research_gates(self):
        with self.assertRaises(SkillFactoryError):
            self.build_adder(require_design=True)
        with self.assertRaises(SkillFactoryError):
            self.build_adder(require_research=True)
        self.factory.attach_research("adder", RESEARCH)
        self.factory.design_skill("adder", DESIGN,
                                  allowed_permissions=["compute"])
        manifest = self.build_adder(require_design=True,
                                    require_research=True)
        self.assertEqual(manifest["version"], "0.1.0")


class TestOriginHonesty(FactoryCase):
    def test_default_origin_is_conservative(self):
        manifest = self.factory.create_skill("adder", GOOD_CODE, GOOD_TESTS)
        self.assertEqual(manifest["origin"], "external-wrapper")

    def test_wrapper_cannot_be_marked_eve_built(self):
        with self.assertRaises(SkillFactoryError):
            self.build_adder(wraps_external=True)
        with self.assertRaises(SkillFactoryError):
            self.build_adder(external_dependency="some_lib")

    def test_non_stdlib_import_cannot_be_eve_built_or_stdlib(self):
        code = "import numpy\ndef add(a, b):\n    return a + b\n"
        for origin in ("eve-built", "stdlib"):
            with self.assertRaises(SkillFactoryError, msg=origin):
                self.factory.build_skill("adder", code, GOOD_TESTS,
                                         origin=origin)
        manifest = self.factory.build_skill(
            "adder", code, GOOD_TESTS, origin="external-wrapper")
        self.assertIn("numpy", manifest["dependencies"])
        report = self.factory.dependency_report("adder")
        self.assertEqual(report["external"], ["numpy"])

    def test_stdlib_origin_with_stdlib_imports_ok(self):
        manifest = self.factory.build_skill(
            "adder", "import math\ndef add(a, b):\n"
                     "    return math.fsum([a, b])\n",
            GOOD_TESTS, origin="stdlib")
        self.assertEqual(manifest["origin"], "stdlib")
        self.assertIn("math", manifest["dependencies"])

    def test_unknown_origin_rejected(self):
        with self.assertRaises(SkillFactoryError):
            self.build_adder(origin="totally-mine")


class TestSandboxTest(FactoryCase):
    def test_snippet_pass_and_fail_reported_honestly(self):
        self.build_adder()
        ok = self.factory.run_sandbox_test(
            "adder", snippet="from skill import add\n"
                             "assert add(2, 3) == 5\nprint('ok')\n",
            timeout=20)
        self.assertTrue(ok["passed"], ok)
        self.assertIn("ok", ok["stdout"])
        bad = self.factory.run_sandbox_test(
            "adder", snippet="from skill import add\n"
                             "assert add(2, 3) == 6\n", timeout=20)
        self.assertFalse(bad["passed"])
        self.assertNotEqual(bad["returncode"], 0)

    def test_snippet_timeout(self):
        self.build_adder()
        outcome = self.factory.run_sandbox_test(
            "adder", snippet="import time\ntime.sleep(30)\n", timeout=1.0)
        self.assertTrue(outcome["timed_out"])
        self.assertFalse(outcome["passed"])

    def test_dangerous_snippet_never_runs(self):
        self.build_adder()
        with self.assertRaises(SkillFactoryError):
            self.factory.run_sandbox_test(
                "adder", snippet="import subprocess\n"
                                 "subprocess.run(['ls'])\n")

    def test_no_snippet_runs_unittest_suite(self):
        self.build_adder()
        outcome = self.factory.sandbox_test("adder", timeout=20)
        self.assertTrue(outcome["passed"], outcome)
        self.assertTrue(
            self.factory.get_manifest("adder")["last_test"]["passed"])


class TestBenchmarkCompare(FactoryCase):
    CASES = [{"name": "add", "function": "add", "args": [2, 3],
              "expected": 5}]

    def make_two_versions(self, candidate_code=GOOD_CODE,
                          incumbent_code=SLOW_CODE):
        self.build_adder(code=incumbent_code)               # v0.1.0 slow
        self.factory.run_tests("adder", "0.1.0", timeout=20)
        self.factory.activate("adder", "0.1.0", approved=True)
        self.build_adder(code=candidate_code)               # v0.1.1 fast
        self.factory.run_tests("adder", "0.1.1", timeout=20)

    def test_benchmark_records_score_and_cases(self):
        self.build_adder()
        bench = self.factory.benchmark_skill(
            "adder", self.CASES + [{"name": "wrong", "function": "add",
                                   "args": [1, 1], "expected": 3}],
            timeout=20)
        self.assertEqual(bench["total"], 2)
        self.assertEqual(bench["passed_count"], 1)
        self.assertEqual(bench["accuracy"], 0.5)
        self.assertFalse(bench["passed"])  # one case failed, honestly
        stored = self.factory.get_manifest("adder")["benchmark"]
        self.assertEqual(stored["score"], bench["score"])

    def test_benchmark_rejects_empty_cases(self):
        self.build_adder()
        with self.assertRaises(SkillFactoryError):
            self.factory.benchmark_skill("adder", [])

    def test_compare_replaces_only_when_better_and_approved(self):
        self.make_two_versions()
        # No approval yet: recorded recommendation, nothing swapped.
        decision = self.factory.compare(
            ("adder", "0.1.1"), ("adder", "0.1.0"), cases=self.CASES,
            timeout=20)
        self.assertEqual(decision["decision"], "replace", decision)
        self.assertFalse(decision["replaced"])
        self.assertTrue(decision["pending_approval"])
        self.assertEqual(self.factory.active_version("adder"), "0.1.0")
        # Approved: swap happens, incumbent backed up first.
        decision = self.factory.compare(
            "adder@0.1.1", "adder@0.1.0", approved=True)
        self.assertTrue(decision["replaced"], decision)
        self.assertEqual(self.factory.active_version("adder"), "0.1.1")
        self.assertTrue(Path(decision["backup"]).is_dir())
        described = self.factory.describe("adder")
        self.assertEqual(len(described["decisions"]), 2)
        self.assertTrue(described["backups"])

    def test_compare_keeps_incumbent_when_not_better(self):
        # Candidate is the slow one this time.
        self.make_two_versions(candidate_code=SLOW_CODE,
                               incumbent_code=GOOD_CODE)
        decision = self.factory.compare(
            ("adder", "0.1.1"), ("adder", "0.1.0"), cases=self.CASES,
            approved=True, timeout=20)
        self.assertEqual(decision["decision"], "keep_incumbent")
        self.assertFalse(decision["replaced"])
        self.assertEqual(self.factory.active_version("adder"), "0.1.0")

    def test_compare_keeps_incumbent_without_tests_or_benchmark(self):
        self.build_adder(code=SLOW_CODE)
        self.build_adder()  # candidate: no tests, no benchmark
        decision = self.factory.compare(("adder", "0.1.1"),
                                        ("adder", "0.1.0"),
                                        approved=True)
        self.assertEqual(decision["decision"], "keep_incumbent")
        self.assertIn("passing test", decision["reason"])


class TestVersioningBackupRollback(FactoryCase):
    def test_registry_records_versions_deps_origin(self):
        self.build_adder(design=DESIGN, allowed_permissions=["compute"])
        registry = json.loads(
            (self.root / "registry.json").read_text(encoding="utf-8"))
        entry = registry["skills"]["adder"]
        self.assertEqual(entry["versions"], ["0.1.0"])
        self.assertEqual(entry["origin"], "eve-built")
        self.assertIn("dependencies", entry)
        self.assertEqual(
            entry["version_details"]["0.1.0"]["origin"], "eve-built")

    def test_rollback_restores_files_from_backup(self):
        self.build_adder()
        self.factory.run_tests("adder", "0.1.0", timeout=20)
        self.factory.activate("adder", "0.1.0", approved=True)
        self.build_adder(code=GOOD_CODE + "\n# v2\n")
        self.factory.run_tests("adder", "0.1.1", timeout=20)
        outcome = self.factory.activate("adder", "0.1.1", approved=True)
        self.assertTrue(Path(outcome["backup"]).is_dir())
        # Tamper with the old version's files after the replace.
        old_skill = (self.root / "skills" / "adder" / "v0.1.0"
                     / "skill.py")
        old_skill.write_text("def add(a, b):\n    return 999\n",
                             encoding="utf-8")
        rolled = self.factory.rollback("adder", approved=True)
        self.assertEqual(rolled["active"], "0.1.0")
        self.assertTrue(rolled["restored_files"])
        self.assertEqual(old_skill.read_text(encoding="utf-8"), GOOD_CODE)

    def test_manual_backup_and_describe(self):
        self.build_adder()
        record = self.factory.backup_skill("adder")
        self.assertTrue((Path(record["path"]) / "skill.py").is_file())
        self.assertTrue((Path(record["path"]) / "backup.json").is_file())
        described = self.factory.describe("adder")
        self.assertEqual(described["origin"], "eve-built")
        self.assertEqual(len(described["backups"]), 1)

    def test_corrupt_backup_refuses_restore(self):
        self.build_adder()
        self.factory.run_tests("adder", "0.1.0", timeout=20)
        self.factory.activate("adder", "0.1.0", approved=True)
        self.build_adder(code=GOOD_CODE + "\n# v2\n")
        self.factory.run_tests("adder", "0.1.1", timeout=20)
        outcome = self.factory.activate("adder", "0.1.1", approved=True)
        (Path(outcome["backup"]) / "skill.py").write_text(
            "corrupted", encoding="utf-8")
        with self.assertRaises(SkillFactoryError):
            self.factory.rollback("adder", approved=True)
        self.assertEqual(self.factory.active_version("adder"), "0.1.1")


if __name__ == "__main__":
    unittest.main()
