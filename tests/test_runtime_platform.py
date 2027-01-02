"""Continuous runtime + platform integration: queue, schedule,
heartbeat, crash recovery, kill switch, audit, backup/rollback;
scoped permissions, hashed tokens, revoke, OAuth-ready config,
scoped approvals, and an identity engine that never creates
accounts."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from eve.continuous_runtime import ContinuousRuntime, KillSwitchActive
from eve.platform_integration import (
    IdentityAccountEngine, PlatformIntegration, generate_pkce)


class Clock:
    def __init__(self, start=1_000_000.0):
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class RuntimeQueueTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.rt = ContinuousRuntime(":memory:", now_fn=self.clock)

    def tearDown(self):
        self.rt.close()

    def test_enqueue_run_done_with_result(self):
        self.rt.register_handler("echo", lambda p: {"got": p["x"]})
        job = self.rt.enqueue("echo", {"x": 7})
        self.assertEqual(job["status"], "pending")
        done = self.rt.run_once()
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["result"], {"got": 7})
        self.assertIsNone(self.rt.run_once())

    def test_priority_then_due_order(self):
        seen = []
        self.rt.register_handler("j", lambda p: seen.append(p["n"]))
        self.rt.enqueue("j", {"n": "low"}, priority=0)
        self.rt.enqueue("j", {"n": "high"}, priority=5)
        self.rt.run_due()
        self.assertEqual(seen, ["high", "low"])

    def test_future_job_not_due_yet(self):
        self.rt.register_handler("j", lambda p: 1)
        self.rt.enqueue("j", {}, delay_seconds=600)
        self.assertIsNone(self.rt.run_once())
        self.clock.advance(601)
        self.assertEqual(self.rt.run_once()["status"], "done")

    def test_failure_retries_with_backoff_then_fails(self):
        def boom(payload):
            raise RuntimeError("nope")
        self.rt.register_handler("boom", boom)
        self.rt.enqueue("boom", {}, max_attempts=2)
        first = self.rt.run_once()
        self.assertEqual(first["status"], "pending")  # retry queued
        self.assertIn("nope", first["last_error"])
        self.assertGreater(first["run_at"], self.clock.t)
        self.assertIsNone(self.rt.run_once())  # backoff not elapsed
        self.clock.advance(10)
        second = self.rt.run_once()
        self.assertEqual(second["status"], "failed")
        self.assertEqual(second["attempts"], 2)

    def test_missing_handler_fails_job_not_runtime(self):
        self.rt.enqueue("ghost", {}, max_attempts=1)
        self.assertEqual(self.rt.run_once()["status"], "failed")

    def test_recurring_schedule_reschedules(self):
        runs = []
        self.rt.register_handler("tick", lambda p: runs.append(1))
        job = self.rt.schedule("tick", 3600)
        self.assertEqual(self.rt.run_once()["status"], "pending")
        self.assertEqual(self.rt.get_job(job["id"])["run_at"],
                         self.clock.t + 3600)
        self.assertIsNone(self.rt.run_once())
        self.clock.advance(3600)
        self.rt.run_once()
        self.assertEqual(len(runs), 2)

    def test_validation(self):
        with self.assertRaises(ValueError):
            self.rt.enqueue("")
        with self.assertRaises(ValueError):
            self.rt.enqueue("x", {"bad": object()})
        with self.assertRaises(ValueError):
            self.rt.schedule("x", 0)
        with self.assertRaises(ValueError):
            self.rt.list_jobs(status="bogus")

    def test_cancel(self):
        job = self.rt.enqueue("j", {})
        self.assertTrue(self.rt.cancel(job["id"]))
        self.assertFalse(self.rt.cancel(job["id"]))
        self.assertIsNone(self.rt.run_once())


class RuntimeSafetyTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "runtime.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_persistence_across_restart(self):
        rt = ContinuousRuntime(self.db, now_fn=self.clock)
        rt.enqueue("later", {"a": 1})
        rt.close()
        rt2 = ContinuousRuntime(self.db, now_fn=self.clock)
        jobs = rt2.list_jobs(status="pending")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["payload"], {"a": 1})
        rt2.close()

    def test_crash_recovery_running_to_pending(self):
        rt = ContinuousRuntime(self.db, now_fn=self.clock)
        job = rt.enqueue("j", {})
        # Simulate a crash mid-job: status stuck at running.
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE jobs SET status='running' WHERE id=?",
                     (job["id"],))
        conn.commit()
        conn.close()
        rt.close()
        rt2 = ContinuousRuntime(self.db, now_fn=self.clock)
        self.assertEqual(rt2.recovered, 1)
        self.assertEqual(rt2.get_job(job["id"])["status"], "pending")
        events = [e["event"] for e in rt2.audit_log()]
        self.assertIn("crash_recovery", events)
        rt2.close()

    def test_kill_switch_stops_all_and_persists(self):
        rt = ContinuousRuntime(self.db, now_fn=self.clock)
        rt.register_handler("j", lambda p: 1)
        rt.enqueue("j", {})
        rt.enqueue("j", {})
        result = rt.kill_switch()
        self.assertEqual(result["cancelled"], 2)
        self.assertIsNone(rt.run_once())
        with self.assertRaises(KillSwitchActive):
            rt.enqueue("j", {})
        rt.close()
        # Restart does not quietly resume stopped work.
        rt2 = ContinuousRuntime(self.db, now_fn=self.clock)
        self.assertTrue(rt2.status()["kill_switch"])
        self.assertFalse(rt2.status()["alive"])
        rt2.resume()
        self.assertFalse(rt2.status()["kill_switch"])
        # Cancelled jobs stay cancelled after resume.
        self.assertEqual(rt2.status()["jobs"]["cancelled"], 2)
        rt2.register_handler("j", lambda p: 1)
        rt2.enqueue("j", {})
        self.assertEqual(rt2.run_once()["status"], "done")
        rt2.close()

    def test_kill_switch_mid_handler_discards_result(self):
        rt = ContinuousRuntime(":memory:", now_fn=self.clock)

        def handler(payload):
            rt.kill_switch()
            return {"should": "be discarded"}

        rt.register_handler("j", handler)
        rt.enqueue("j", {})
        job = rt.run_once()
        self.assertEqual(job["status"], "cancelled")
        self.assertIsNone(job["result"])
        rt.close()

    def test_heartbeat_and_alive_window(self):
        rt = ContinuousRuntime(":memory:", now_fn=self.clock,
                               heartbeat_timeout=60)
        self.assertTrue(rt.status()["alive"])
        self.clock.advance(3600)
        self.assertFalse(rt.status()["alive"])  # stale heartbeat
        rt.heartbeat()
        self.assertTrue(rt.status()["alive"])
        rt.close()

    def test_audit_log_redacts_secrets(self):
        rt = ContinuousRuntime(":memory:", now_fn=self.clock)
        rt.audit("test", {"api_token": "sekrit123",
                          "nested": {"password": "hunter2"},
                          "plain": "visible"})
        entry = rt.audit_log()[-1]
        blob = json.dumps(entry)
        self.assertNotIn("sekrit123", blob)
        self.assertNotIn("hunter2", blob)
        self.assertIn("visible", blob)
        rt.close()

    def test_backup_and_rollback(self):
        backups = str(Path(self.tmp.name) / "backups")
        rt = ContinuousRuntime(self.db, now_fn=self.clock)
        rt.register_handler("j", lambda p: 1)
        keep = rt.enqueue("j", {"keep": True})
        made = rt.backup(backups)
        self.assertIn("backup", made)
        # Work done after the backup is undone by rollback.
        extra = rt.enqueue("j", {"extra": True})
        rt.run_due()
        self.assertEqual(rt.status()["jobs"]["done"], 2)
        rolled = rt.rollback(made["backup"], backup_dir=backups)
        self.assertEqual(rolled["rolled_back_from"], made["backup"])
        self.assertIsNotNone(rolled["safety_backup"])
        self.assertEqual(rt.get_job(keep["id"])["status"], "pending")
        self.assertIsNone(rt.get_job(extra["id"]))
        events = [e["event"] for e in rt.audit_log()]
        self.assertIn("rollback", events)
        rt.close()

    def test_rollback_refuses_foreign_or_missing_backup(self):
        rt = ContinuousRuntime(self.db, now_fn=self.clock)
        self.assertIn("error", rt.rollback("/nonexistent/x.db"))
        foreign = Path(self.tmp.name) / "foreign.db"
        conn = sqlite3.connect(foreign)
        conn.execute("CREATE TABLE other (id INTEGER)")
        conn.commit()
        conn.close()
        self.assertIn("error", rt.rollback(str(foreign)))
        rt.close()

    def test_memory_runtime_backup_is_honest_error(self):
        rt = ContinuousRuntime(":memory:", now_fn=self.clock)
        self.assertIn("error", rt.backup())
        self.assertIn("error", rt.rollback("whatever.db"))
        rt.close()


class PlatformRegistryTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.pi = PlatformIntegration(now_fn=self.clock)
        self.pi.register_platform("youtube", {
            "client_id": "eve-client",
            "auth_url": "https://accounts.example.com/oauth2/auth",
            "token_url": "https://oauth2.example.com/token",
            "redirect_uri": "http://localhost:8765/callback",
            "scopes": ["read", "publish"],
        })

    def tearDown(self):
        self.pi.close()

    def test_register_account_scoped_permissions(self):
        account = self.pi.register_account(
            "youtube", "@housein", scopes=["read", "analytics"])
        self.assertTrue(
            self.pi.check_permission(account["id"], "read")["allowed"])
        denied = self.pi.check_permission(account["id"], "publish")
        self.assertFalse(denied["allowed"])
        self.assertIn("not granted", denied["reason"])
        with self.assertRaises(ValueError):
            self.pi.register_account("youtube", "@x", scopes=["root"])
        with self.assertRaises(ValueError):
            self.pi.register_account("nope", "@x")

    def test_token_hashed_never_plaintext(self):
        account = self.pi.register_account(
            "youtube", "@housein", scopes=["read"],
            token="super-secret-token-123")
        self.assertTrue(account["token_stored"])
        self.assertNotIn("super-secret", json.dumps(account))
        self.assertNotIn("super-secret",
                         json.dumps(self.pi.audit_log()))
        # Not in the database file either (in-memory: dump tables).
        rows = self.pi._conn.execute(
            "SELECT * FROM accounts").fetchall()
        self.assertNotIn("super-secret",
                         json.dumps([dict(r) for r in rows]))
        self.assertTrue(self.pi.verify_token(
            account["id"], "super-secret-token-123"))
        self.assertFalse(self.pi.verify_token(account["id"], "wrong"))

    def test_revoke_clears_token_and_scopes(self):
        account = self.pi.register_account(
            "youtube", "@housein", scopes=["read", "publish"],
            token="tok")
        result = self.pi.revoke(account["id"])
        self.assertTrue(result["revoked"])
        after = self.pi.get_account(account["id"])
        self.assertEqual(after["status"], "revoked")
        self.assertEqual(after["scopes"], [])
        self.assertFalse(after["token_stored"])
        self.assertFalse(self.pi.verify_token(account["id"], "tok"))
        self.assertFalse(
            self.pi.check_permission(account["id"], "read")["allowed"])
        self.assertFalse(self.pi.revoke(9999)["revoked"])

    def test_oauth_config_refuses_secrets_and_plain_http(self):
        with self.assertRaises(ValueError):
            self.pi.register_platform("x", {"client_secret": "shh"})
        with self.assertRaises(ValueError):
            self.pi.register_platform("x", {
                "auth_url": "http://evil.example.com/auth"})

    def test_authorization_url_prepared_locally_with_pkce(self):
        pkce = generate_pkce()
        self.assertEqual(pkce["code_challenge_method"], "S256")
        self.assertNotEqual(pkce["code_verifier"],
                            pkce["code_challenge"])
        built = self.pi.build_authorization_url(
            "youtube", code_challenge=pkce["code_challenge"])
        self.assertIn("client_id=eve-client", built["url"])
        self.assertIn("code_challenge=", built["url"])
        self.assertIn(f"state={built['state']}", built["url"])
        self.pi.register_platform("plain")
        with self.assertRaises(ValueError):
            self.pi.build_authorization_url("plain")


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.pi = PlatformIntegration(now_fn=self.clock)
        self.pi.register_platform("shop")
        self.a = self.pi.register_account("shop", "store-a",
                                          scopes=["commerce"])
        self.b = self.pi.register_account("shop", "store-b",
                                          scopes=["commerce"])

    def tearDown(self):
        self.pi.close()

    def test_approval_scoped_to_action_account_budget(self):
        approval = self.pi.grant_approval(
            "spend", self.a["id"], budget=100, currency="EGP")
        ok = self.pi.validate_approval(
            approval["id"], "spend", self.a["id"], amount=50)
        self.assertTrue(ok["ok"])
        # Wrong action, wrong account, over budget: all refused.
        self.assertFalse(self.pi.validate_approval(
            approval["id"], "publish", self.a["id"])["ok"])
        self.assertFalse(self.pi.validate_approval(
            approval["id"], "spend", self.b["id"], amount=1)["ok"])
        over = self.pi.validate_approval(
            approval["id"], "spend", self.a["id"], amount=101)
        self.assertFalse(over["ok"])
        self.assertIn("budget", over["reason"])

    def test_approval_single_use_and_expiry(self):
        approval = self.pi.grant_approval(
            "publish", self.a["id"], ttl_seconds=60)
        self.assertTrue(self.pi.validate_approval(
            approval["id"], "publish", self.a["id"],
            consume=True)["ok"])
        reused = self.pi.validate_approval(
            approval["id"], "publish", self.a["id"])
        self.assertFalse(reused["ok"])
        self.assertIn("already used", reused["reason"])

        expiring = self.pi.grant_approval(
            "publish", self.a["id"], ttl_seconds=60)
        self.clock.advance(61)
        expired = self.pi.validate_approval(
            expiring["id"], "publish", self.a["id"])
        self.assertFalse(expired["ok"])
        self.assertIn("expired", expired["reason"])

    def test_approval_for_revoked_account_refused(self):
        approval = self.pi.grant_approval("spend", self.a["id"],
                                          budget=10)
        self.pi.revoke(self.a["id"])
        self.assertFalse(self.pi.validate_approval(
            approval["id"], "spend", self.a["id"], amount=1)["ok"])


class IdentityEngineTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.pi = PlatformIntegration(now_fn=self.clock)
        self.pi.register_platform("youtube")
        self.engine = IdentityAccountEngine(self.pi)

    def tearDown(self):
        self.pi.close()

    def test_prepare_checklist_executes_nothing(self):
        plan = self.engine.prepare_account_creation(
            "youtube", "@newchannel", purpose="content")
        self.assertFalse(plan["executed"])
        self.assertTrue(plan["checklist"])
        self.assertTrue(any("2FA" in step
                            for step in plan["checklist"]))
        self.assertEqual(self.pi.list_accounts(), [])

    def test_execution_refused_without_approval_and_terms(self):
        result = self.engine.execute_account_creation(
            "youtube", "@newchannel")
        self.assertFalse(result["executed"])
        self.assertTrue(result["refused"])
        self.assertEqual(len(result["missing"]), 2)
        self.assertEqual(self.pi.list_accounts(), [])

    def test_execution_refused_even_with_approval_and_terms(self):
        existing = self.pi.register_account("youtube", "@housein")
        approval = self.pi.grant_approval(
            "create_account", existing["id"])
        result = self.engine.execute_account_creation(
            "youtube", "@newchannel", account_id=existing["id"],
            approval_id=approval["id"], terms_accepted=True)
        self.assertFalse(result["executed"])
        self.assertTrue(result["refused"])
        self.assertIn("never creates accounts", result["reason"])
        # Only the pre-existing account is registered; none created.
        self.assertEqual(len(self.pi.list_accounts()), 1)

    def test_wrong_scope_approval_does_not_unlock(self):
        existing = self.pi.register_account("youtube", "@housein")
        approval = self.pi.grant_approval("publish", existing["id"])
        result = self.engine.execute_account_creation(
            "youtube", "@newchannel", account_id=existing["id"],
            approval_id=approval["id"], terms_accepted=True)
        self.assertTrue(result["refused"])
        self.assertTrue(result["missing"])


if __name__ == "__main__":
    unittest.main()
