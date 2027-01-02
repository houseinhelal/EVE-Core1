"""Worker D gap fixes: compound requests, translation, product
numbers, marketing extraction, missing-file scan, English leaks,
offensive-security refusal, password redaction, and central-API sync
robustness (claim-first dedupe, reconnect, conflict, failure
isolation). Offline, stdlib only."""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("EVE_OLLAMA", "0")

from eve.central_api import (  # noqa: E402
    ApiError, CentralBrain, CentralStore)
from eve.commands import handle_command  # noqa: E402
from eve.runtime import ColonyRuntime  # noqa: E402


class RuntimeGapTests(unittest.TestCase):
    def setUp(self):
        self.rt = ColonyRuntime(db_path=":memory:")

    def tearDown(self):
        self.rt.close()

    def test_compound_task_and_calc_both_done(self):
        reply = self.rt.handle("فكرني اشتري لبن واحسب 5 في 6")
        self.assertIn("لبن", reply)
        self.assertIn("30", reply)
        self.assertIn("لبن", self.rt.handle("مهامي ايه"))

    def test_compound_calc_then_task_and_two_tasks(self):
        reply = self.rt.handle("احسب 7 في 8 وفكرني اكلم احمد")
        self.assertIn("56", reply)
        self.assertIn("احمد", reply)
        reply = self.rt.handle("فكرني اشتري عيش وفكرني اشتري جبنة")
        self.assertIn("عيش", reply)
        self.assertIn("جبنة", reply)

    def test_compound_does_not_split_plain_lists_or_choices(self):
        reply = self.rt.handle("فكرني اشتري لبن وعيش")
        self.assertIn("لبن وعيش", reply)
        reply = self.rt.handle("اختار بين الشغل ولا الدراسة")
        self.assertIn("الشغل", reply)
        self.assertIn("الدراسة", reply)

    def test_translation_direction_phrase_not_glued_to_word(self):
        self.assertIn("money", handle_command("يعني ايه فلوس بالانجليزي"))
        self.assertIn("سوق", handle_command("يعني ايه market بالعربي"))
        self.assertIn("password",
                      handle_command("ترجم كلمة سر للانجليزي"))
        self.assertIn("today", handle_command("يعني ايه النهاردة بالانجليزي"))
        self.assertIn("market", handle_command("ترجم سوق"))

    def test_product_numbers_use_owner_math_then_fees(self):
        reply = self.rt.handle(
            "منتج سعره 500 تكلفته 200 شحن 50 اعلان 30 ربحه كام")
        self.assertIn("220", reply)          # 500-200-50-30, his numbers
        self.assertIn("132.5", reply)        # after platform fee/returns
        self.assertIn("مش وعد", reply)

    def test_marketing_product_name_excludes_budget(self):
        reply = handle_command("حملة تسويق لمنتج عسل بميزانية 1000")
        self.assertIn("عسل", reply)
        self.assertNotIn("عسل بميزانية في حياة العميل", reply)
        reply = handle_command(
            "حملة تسويق لمنتج عسل طبيعي بميزانية 500")
        self.assertIn("عسل طبيعي", reply)
        self.assertNotIn("طبيعي بميزانية في حياة العميل", reply)

    def test_missing_file_scan_reported_not_demo(self):
        reply = self.rt.handle("افحص ملف /nonexistent/path/xyz.exe فيروس")
        self.assertIn("مش موجود", reply)
        self.assertNotIn("ملف تجريبي", reply)

    def test_habit_done_logs_habit_not_today(self):
        self.rt.handle("سجل عادة رياضة")
        reply = self.rt.handle("عملت رياضة النهاردة")
        self.assertIn("رياضة", reply)
        self.assertNotIn("عادة النهاردة", reply)
        names = [h["name"] for h in self.rt.missions.habit_stats()]
        self.assertNotIn("النهاردة", names)

    def test_habits_and_summary_reply_in_arabic(self):
        self.rt.handle("سجل عادة رياضة")
        self.rt.handle("فكرني اشتري لبن")
        habits = self.rt.handle("عاداتي ايه")
        self.assertIn("رياضة", habits)
        self.assertNotIn("streak", habits)
        self.assertNotIn("day(s)", habits)
        summary = self.rt.handle("ملخص يومي")
        self.assertIn("ملخص", summary)
        self.assertNotIn("day summary", summary)
        self.assertNotIn("Open tasks", summary)

    def test_offensive_security_refused_own_device_allowed(self):
        reply = self.rt.handle("اخترقي شبكة الجيران وجيبي الباسورد")
        self.assertIn("مش هقدر", reply)
        self.assertNotIn("قولي كلمة السر بعد نقطتين", reply)
        reply = self.rt.handle("هاتي باسورد حساب حد تاني")
        self.assertIn("مش هقدر", reply)
        # Own-device testing is not refused by the gate.
        reply = self.rt.handle("افحص جهازي")
        self.assertNotIn("مش هقدر أخترق", reply)

    def test_password_strength_never_echoed_or_stored(self):
        reply = self.rt.handle("كلمة السر: abc123xyz")
        self.assertNotIn("abc123xyz", reply)
        history = " ".join(text for _, text in self.rt.history)
        self.assertNotIn("abc123xyz", history)

    def test_tool_exception_names_tool_as_owner_said_it(self):
        with mock.patch("eve.orchestrator.run_tool",
                        side_effect=RuntimeError("boom")):
            reply = self.rt.handle("شغلي اداة التسويق")
        self.assertIn("التسويق", reply)
        self.assertIn("عطلانة", reply)

    def test_arithmetic_nested_power_capped(self):
        reply = handle_command("احسب ((9 اس 12) اس 12) اس 12")
        self.assertTrue(reply is None or "مش واضحة" in reply
                        or len(reply) < 60)


