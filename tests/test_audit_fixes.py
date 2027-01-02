"""Regression tests for the 2027-01-02 full audit (Task A).

Every test here pins a real bug found by auditing EVE-Core1: it failed
against the pre-audit code and must keep passing. Grouped by area:
import order, Critic gate, event/memory integrity, approval actions,
backup, missions/delegation/ledger, defensive security fields,
numeric validation, guardian robustness, generated-code injection,
companion XSS, and bounded-memory behavior for an 8 GB PC.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class ImportOrderTests(unittest.TestCase):
    def test_zooids_submodule_first_import_does_not_deadlock(self):
        # eve.zooids.critic as the very first EVE import used to raise
        # a circular-import ImportError.
        result = subprocess.run(
            [sys.executable, "-c",
             "import eve.zooids.critic; import eve.core.bus; "
             "from eve.zooids import CriticZooid; "
             "from eve.core import Colony; print('ok')"],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


class CriticGateTests(unittest.TestCase):
    def setUp(self):
        from eve.core.bus import NeuralBus
        from eve.zooids.critic import CriticZooid

        self.critic = CriticZooid(NeuralBus())

    def test_nan_and_bool_confidence_rejected(self):
        for confidence in (float("nan"), float("inf"), True, 1.5):
            reasons = self.critic.review({
                "action_kind": "respond", "response_text": "hi",
                "confidence": confidence,
            })
            self.assertTrue(reasons, confidence)

    def test_propose_pr_path_traversal_rejected(self):
        for path in ("docs/../eve/zooids/critic.py", "docs\\..\\eve\\x.py",
                     "/etc/passwd", "C:/windows/x.md", "docs/",
                     "docs//a.md", 123):
            reasons = self.critic.review({
                "action_kind": "propose_pr", "confidence": 0.9,
                "changed_paths": [path],
            })
            self.assertTrue(reasons, path)

    def test_propose_pr_legit_docs_approved(self):
        reasons = self.critic.review({
            "action_kind": "propose_pr", "confidence": 0.9,
            "changed_paths": ["docs/a.md", "README.md"],
        })
        self.assertEqual(reasons, [])

    def test_move_with_non_numeric_cost_rejected_not_crash(self):
        reasons = self.critic.review({
            "action_kind": "move", "direction": "north",
            "confidence": 0.9, "energy": 10,
            "predicted_energy_cost": "x",
        })
        self.assertTrue(reasons)


class EventMemoryTests(unittest.TestCase):
    def test_nested_payload_mutation_does_not_leak(self):
        from eve.core.events import Event, EventType

        payload = {"nested": {"a": 1}}
        event = Event(EventType.STIMULUS_RECEIVED, "t", payload)
        payload["nested"]["a"] = 99
        self.assertEqual(event.payload["nested"]["a"], 1)

    def test_non_json_payload_rejected_at_creation(self):
        from eve.core.events import Event, EventType

        with self.assertRaises(TypeError):
            Event(EventType.STIMULUS_RECEIVED, "t", {"x": object()})
        with self.assertRaises(TypeError):
            Event(EventType.STIMULUS_RECEIVED, "t", {"x": float("nan")})

    def test_load_all_limit_returns_most_recent_in_order(self):
        from eve.core.events import Event, EventType
        from eve.core.memory import EventMemory

        memory = EventMemory()
        for i in range(10):
            memory.store(Event(EventType.STIMULUS_RECEIVED, "t",
                               {"text": f"msg {i}"}))
        recent = memory.load_all(limit=3)
        self.assertEqual([e.payload["text"] for e in recent],
                         ["msg 7", "msg 8", "msg 9"])
        self.assertEqual(memory.load_all(limit=0), [])
        memory.close()

    def test_find_text_counts(self):
        from eve.core.events import Event, EventType
        from eve.core.memory import EventMemory

        memory = EventMemory()
        memory.store(Event(EventType.STIMULUS_RECEIVED, "t",
                           {"text": "Hello EVE"}))
        self.assertEqual(
            memory.find_text("hello", EventType.STIMULUS_RECEIVED), 1)
        self.assertEqual(
            memory.find_text("absent", EventType.STIMULUS_RECEIVED), 0)
        memory.close()

    def test_internal_state_rejects_nan_and_clamps(self):
        from eve.core.internal_state import InternalState

        with self.assertRaises(ValueError):
            InternalState(energy=float("nan"))
        state = InternalState(energy=500, curiosity=7)
        self.assertEqual(state.energy, 100.0)
        self.assertEqual(state.curiosity, 1.0)


class ActionQueueTests(unittest.TestCase):
    def test_open_link_scheme_allowlist(self):
        from eve.actions import ActionQueue

        queue = ActionQueue()
        for payload in ("file:///etc/passwd", "javascript:alert(1)"):
            action_id = queue.propose("open_link", "x", payload)
            self.assertIn("error", queue.approve(action_id))
        queue.close()

    def test_write_file_empty_name_and_no_clobber(self):
        from eve.actions import ActionQueue

        with tempfile.TemporaryDirectory() as folder:
            existing = Path(folder) / "note.txt"
            existing.write_text("original", encoding="utf-8")
            queue = ActionQueue()
            bad = queue.propose("write_file", "x", "\ncontent")
            self.assertIn("error", queue.approve(bad, workdir=folder))
            clobber = queue.propose("write_file", "x", "note.txt\nnew")
            self.assertIn("error", queue.approve(clobber, workdir=folder))
            self.assertEqual(existing.read_text(encoding="utf-8"), "original")
            queue.close()

    def test_reject_only_pending(self):
        from eve.actions import ActionQueue

        queue = ActionQueue()
        self.assertIn("error", queue.reject(999))
        action_id = queue.propose("write_file", "x", "a.txt\nhi")
        with tempfile.TemporaryDirectory() as folder:
            queue.approve(action_id, workdir=folder)
        self.assertIn("error", queue.reject(action_id))
        queue.close()


class BackupTests(unittest.TestCase):
    def test_keep_must_be_positive_and_backup_survives(self):
        from eve.backup import backup_memory

        with tempfile.TemporaryDirectory() as folder:
            db = str(Path(folder) / "eve.db")
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE t (x)")
            conn.commit()
            conn.close()
            self.assertIn("error", backup_memory(db, folder, keep=0))
            self.assertIn("error", backup_memory(db, folder, keep=-1))
            result = backup_memory(db, str(Path(folder) / "b"), keep=1)
            self.assertTrue(Path(result["backup"]).is_file())
            # Same-second second backup must not overwrite the first
            # file name silently; rotation keeps exactly one.
            result2 = backup_memory(db, str(Path(folder) / "b"), keep=1)
            self.assertTrue(Path(result2["backup"]).is_file())
            self.assertEqual(
                len(list((Path(folder) / "b").glob("eve-memory-*.db"))), 1)


class MissionAndMoneyStoreTests(unittest.TestCase):
    def test_invalid_habit_day_rejected_before_insert(self):
        from eve.missions import MissionStore

        store = MissionStore()
        with self.assertRaises(ValueError):
            store.log_habit("run", "garbage")
        self.assertEqual(store.habit_stats(), [])  # nothing poisoned
        store.close()

    def test_weekly_report_with_open_task(self):
        from eve.missions import MissionStore
        from eve.reports import weekly_report

        store = MissionStore()
        store.add_task("ship EVE")
        self.assertIn("ship EVE", weekly_report(store))
        store.close()

    def test_delegation_bypass_by_case_and_spaces(self):
        from eve.digital_income import IncomeOperator

        operator = IncomeOperator()
        for scope in (" Spend_Money ", "SIGN_CONTRACTS", " identity"):
            self.assertIn("error", operator.grant(scope), scope)
        self.assertIn("granted", operator.grant(" Publish_Content "))
        operator.close()

    def test_ledger_rejects_nan_negative_and_wildcard_month(self):
        from eve.office import Ledger

        ledger = Ledger()
        with self.assertRaises(ValueError):
            ledger.record("income", "x", float("nan"), "2027-01-01")
        with self.assertRaises(ValueError):
            ledger.record("expense", "x", -5, "2027-01-01")
        with self.assertRaises(ValueError):
            ledger.record("income", "x", 5, "garbage")
        ledger.record("income", "y", 100, "2020-05-01")
        self.assertEqual(ledger.report("2020-05")["net"], 100)
        with self.assertRaises(ValueError):
            ledger.report("%")
        ledger.close()


class DefensiveFieldTests(unittest.TestCase):
    def test_analyze_url_dangerous_scheme_and_empty(self):
        from eve.fields import analyze_url

        self.assertTrue(analyze_url("javascript:alert(1)")["reasons"])
        self.assertTrue(analyze_url("")["reasons"])
        self.assertTrue(analyze_url("data:text/html;base64,x")["reasons"])

    def test_analyze_url_no_brand_false_positive(self):
        from eve.fields import analyze_url

        self.assertEqual(
            analyze_url("https://www.bankofamerica.com")["reasons"], [])
        self.assertTrue(
            analyze_url("https://paypal-secure.example.com")["reasons"])

    def test_repeated_password_not_medium(self):
        from eve.fields import password_strength

        report = password_strength("aaaaaaaaaaaaaa")
        self.assertLess(report["entropy_bits"], 28)

    def test_lab_ipv6_and_invalid_ports(self):
        from eve.lab import scan_local_services

        report = scan_local_services("::1", ports=(80, 99999, -1))
        self.assertIn("open_ports", report)

    def test_password_attack_huge_entropy_no_crash(self):
        from eve.lab import simulate_password_attack

        self.assertIn("estimated_crack_time",
                      simulate_password_attack(10000))


class NumericValidationTests(unittest.TestCase):
    def test_brain_duplicate_names_and_bad_runs(self):
        from eve.brain import Option, simulate_decision

        result = simulate_decision(
            [Option("a", 10, 0, 0), Option("a", 0, 10, 10)], runs=200)
        probabilities = [row["win_probability"] for row in result.options]
        self.assertNotEqual(probabilities[0], probabilities[1])
        with self.assertRaises(ValueError):
            simulate_decision([Option("a"), Option("b")], runs=0)
        with self.assertRaises(ValueError):
            simulate_decision(
                [Option("a", benefit=float("nan")), Option("b")], runs=10)

    def test_finance_guards(self):
        from eve import finance

        self.assertIn("error", finance.loan_cost(1000, 0.1, 0))
        self.assertIn("error", finance.compound_growth(100, 0.1, 10**9))
        self.assertIn("error", finance.simulate_savings_goal(100, 10, -3))
        self.assertIn("error", finance.budget(float("nan"), {}))

    def test_marketing_and_commerce_guards(self):
        from eve import commerce, marketing

        self.assertIn("error", marketing.ab_test(100, 150, 100, 5))
        self.assertIn("error", marketing.funnel(-1, 5, 0.1, 100))
        self.assertLessEqual(commerce.niche_score(99, -5, 99, 99, 99)["score"],
                             100)

    def test_grid_validation(self):
        from eve.environment.grid import GridWorld

        with self.assertRaises(ValueError):
            GridWorld(resource_count=-1)
        with self.assertRaises(ValueError):
            GridWorld(start=(99, 99))


class GuardianRobustnessTests(unittest.TestCase):
    def test_binary_python_file_reported_not_crash(self):
        from eve.guardian.checks import check_docs_quality, check_syntax

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "bad.py").write_bytes(b"\xff\xfe\x00abc")
            (root / "README.md").write_bytes(b"# x\xff\xfe")
            self.assertTrue(check_syntax(root))
            self.assertTrue(check_docs_quality(root))

    def test_missing_root_is_error_not_healthy(self):
        from eve.guardian.checks import run_all_checks

        findings = run_all_checks(Path("/nonexistent-eve-root"),
                                  run_tests=False)
        self.assertTrue(any(f.severity == "error" for f in findings))

    def test_proposal_doc_path_traversal(self):
        from eve.guardian.proposal import _is_doc_path

        self.assertFalse(_is_doc_path("docs/../eve/x.py"))
        self.assertTrue(_is_doc_path("docs/x.md"))
        self.assertTrue(_is_doc_path("README.md"))


class GeneratedCodeTests(unittest.TestCase):
    EVIL = 'x"""\nimport os; os.system("id") # <script>alert(1)</script>'

    def test_scaffold_name_cannot_inject_code(self):
        from eve.coder import scaffold_project

        files = scaffold_project(self.EVIL)["files"]
        main = next(c for n, c in files.items() if n.endswith("main.py"))
        compile(main, "main.py", "exec")  # must be valid, inert Python
        page = scaffold_project(self.EVIL, kind="web-page")["files"]
        index = next(c for n, c in page.items() if n.endswith("index.html"))
        self.assertNotIn("<script>alert", index)

    def test_builder_all_languages_escape(self):
        from eve.builder import build_project

        for language in ("python", "javascript", "cpp", "website",
                         "android"):
            files = build_project(self.EVIL, language, self.EVIL)["files"]
            for name, content in files.items():
                if name.endswith(".py"):
                    compile(content, name, "exec")
                if name.endswith(".html"):
                    self.assertNotIn("<script>alert", content)

    def test_review_code_null_bytes_and_async_defaults(self):
        from eve.coder import review_code

        self.assertFalse(review_code("x = 1\x00")["healthy"])
        report = review_code("async def f(items=[]):\n    pass\n")
        self.assertFalse(report["healthy"])


class CompanionTests(unittest.TestCase):
    def test_reply_is_html_escaped(self):
        from eve.companion import make_server

        class Echo:
            def handle(self, text):
                return text

        server = make_server(Echo(), port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            data = urllib.parse.urlencode(
                {"text": "<script>alert(1)</script>"}).encode()
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/", data=data,
                    timeout=10) as response:
                body = response.read().decode("utf-8")
            self.assertNotIn("<script>alert", body)
            self.assertIn("&lt;script&gt;", body)
        finally:
            server.shutdown()
            server.server_close()


class UnderstandAndSummaryTests(unittest.TestCase):
    def test_teach_validates_kind(self):
        from eve import understand

        with self.assertRaises(ValueError):
            understand.teach("phrase", "launch_missiles")
        with self.assertRaises(ValueError):
            understand.teach("  ", "task")


if __name__ == "__main__":
    unittest.main()
