"""Central brain API: pairing, auth, scope, limits, dedupe, sync.

Stdlib-only tests (unittest style, pytest-compatible) on an ephemeral
port with an injected fake brain that counts executions — the count is
what proves dedupe/replay protection actually prevents re-running.
"""

from __future__ import annotations

import json
import threading
import time
import unittest
import urllib.error
import urllib.request

from eve.central_api import CentralStore, make_server


class CountingBrain:
    def __init__(self):
        self.calls = []

    def __call__(self, conversation_id, message):
        self.calls.append((conversation_id, message))
        return f"رد على: {message}"


class CentralApiTest(unittest.TestCase):
    def setUp(self):
        self.brain = CountingBrain()
        self.store = CentralStore(":memory:")
        self.server = make_server(
            self.brain, host="127.0.0.1", port=0, store=self.store,
            rate_limit_per_minute=100, pair_rate_limit_per_minute=100)
        self.thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05), daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()

    # -- helpers -------------------------------------------------------
    def call(self, method, path, body=None, token=None, headers=None,
             raw=None, content_type="application/json"):
        data = raw if raw is not None else (
            json.dumps(body).encode() if body is not None else None)
        request = urllib.request.Request(self.base + path, data=data,
                                         method=method)
        if data is not None:
            request.add_header("Content-Type", content_type)
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def pair(self):
        code = self.server.brain.create_pairing_code()
        status, payload = self.call(
            "POST", "/api/pair",
            {"code": code, "device_name": "موبايل حسين"})
        self.assertEqual(status, 200, payload)
        return payload["device_token"]

    def chat(self, token, message="ازيك", msg_id="m1", conv="main"):
        return self.call("POST", "/api/chat", token=token, body={
            "conversation_id": conv, "message": message,
            "client_msg_id": msg_id})

    # -- pairing ---------------------------------------------------------
    def test_pairing_flow_grants_chat_only_token(self):
        token = self.pair()
        status, payload = self.chat(token)
        self.assertEqual(status, 200)
        self.assertEqual(payload["reply"], "رد على: ازيك")
        devices = self.store.list_devices()
        self.assertEqual(devices[0]["scopes"], "chat")

    def test_pairing_code_is_single_use_and_wrong_code_rejected(self):
        code = self.server.brain.create_pairing_code()
        status, _ = self.call("POST", "/api/pair", {"code": "ZZZZ-ZZZZ"})
        self.assertEqual(status, 401)
        status, _ = self.call("POST", "/api/pair", {"code": code})
        self.assertEqual(status, 200)
        status, payload = self.call("POST", "/api/pair", {"code": code})
        self.assertEqual(status, 401)  # replayed code is dead
        self.assertEqual(payload["error"], "pairing_failed")

    def test_new_pairing_code_invalidates_old_and_expired_code_rejected(self):
        old = self.server.brain.create_pairing_code()
        self.server.brain.create_pairing_code()
        status, _ = self.call("POST", "/api/pair", {"code": old})
        self.assertEqual(status, 401)
        expired = self.store.create_pairing_code(ttl_seconds=-1)
        status, _ = self.call("POST", "/api/pair", {"code": expired})
        self.assertEqual(status, 401)

    def test_token_is_hashed_at_rest(self):
        token = self.pair()
        row = self.store._conn.execute(
            "SELECT token_hash FROM central_devices").fetchone()
        self.assertNotEqual(row["token_hash"], token)
        self.assertNotIn(token, row["token_hash"])

    # -- auth & scope ------------------------------------------------------
    def test_unauthenticated_and_bad_token_rejected(self):
        for token in (None, "not-a-real-token"):
            status, payload = self.chat(token)
            self.assertEqual(status, 401)
            self.assertEqual(payload["error"], "unauthorized")
        self.assertEqual(self.brain.calls, [])

    def test_revoked_device_loses_access(self):
        token = self.pair()
        device_id = self.store.list_devices()[0]["device_id"]
        self.assertTrue(self.store.revoke_device(device_id))
        status, _ = self.chat(token)
        self.assertEqual(status, 401)

    def test_phone_cannot_execute_pc_tools_or_request_wider_scope(self):
        token = self.pair()
        for path in ("/api/tool", "/api/exec", "/api/command"):
            status, payload = self.call(
                "POST", path, {"tool": "antivirus"}, token=token)
            self.assertEqual(status, 403, path)
            self.assertEqual(payload["error"], "scope_denied")
        code = self.server.brain.create_pairing_code()
        status, _ = self.call("POST", "/api/pair", {
            "code": code, "scopes": ["chat", "exec"]})
        self.assertEqual(status, 403)

    def test_device_without_chat_scope_is_denied(self):
        device = self.store.create_device("limited", scopes=())
        status, payload = self.chat(device["device_token"])
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"], "scope_denied")

    # -- dedupe / replay -----------------------------------------------------
    def test_same_client_msg_id_returns_same_reply_without_reexecution(self):
        token = self.pair()
        _, first = self.chat(token)
        status, second = self.chat(token)
        self.assertEqual(status, 200)
        self.assertEqual(first["reply"], second["reply"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(len(self.brain.calls), 1)

    def test_client_msg_id_reused_with_different_message_conflicts(self):
        token = self.pair()
        self.chat(token, message="ازيك", msg_id="m1")
        status, payload = self.chat(token, message="غيرها", msg_id="m1")
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "idempotency_conflict")
        self.assertEqual(len(self.brain.calls), 1)

    def test_stale_timestamp_header_rejected(self):
        token = self.pair()
        status, payload = self.call(
            "POST", "/api/chat", token=token,
            headers={"X-EVE-Timestamp": str(time.time() - 3600)},
            body={"conversation_id": "main", "message": "ازيك",
                  "client_msg_id": "old1"})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "stale_request")
        self.assertEqual(self.brain.calls, [])

    # -- sync & history --------------------------------------------------------
    def test_sync_queue_processes_in_order_and_dedupes_retry(self):
        token = self.pair()
        queued = [{"conversation_id": "main", "message": f"رسالة {i}",
                   "client_msg_id": f"q{i}"} for i in range(3)]
        status, payload = self.call("POST", "/api/sync",
                                    {"messages": queued}, token=token)
        self.assertEqual(status, 200)
        self.assertEqual(payload["synced"], 3)
        self.assertEqual([m for _, m in self.brain.calls],
                         ["رسالة 0", "رسالة 1", "رسالة 2"])
        # Phone retries the whole queue after a flaky reconnect:
        status, payload = self.call("POST", "/api/sync",
                                    {"messages": queued}, token=token)
        self.assertEqual(status, 200)
        self.assertTrue(all(r["duplicate"] for r in payload["results"]))
        self.assertEqual(len(self.brain.calls), 3)  # nothing re-ran

    def test_sync_reports_bad_items_without_losing_good_ones(self):
        token = self.pair()
        status, payload = self.call("POST", "/api/sync", token=token, body={
            "messages": [
                {"conversation_id": "main", "message": "تمام",
                 "client_msg_id": "ok1"},
                {"conversation_id": "main", "message": "",
                 "client_msg_id": "bad1"},
            ]})
        self.assertEqual(status, 200)
        self.assertEqual(payload["synced"], 1)
        self.assertFalse(payload["results"][1]["ok"])

    def test_history_is_isolated_per_device(self):
        token_a = self.pair()
        token_b = self.pair()
        self.chat(token_a, message="سر حسين", msg_id="a1")
        status, payload = self.call(
            "GET", "/api/history?conversation_id=main", token=token_b)
        self.assertEqual(status, 200)
        self.assertEqual(payload["messages"], [])  # B cannot read A
        status, payload = self.call(
            "GET", "/api/history?conversation_id=main", token=token_a)
        self.assertEqual(len(payload["messages"]), 1)
        self.assertEqual(payload["messages"][0]["message"], "سر حسين")

    def test_status_is_minimal_without_token(self):
        status, payload = self.call("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(payload["brain"], "central")
        self.assertNotIn("device_name", payload)

    # -- limits & malicious input ---------------------------------------------
    def test_oversized_body_rejected_before_parsing(self):
        token = self.pair()
        status, payload = self.call(
            "POST", "/api/chat", token=token,
            raw=b'{"message":"' + b"x" * 70_000 + b'"}')
        self.assertEqual(status, 413)
        self.assertEqual(payload["error"], "too_large")
        self.assertEqual(self.brain.calls, [])

    def test_malicious_and_malformed_input_rejected(self):
        token = self.pair()
        cases = [
            ({"conversation_id": "../../etc", "message": "x",
              "client_msg_id": "m1"}, 400),               # path traversal id
            ({"conversation_id": "main", "message": "x"}, 400),  # no dedupe id
            ({"conversation_id": "main", "message": "  ",
              "client_msg_id": "m1"}, 400),               # empty message
            ({"conversation_id": "main", "message": "x" * 9000,
              "client_msg_id": "m1"}, 400),               # message too long
            ({"conversation_id": "main", "message": 123,
              "client_msg_id": "m1"}, 400),               # wrong type
        ]
        for body, expected in cases:
            status, _ = self.call("POST", "/api/chat", body, token=token)
            self.assertEqual(status, expected, body)
        status, _ = self.call("POST", "/api/chat", token=token,
                              raw=b"not json{")
        self.assertEqual(status, 400)
        status, _ = self.call("POST", "/api/chat", token=token,
                              raw=b"{}", content_type="text/plain")
        self.assertEqual(status, 415)
        self.assertEqual(self.brain.calls, [])

    def test_sql_injection_attempt_is_stored_as_plain_text(self):
        token = self.pair()
        evil = "'; DROP TABLE central_devices; --"
        status, payload = self.chat(token, message=evil, msg_id="sqli1")
        self.assertEqual(status, 200)
        self.assertIn(evil, payload["reply"])  # echoed, never executed
        self.assertEqual(len(self.store.list_devices()), 1)  # table intact
        status, _ = self.chat(token, message="ازيك", msg_id="after")
        self.assertEqual(status, 200)

    def test_unknown_routes_and_methods_are_json_errors(self):
        status, payload = self.call("GET", "/etc/passwd")
        self.assertEqual((status, payload["error"]), (404, "not_found"))
        status, payload = self.call("DELETE", "/api/chat")
        self.assertEqual(status, 405)


class CentralApiLimitsTest(unittest.TestCase):
    """Separate servers for rate-limit and bind-policy checks."""

    def _serve(self, **kwargs):
        store = CentralStore(":memory:")
        server = make_server(CountingBrain(), host="127.0.0.1", port=0,
                             store=store, **kwargs)
        threading.Thread(target=lambda: server.serve_forever(poll_interval=0.05), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(store.close)
        return server, f"http://127.0.0.1:{server.server_address[1]}"

    def _post(self, base, path, body, token=None):
        request = urllib.request.Request(
            base + path, data=json.dumps(body).encode(), method="POST")
        request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_rate_limit_per_device(self):
        server, base = self._serve(rate_limit_per_minute=3,
                                   pair_rate_limit_per_minute=100)
        code = server.brain.create_pairing_code()
        _, paired = self._post(base, "/api/pair", {"code": code})
        token = paired["device_token"]
        statuses = [self._post(base, "/api/chat", token=token, body={
            "conversation_id": "main", "message": "ازيك",
            "client_msg_id": f"r{i}"})[0] for i in range(5)]
        self.assertEqual(statuses[:3], [200, 200, 200])
        self.assertIn(429, statuses[3:])

    def test_pairing_attempts_rate_limited(self):
        _, base = self._serve(pair_rate_limit_per_minute=3)
        statuses = [self._post(base, "/api/pair",
                               {"code": "ZZZZ-ZZZZ"})[0] for _ in range(5)]
        self.assertEqual(statuses[:3], [401, 401, 401])
        self.assertIn(429, statuses[3:])

    def test_lan_bind_requires_explicit_flag(self):
        with self.assertRaises(ValueError):
            make_server(CountingBrain(), host="0.0.0.0", port=0,
                        store=CentralStore(":memory:"))
        with self.assertRaises(ValueError):
            make_server(CountingBrain(), host="192.168.1.10", port=0,
                        store=CentralStore(":memory:"))

    def test_tls_requires_both_cert_and_key(self):
        with self.assertRaises(ValueError):
            make_server(CountingBrain(), host="127.0.0.1", port=0,
                        store=CentralStore(":memory:"),
                        certfile="only-cert.pem")


if __name__ == "__main__":
    unittest.main()
