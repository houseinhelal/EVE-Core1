"""Build SHA embedding + Worker-B verification contracts.

Deterministic and offline: env/file resolution is injected, the
Android contract is checked statically against the central routes,
tools-hidden is checked on the served page, and persistence uses a
temp on-disk DB across two Runtime instances (restart simulation).
Live LLM / live internet are NOT tested here (no Ollama / network in
CI); those are manual verification, reported honestly.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from eve import __version__
from eve.build_info import build_info, build_sha, version_string

SHA = "b12cf34d06ee7d627bb40eb2eca22c83207312dd"
ROOT = Path(__file__).resolve().parents[1]


class BuildInfoTests(unittest.TestCase):
    def test_env_sha_wins_and_shortens(self):
        info = build_info(env={"EVE_BUILD_SHA": SHA}, search_paths=[])
        self.assertEqual(info["version"], __version__)
        self.assertEqual(info["build_sha"], SHA)
        self.assertEqual(info["build_sha_short"], "b12cf34")
        self.assertEqual(info["build"], f"{__version__}+b12cf34")
        self.assertEqual(info["build_source"], "env:EVE_BUILD_SHA")

    def test_github_sha_fallback(self):
        self.assertEqual(
            build_sha(env={"GITHUB_SHA": SHA.upper()}, search_paths=[]),
            SHA)

    def test_build_file_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            stamp = Path(tmp) / "build_sha.txt"
            stamp.write_text(SHA + "\n", encoding="ascii")
            info = build_info(env={}, search_paths=[stamp])
        self.assertEqual(info["build_sha"], SHA)
        self.assertTrue(info["build_source"].startswith("file:"))

    def test_build_file_with_windows_bom_and_crlf(self):
        with tempfile.TemporaryDirectory() as tmp:
            stamp = Path(tmp) / "build_sha.txt"
            stamp.write_bytes(b"\xef\xbb\xbf" + SHA.encode() + b"\r\n")
            info = build_info(env={}, search_paths=[stamp])
        self.assertEqual(info["build_sha"], SHA)
        self.assertEqual(info["build"], f"{__version__}+b12cf34")

    def test_spec_bundles_stamp_and_workflow_asserts_it(self):
        # Static contract: the exe must not silently ship with
        # "build unknown" because pyinstaller ran from another cwd
        # or the stamp step produced an empty file.
        spec = (ROOT / "eve.spec").read_text(encoding="utf-8")
        self.assertIn("SPECPATH", spec)
        self.assertIn('(_stamp, "eve")', spec)
        self.assertIn('(_stamp, ".")', spec)
        self.assertIn("build_sha.txt", spec)
        workflow = (ROOT / ".github/workflows/windows.yml").read_text(
            encoding="utf-8")
        self.assertIn("git rev-parse HEAD > eve/build_sha.txt", workflow)
        self.assertIn("test -s eve/build_sha.txt", workflow)

    def test_unknown_is_honest_and_invalid_is_rejected(self):
        info = build_info(env={"EVE_BUILD_SHA": "not-a-sha!!"},
                          search_paths=[Path("/nonexistent/build_sha.txt")])
        self.assertEqual(info["build_sha"], "unknown")
        self.assertEqual(info["build"], f"{__version__} (build unknown)")
        self.assertEqual(version_string(env={}, search_paths=[]),
                         f"{__version__} (build unknown)")

    def test_status_and_ui_show_version_plus_sha(self):
        from eve.webui import launch_webui
        with mock.patch.dict(os.environ, {"EVE_BUILD_SHA": SHA}):
            server = launch_webui(db_path=":memory:", port=0,
                                  open_browser=False)
            try:
                port = server.server_address[1]
                page = urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/").read().decode()
                status = json.loads(urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/status").read())
            finally:
                server.shutdown()
        self.assertIn(f"{__version__}+b12cf34", page)
        self.assertEqual(status["build_sha"], SHA)
        self.assertEqual(status["build"], f"{__version__}+b12cf34")

    def test_central_status_shows_build(self):
        import threading
        from eve.central_api import CentralStore, make_server
        store = CentralStore(":memory:")
        with mock.patch.dict(os.environ, {"EVE_BUILD_SHA": SHA}):
            server = make_server(lambda c, m: "رد", host="127.0.0.1",
                                 port=0, store=store)
            threading.Thread(target=server.serve_forever,
                             daemon=True).start()
            try:
                port = server.server_address[1]
                payload = json.loads(urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/status").read())
            finally:
                server.shutdown()
                store.close()
        self.assertEqual(payload["build_sha"], SHA)


class WorkerBContractTests(unittest.TestCase):
    def test_internal_tools_hidden_in_main_ui(self):
        from eve.orchestrator import TOOLS
        from eve.webui import PAGE
        # Menu starts hidden, tool buttons are not server-rendered,
        # and no tool label leaks into the static main page.
        self.assertIn('id="tools-menu"', PAGE)
        self.assertRegex(PAGE, r'id="tools-menu"[^>]*\bhidden\b')
        self.assertIn('<div id="tools"></div>', PAGE)
        for label in TOOLS.values():
            self.assertNotIn(label, PAGE)
        for name in ("Zooid", "Neural Bus", "colony", "مستعمرة"):
            self.assertNotIn(name, PAGE)

    def test_android_client_matches_central_contract(self):
        html = (ROOT / "android/app/src/main/assets/index.html"
                ).read_text(encoding="utf-8")
        for marker in ("/api/pair", "/api/chat", "/api/sync",
                       "/api/history", "Authorization", "Bearer ",
                       "device_token", "client_msg_id",
                       "conversation_id"):
            self.assertIn(marker, html)
        # Thin client: no tool execution, no local model endpoint.
        self.assertNotIn("/api/tool", html)
        self.assertNotIn("11434", html)

    def test_conversation_persists_across_restart(self):
        from eve.runtime import ColonyRuntime
        from eve.webui import _history_messages
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "eve.db")
            first = ColonyRuntime(db_path=db)
            first.conversation_id = "wb-conv"
            reply = first.handle("اسمي حسين")
            self.assertTrue(reply)
            # Simulated restart: brand-new runtime over the same DB.
            second = ColonyRuntime(db_path=db)
            history = _history_messages(second, "wb-conv")
        contents = [m["content"] for m in history]
        self.assertIn("اسمي حسين", contents)
        self.assertIn(reply, contents)


if __name__ == "__main__":
    unittest.main()
