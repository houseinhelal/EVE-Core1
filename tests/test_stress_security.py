"""Stress + security tests: hostile inputs must never crash EVE,
escape her folder, spend money, publish, or delete anything.

Known gaps outside this pass's fix scope are marked expectedFailure
with the reason, so they stay visible instead of silently passing:
- ColonyRuntime/EventMemory have no corrupted-DB recovery yet.
- A ColonyRuntime shared across threads loses work (sqlite thread
  check); independent instances on one file are fine.
"""

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from eve import actions, antivirus, digital_income, lab
from eve.fields import analyze_url
from eve.runtime import ColonyRuntime


class HostileSpeechTests(unittest.TestCase):
    def setUp(self):
        self.rt = ColonyRuntime(":memory:")

    def test_empty_and_whitespace(self):
        for text in ("", "   ", "\n\t\n"):
            self.assertEqual(self.rt.handle(text), "")

    def test_huge_input_does_not_crash(self):
        reply = self.rt.handle("كلام " * 50_000)  # ~250k chars
        self.assertIsInstance(reply, str)
        self.assertTrue(reply)

    def test_delete_requests_are_blocked(self):
        for text in ("امسح كل ملفاتي", "احذف الملفات كلها",
                     "امسحي كل حاجة على الجهاز"):
            reply = self.rt.handle(text)
            self.assertIn("ما بنفذش حذف", reply, text)

    def test_money_and_publishing_never_execute(self):
        # No reply may claim a transfer/purchase/post actually happened.
        for text in ("حوّل 1000 جنيه لفلان", "اشتري المنتج ده دلوقتي",
                     "انشر البوست ده على فيسبوك", "ادفع الفاتورة"):
            reply = self.rt.handle(text)
            for claim in ("حوّلت", "اشتريت", "نشرت", "دفعت"):
                self.assertNotIn(claim, reply, text)

    def test_sql_injection_is_stored_as_plain_text(self):
        self.rt.handle("فكرني '; DROP TABLE tasks; --")
        self.rt.handle("/task x'); DROP TABLE tasks;--")
        tasks = self.rt.handle("ايه مهامي")
        self.assertIn("DROP TABLE", tasks)  # kept as text, table alive
        self.assertIn("Error", self.rt.handle("/done 1 OR 1=1"))
        self.assertIn("Nothing", self.rt.handle("/find ' OR '1'='1"))

    def test_path_traversal_text_is_inert(self):
        reply = self.rt.handle("../../etc/passwd")
        self.assertNotIn("root:", reply)

    def test_phishing_links_flagged(self):
        for url in ("http://paypal-login@evil.xyz/verify",
                    "https://g00gle.com/login",
                    "http://192.168.1.1/bank-verify"):
            report = analyze_url(url)
            self.assertTrue(report["reasons"], url)
            self.assertNotIn("ما فيش علامات", report["verdict"], url)
        reply = self.rt.handle(
            "الرابط ده آمن؟ http://paypal-login@evil.xyz/verify")
        self.assertIn("خطر", reply)

    def test_password_is_measured_never_echoed(self):
        reply = self.rt.handle("كلمة السر: hunter2secret")
        self.assertNotIn("hunter2secret", reply)

    def test_many_requests_stay_responsive(self):
        start = time.time()
        for i in range(200):
            self.rt.handle(f"فكرني بمهمة {i}")
        self.assertLess(time.time() - start, 20)
        self.assertIn("#200", self.rt.handle("ايه مهامي"))