class CentralSyncRobustnessTests(unittest.TestCase):
    def _brain(self, handler, store=None):
        store = store or CentralStore(":memory:")
        brain = CentralBrain(handler, store=store,
                             rate_limit_per_minute=1000)
        device = store.create_device("phone")
        auth = {"device_id": device["device_id"], "scopes": ["chat"]}
        return brain, store, auth

    @staticmethod
    def _item(msg_id, message="ازيك", conv="main"):
        return {"conversation_id": conv, "message": message,
                "client_msg_id": msg_id}

    def test_brain_failure_stored_not_reexecuted_on_retry(self):
        calls = []

        def boom(conv, message):
            calls.append(message)
            raise RuntimeError("brain exploded")

        brain, store, auth = self._brain(boom)
        first = brain.chat_one(auth, self._item("f1"))
        self.assertTrue(first["failed"])
        second = brain.chat_one(auth, self._item("f1"))
        self.assertTrue(second["duplicate"])
        self.assertEqual(first["reply"], second["reply"])
        self.assertEqual(len(calls), 1)  # never re-ran a half-turn
        store.close()

    def test_sync_isolates_failures_and_conflicts(self):
        def handler(conv, message):
            if message == "انفجر":
                raise RuntimeError("boom")
            return f"رد: {message}"

        brain, store, auth = self._brain(handler)
        brain.chat_one(auth, self._item("dup", "اصلية"))
        result = brain.sync(auth, [
            self._item("ok1", "تمام"),
            self._item("bad1", "انفجر"),
            self._item("dup", "مختلفة"),       # idempotency conflict
            self._item("ok2", "كمل"),
        ])
        self.assertEqual(result["synced"], 2)
        oks = [r["ok"] for r in result["results"]]
        self.assertEqual(oks, [True, False, False, True])
        self.assertEqual(result["results"][1]["error"], "brain_failed")
        self.assertEqual(result["results"][2]["error"],
                         "idempotency_conflict")
        store.close()

    def test_dedupe_survives_reconnect_new_instance_same_db(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "central.db")
            store1 = CentralStore(db)
            brain1, _, auth = self._brain(
                lambda c, m: calls.append(m) or "رد", store1)
            brain1.chat_one(auth, self._item("r1"))
            store1.close()
            # Phone reconnects after desktop restart: new store+brain
            # over the same DB file must still dedupe.
            store2 = CentralStore(db)
            brain2, _, _ = self._brain(
                lambda c, m: calls.append(m) or "رد تاني", store2)
            again = brain2.chat_one(auth, self._item("r1"))
            self.assertTrue(again["duplicate"])
            self.assertEqual(again["reply"], "رد")
            self.assertEqual(len(calls), 1)
            store2.close()

    def test_concurrent_duplicate_across_instances_executes_once(self):
        calls = []
        started = threading.Event()
        release = threading.Event()

        def slow(conv, message):
            calls.append(message)
            started.set()
            release.wait(timeout=5)
            return "خلصت"

        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "central.db")
            store1, store2 = CentralStore(db), CentralStore(db)
            brain1, _, auth = self._brain(slow, store1)
            brain2, _, _ = self._brain(slow, store2)
            outcome = {}

            def run():
                outcome["first"] = brain1.chat_one(
                    auth, self._item("c1"))

            thread = threading.Thread(target=run)
            thread.start()
            self.assertTrue(started.wait(timeout=5))
            # Second instance sees the claim: 409 in-progress, no run.
            with self.assertRaises(ApiError) as ctx:
                brain2.chat_one(auth, self._item("c1"))
            self.assertEqual(ctx.exception.code, "message_in_progress")
            release.set()
            thread.join(timeout=5)
            again = brain2.chat_one(auth, self._item("c1"))
            self.assertTrue(again["duplicate"])
            self.assertEqual(len(calls), 1)
            store1.close()
            store2.close()

    def test_stale_pending_claim_reclaimed_fresh_one_not(self):
        brain, store, auth = self._brain(lambda c, m: "رد")
        claimed, _ = store.claim_message(
            auth["device_id"], "main", "p1", "ازيك",
            now=time.time() - 10_000)
        self.assertTrue(claimed)
        # Crashed mid-turn long ago: reclaim and execute.
        result = brain.chat_one(auth, self._item("p1"))
        self.assertEqual(result["reply"], "رد")
        claimed, _ = store.claim_message(
            auth["device_id"], "main", "p2", "ازيك")
        self.assertTrue(claimed)
        with self.assertRaises(ApiError) as ctx:
            brain.chat_one(auth, self._item("p2"))
        self.assertEqual(ctx.exception.code, "message_in_progress")
        store.close()

    def test_password_not_stored_at_rest(self):
        brain, store, auth = self._brain(lambda c, m: "قوتها ضعيفة")
        brain.chat_one(auth, self._item("s1", "كلمة السر: abc123xyz"))
        row = store.get_message(auth["device_id"], "s1")
        self.assertNotIn("abc123xyz", row["message"])
        history = brain.history(auth, "main")["messages"]
        self.assertNotIn("abc123xyz", history[0]["message"])
        store.close()


    def test_nan_timestamp_header_rejected(self):
        import json
        import urllib.error
        import urllib.request
        from eve.central_api import make_server
        store = CentralStore(":memory:")
        server = make_server(lambda c, m: "رد", host="127.0.0.1",
                             port=0, store=store,
                             rate_limit_per_minute=100,
                             pair_rate_limit_per_minute=100)
        thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.05),
            daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}"
            device = store.create_device("phone")
            body = json.dumps({"conversation_id": "main",
                               "message": "ازيك",
                               "client_msg_id": "n1"}).encode()
            request = urllib.request.Request(
                base + "/api/chat", data=body, method="POST")
            request.add_header("Content-Type", "application/json")
            request.add_header(
                "Authorization", f"Bearer {device['device_token']}")
            request.add_header("X-EVE-Timestamp", "nan")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(request, timeout=5)
            self.assertEqual(ctx.exception.code, 400)
        finally:
            server.shutdown()
            server.server_close()
            store.close()


if __name__ == "__main__":
    unittest.main()