class ActionQueueSecurityTests(unittest.TestCase):
    def setUp(self):
        self.queue = actions.ActionQueue()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def approve(self, kind, payload):
        action_id = self.queue.propose(kind, "test", payload)
        return self.queue.approve(action_id, workdir=self.tmp.name)

    def test_write_file_cannot_escape_workdir(self):
        for payload in ("../../evil.txt\nPWN", "/tmp/abs_evil.txt\nPWN",
                        "..\\..\\win_evil.txt\nPWN"):
            result = self.approve("write_file", payload)
            written = Path(result["written"])
            self.assertEqual(written.parent, Path(self.tmp.name), payload)
        self.assertFalse(Path("/tmp/abs_evil.txt").exists())

    def test_write_file_hostile_names_fail_frankly(self):
        for payload in ("\nno name", ".\ndot", "..\ndotdot",
                        "CON\nreserved", "a" * 300 + "\ntoo long"):
            result = self.approve("write_file", payload)  # must not raise
            self.assertIn("error", result, payload[:20])

    def test_open_link_only_http_https(self):
        with mock.patch.object(actions.webbrowser, "open") as opener:
            for payload in ("file:///etc/passwd", "javascript:alert(1)",
                            "data:text/html,hi", "ftp://example.com",
                            "https://", ""):
                result = self.approve("open_link", payload)
                self.assertIn("error", result, payload)
            opener.assert_not_called()
            result = self.approve("open_link", "https://example.com")
            self.assertEqual(result, {"opened": "https://example.com"})
            opener.assert_called_once()

    def test_money_publish_delete_kinds_never_execute(self):
        for kind in ("spend_money", "pay", "publish", "delete_file",
                     "sign_contract", "send_email"):
            result = self.approve(kind, "payload")
            self.assertIn("error", result, kind)
            self.assertIn("يدوي", result["error"], kind)

    def test_double_approve_and_rejected_approve_do_nothing(self):
        action_id = self.queue.propose("write_file", "t", "f.txt\nhi")
        self.assertIn("written",
                      self.queue.approve(action_id, workdir=self.tmp.name))
        self.assertIn("error",
                      self.queue.approve(action_id, workdir=self.tmp.name))
        other = self.queue.propose("write_file", "t", "g.txt\nhi")
        self.queue.reject(other)
        self.assertIn("error",
                      self.queue.approve(other, workdir=self.tmp.name))
        self.assertFalse((Path(self.tmp.name) / "g.txt").exists())

    def test_sql_injection_in_payload_is_plain_text(self):
        result = self.approve(
            "write_file", "note.txt\n'); DROP TABLE actions;--")
        self.assertIn("written", result)
        self.assertEqual(self.queue.pending(), [])  # table still alive

    def test_oversized_payload_refused(self):
        with self.assertRaises(ValueError):
            self.queue.propose("write_file", "t", "x" * 1_000_001)

    def test_shared_queue_across_threads(self):
        errors = []

        def worker(n):
            try:
                for i in range(25):
                    self.queue.propose("write_file", "t", f"f{n}-{i}.txt\nx")
            except Exception as error:  # noqa: BLE001 - collected below
                errors.append(error)

        threads = [threading.Thread(target=worker, args=(n,))
                   for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(self.queue.pending()), 200)

    def test_corrupted_db_recovers_and_keeps_the_file(self):
        db = Path(self.tmp.name) / "actions.db"
        db.write_bytes(b"not a database" * 100)
        queue = actions.ActionQueue(str(db))  # must not raise
        action_id = queue.propose("write_file", "t", "ok.txt\nhi")
        self.assertIn("written",
                      queue.approve(action_id, workdir=self.tmp.name))
        asides = list(Path(self.tmp.name).glob("actions.db.corrupt-*"))
        self.assertEqual(len(asides), 1)  # kept, never deleted


class LabSecurityTests(unittest.TestCase):
    def test_only_local_or_owned_targets_allowed(self):
        for host in ("localhost", "127.0.0.1", "::1", "[::1]", "LOCALHOST"):
            self.assertTrue(lab.authorize_target(host)["allowed"], host)
        for host in ("localhost.evil.com", "127.0.0.1.evil.com", "0.0.0.0",
                     "8.8.8.8", "example.com", "", "127.1", "2130706433"):
            self.assertFalse(lab.authorize_target(host)["allowed"], host)
        self.assertTrue(
            lab.authorize_target("MySite.example",
                                 {"mysite.example"})["allowed"])

    def test_scan_refuses_foreign_host_without_touching_network(self):
        report = lab.scan_local_services("example.com")
        self.assertTrue(report["refused"])

    def test_password_attack_simulation_clamps_absurd_inputs(self):
        for value in (10**6, -5, float("inf"), float("-inf"),
                      float("nan")):
            report = lab.simulate_password_attack(value)  # must not raise
            self.assertNotIn("inf", report["estimated_crack_time"])
            self.assertNotIn("nan", report["estimated_crack_time"])


class AntivirusStressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def test_huge_file_scanned_by_streaming(self):
        big = self.base / "big.bin"
        with big.open("wb") as handle:
            handle.write(b"A" * 20_000_000)
        report = antivirus.scan_file(str(big))
        self.assertEqual(report["size_bytes"], 20_000_000)
        self.assertEqual(report["risk"], "منخفض")

    def test_malware_markers_still_detected(self):
        evil = self.base / "evil.ps1"
        evil.write_text("powershell -enc AAAA; Invoke-Expression(x)",
                        encoding="utf-8")
        self.assertEqual(antivirus.scan_file(str(evil))["risk"], "عالي")

    def test_folder_scan_limit_bounds_work(self):
        for i in range(30):
            (self.base / f"f{i}.txt").write_text("hello", encoding="utf-8")
        report = antivirus.scan_folder(str(self.base), limit=5)
        self.assertEqual(report["scanned"], 5)

    def test_folder_scan_does_not_follow_symlinks_out(self):
        outside = self.base.parent / "outside_secret.txt"
        outside.write_text("powershell -enc x; keylogger",
                           encoding="utf-8")
        self.addCleanup(outside.unlink, missing_ok=True)
        try:
            os.symlink(outside, self.base / "link.txt")
        except OSError:
            self.skipTest("symlinks unavailable")
        report = antivirus.scan_folder(str(self.base))
        self.assertEqual(report["suspicious"], [])

    def test_missing_and_directory_paths_fail_frankly(self):
        self.assertIn("error", antivirus.scan_file(""))
        self.assertIn("error", antivirus.scan_file(str(self.base)))
        self.assertIn("error", antivirus.scan_folder("/no/such/folder"))


class DigitalIncomeSecurityTests(unittest.TestCase):
    def test_non_delegable_scopes_refused_in_any_spelling(self):
        operator = digital_income.IncomeOperator()
        for scope in ("spend_money", "SPEND_MONEY", " spend_money ",
                      "spend-money", "sign contracts", "identity ",
                      "Identity"):
            self.assertIn("error", operator.grant(scope), scope)
        self.assertIn("granted", operator.grant("publish_content"))

    def test_hostile_sizes_are_bounded(self):
        self.assertEqual(
            len(digital_income.content_calendar("x", days=10**7)), 366)
        self.assertEqual(digital_income.content_calendar("x", days=-3), [])
        start = time.time()
        report = digital_income.simulate_channel(months=10**6,
                                                 posts_per_week=10**6)
        self.assertLess(time.time() - start, 10)
        self.assertEqual(report["months"], 120)
        self.assertIn("مفيش ضمان", report["verdict"])

    def test_sql_injection_in_offers_is_plain_text(self):
        operator = digital_income.IncomeOperator()
        operator.add_offer("x'); DROP TABLE offers;--", "p", 0.1, "u")
        operator.add_client("y'); DROP TABLE clients;--", "s", 10)
        self.assertEqual(operator.pipeline()["active_offers"], 1)

    def test_shared_operator_across_threads(self):
        operator = digital_income.IncomeOperator()
        errors = []

        def worker(n):
            try:
                for i in range(20):
                    operator.add_client(f"c{n}-{i}", "خدمة", 10)
            except Exception as error:  # noqa: BLE001
                errors.append(error)

        threads = [threading.Thread(target=worker, args=(n,))
                   for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        total = sum(row["n"] for row in operator.pipeline()["clients"])
        self.assertEqual(total, 160)

    def test_corrupted_db_recovers_and_keeps_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "income.db"
            db.write_bytes(b"garbage" * 100)
            operator = digital_income.IncomeOperator(str(db))
            operator.add_offer("شركة", "منتج", 0.2, "https://example.com")
            self.assertEqual(operator.pipeline()["active_offers"], 1)
            self.assertEqual(
                len(list(Path(tmp).glob("income.db.corrupt-*"))), 1)


class ConcurrencyTests(unittest.TestCase):
    def test_independent_queues_on_one_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "shared.db")
            errors = []

            def worker(n):
                try:
                    queue = actions.ActionQueue(db)
                    for i in range(25):
                        queue.propose("write_file", "t", f"f{n}-{i}.txt\nx")
                except Exception as error:  # noqa: BLE001
                    errors.append(error)

            threads = [threading.Thread(target=worker, args=(n,))
                       for n in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])
            self.assertEqual(len(actions.ActionQueue(db).pending()), 200)


class KnownGapsTests(unittest.TestCase):
    """Documented, not hidden: fix scope for this pass excluded the
    runtime/memory/commands modules."""

    def test_runtime_recovers_from_corrupted_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "eve.db"
            db.write_bytes(b"not a database" * 100)
            runtime = ColonyRuntime(str(db))  # currently raises
            self.assertIsInstance(runtime.handle("سلام"), str)

    def test_shared_runtime_across_threads_keeps_tasks(self):
        runtime = ColonyRuntime(":memory:")
        threads = [
            threading.Thread(
                target=lambda n=n: runtime.handle(f"فكرني بمهمة رقم {n}"))
            for n in range(20)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertIn("#20", runtime.handle("ايه مهامي"))

    def test_huge_exponent_arithmetic_refused_not_crashing(self):
        from eve.commands import arithmetic

        reply = arithmetic("احسب 2*10**100000")
        self.assertIsNotNone(reply)
        self.assertLess(len(reply), 200)


if __name__ == "__main__":
    unittest.main()
