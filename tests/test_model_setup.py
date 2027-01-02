"""One-click model setup tests — ALL network/subprocess is MOCKED.

Nothing here downloads an installer, pulls a model, or runs a real
subprocess: opener/runner/exists/which/platform are labelled fakes.
The tests assert the approval gate (no approval = zero external
calls), official-source validation, frank sizes, Windows paths,
progress states, and the web-UI wiring.
"""

import io
import json
import os
import tempfile
import types
import threading
import unittest
import urllib.error
import urllib.request
from http.server import HTTPServer
from pathlib import Path

os.environ.setdefault("EVE_OLLAMA", "0")

from eve.model_setup import (  # noqa: E402
    DEFAULT_MODEL, OFFICIAL_INSTALLER_URL, ModelSetup, SetupError,
    setup_plan, validate_installer_url, validate_model, windows_paths,
)

FAKE_ENV = {"LOCALAPPDATA": r"C:\Users\Housein\AppData\Local",
            "USERPROFILE": r"C:\Users\Housein"}


class MockResponse(io.BytesIO):
    """MOCK HTTP response with headers, like urllib's."""

    def __init__(self, body: bytes, content_length=True):
        super().__init__(body)
        self.headers = ({"Content-Length": str(len(body))}
                        if content_length else {})

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class MockOllamaWorld:
    """MOCK of the whole outside world: installer download, Ollama
    API (tags/pull/chat), and the installer subprocess.

    ``state`` flips as the mock setup progresses, exactly like the
    real sequence: no server -> installer downloaded+run -> server
    up with no models -> model pulled -> model answers.
    """

    def __init__(self, server_up=False, model_present=False,
                 installer_body=b"MZ" + b"\x00" * 1000):
        self.server_up = server_up
        self.model_present = model_present
        self.installer_body = installer_body
        self.opener_calls = []   # (url, method-ish)
        self.runner_calls = []

    def opener(self, request, timeout=None):
        url = request.full_url
        self.opener_calls.append(url)
        if url == OFFICIAL_INSTALLER_URL:
            return MockResponse(self.installer_body)
        if url.endswith("/api/tags"):
            if not self.server_up:
                raise urllib.error.URLError("MOCK: connection refused")
            models = ([{"name": DEFAULT_MODEL, "size": 1_900_000_000}]
                      if self.model_present else [])
            return MockResponse(json.dumps({"models": models}).encode())
        if url.endswith("/api/pull"):
            self.model_present = True
            lines = b"\n".join([
                json.dumps({"status": "pulling manifest"}).encode(),
                json.dumps({"status": "downloading", "total": 100,
                            "completed": 50}).encode(),
                json.dumps({"status": "success", "total": 100,
                            "completed": 100}).encode(),
            ]) + b"\n"
            return MockResponse(lines)
        if url.endswith("/api/chat"):
            return MockResponse(json.dumps(
                {"message": {"content": "تمام"}}).encode())
        raise AssertionError(f"MOCK opener got unexpected URL {url}")

    def runner(self, argv, timeout=None, capture_output=None, text=None):
        self.runner_calls.append(list(argv))
        self.server_up = True  # mock installer starts the server

        class Result:
            returncode = 0
        return Result()


def _disk(free_gb):
    return lambda path: types.SimpleNamespace(
        total=int(100e9), used=int((100 - free_gb) * 1e9),
        free=int(free_gb * 1e9))


def make_setup(world: MockOllamaWorld, tmp: str, **kw) -> ModelSetup:
    env = dict(FAKE_ENV)
    kw.setdefault("disk_usage", _disk(50))  # ample MOCK disk
    kw.setdefault("sleep_fn", lambda _s: None)
    setup = ModelSetup(opener=world.opener, runner=world.runner,
                       exists=lambda p: False, which=lambda n: None,
                       platform="win32", env=env, **kw)
    # Redirect the download destination into the temp dir (the real
    # Windows path is asserted separately in PlanAndPathTests).
    real_download = setup.download_installer
    setup.download_installer = lambda **kwargs: real_download(
        dest=str(Path(tmp) / "OllamaSetup.exe"), **kwargs)
    return setup


class PlanAndPathTests(unittest.TestCase):
    def test_plan_is_frank_about_sizes_and_needs_approval(self):
        plan = setup_plan(env=FAKE_ENV)
        self.assertEqual(plan["model"], DEFAULT_MODEL)
        self.assertTrue(plan["approval_required"])
        self.assertAlmostEqual(plan["model_size_gb_approx"], 1.9)
        self.assertGreaterEqual(plan["total_download_gb_approx"], 2.5)
        self.assertIn("جيجا", plan["frank_text"])
        self.assertIn("توافق", plan["frank_text"])
        self.assertEqual(plan["installer_url"], OFFICIAL_INSTALLER_URL)

    def test_windows_paths(self):
        paths = windows_paths(FAKE_ENV)
        self.assertEqual(
            paths["ollama_exe"],
            r"C:\Users\Housein\AppData\Local\Programs\Ollama\ollama.exe")
        self.assertEqual(paths["models_dir"],
                         r"C:\Users\Housein\.ollama\models")
        self.assertTrue(paths["installer_path"].endswith(
            r"EVE\downloads\OllamaSetup.exe"))

    def test_only_official_installer_url_allowed(self):
        self.assertEqual(validate_installer_url(OFFICIAL_INSTALLER_URL),
                         OFFICIAL_INSTALLER_URL)
        for bad in ("http://ollama.com/download/OllamaSetup.exe",
                    "https://ollama.com.evil.example/OllamaSetup.exe",
                    "https://example.com/OllamaSetup.exe"):
            with self.assertRaises(SetupError, msg=bad):
                validate_installer_url(bad)

    def test_only_small_known_models_allowed(self):
        self.assertEqual(validate_model("qwen2.5:3b"), "qwen2.5:3b")
        for bad in ("llama3.1:70b", "qwen2.5:32b", "whatever:3b", ""):
            with self.assertRaises(SetupError, msg=bad):
                validate_model(bad)


class ApprovalGateTests(unittest.TestCase):
    def test_no_approval_means_zero_external_calls(self):
        world = MockOllamaWorld()
        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(world, tmp)
            result = setup.run(approved=False)
            self.assertEqual(result["state"], "awaiting_approval")
            self.assertFalse(result["approved"])
            self.assertIn("plan", result)
            # The whole point: nothing downloaded, nothing executed,
            # not even a probe of the local server.
            self.assertEqual(world.opener_calls, [])
            self.assertEqual(world.runner_calls, [])
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_truthy_but_not_true_is_not_approval(self):
        world = MockOllamaWorld()
        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(world, tmp)
            result = setup.run(approved="yes")  # not the explicit flag
            self.assertEqual(result["state"], "awaiting_approval")
            self.assertEqual(world.opener_calls, [])

    def test_plan_and_status_touch_nothing(self):
        world = MockOllamaWorld()
        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(world, tmp)
            setup.plan()
            setup.status()
            self.assertEqual(world.opener_calls, [])
            self.assertEqual(world.runner_calls, [])


class FullFlowMockTests(unittest.TestCase):
    def test_approved_flow_downloads_installs_pulls_verifies(self):
        world = MockOllamaWorld()
        states = []
        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(
                world, tmp,
                progress_cb=lambda snap: states.append(snap["state"]))
            result = setup.run(approved=True)
            self.assertEqual(result["state"], "done", result)
            self.assertEqual(result["percent"], 100)
            self.assertIn("verify", result)
            installer = Path(tmp) / "OllamaSetup.exe"
            self.assertTrue(installer.exists())
            self.assertEqual(installer.read_bytes()[:2], b"MZ")
            self.assertFalse(
                Path(str(installer) + ".part").exists())
        # Sequence really happened, in order, exactly once each.
        self.assertEqual(world.opener_calls.count(OFFICIAL_INSTALLER_URL), 1)
        self.assertEqual(len(world.runner_calls), 1)
        argv = world.runner_calls[0]
        self.assertIn("/VERYSILENT", argv)
        for stage in ("downloading_installer", "installing",
                      "pulling_model", "verifying", "done"):
            self.assertIn(stage, states)

    def test_already_ready_downloads_nothing(self):
        world = MockOllamaWorld(server_up=True, model_present=True)
        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(world, tmp)
            result = setup.run(approved=True)
            self.assertEqual(result["state"], "done")
            self.assertNotIn(OFFICIAL_INSTALLER_URL, world.opener_calls)
            self.assertEqual(world.runner_calls, [])

    def test_server_up_without_model_only_pulls(self):
        world = MockOllamaWorld(server_up=True, model_present=False)
        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(world, tmp)
            # exists=True path: installed already
            setup._exists = lambda p: True
            result = setup.run(approved=True)
            self.assertEqual(result["state"], "done", result)
            self.assertNotIn(OFFICIAL_INSTALLER_URL, world.opener_calls)
            self.assertEqual(world.runner_calls, [])
            self.assertTrue(any(u.endswith("/api/pull")
                                for u in world.opener_calls))

    def test_non_executable_download_is_refused_and_deleted(self):
        world = MockOllamaWorld(installer_body=b"<html>not an exe</html>")
        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(world, tmp)
            result = setup.run(approved=True)
            self.assertEqual(result["state"], "error")
            self.assertEqual(list(Path(tmp).iterdir()), [])
            self.assertEqual(world.runner_calls, [])

    def test_non_windows_install_is_frank_error(self):
        world = MockOllamaWorld()
        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(world, tmp)
            setup._platform = "linux"
            result = setup.run(approved=True)
            self.assertEqual(result["state"], "error")
            self.assertIn("ويندوز", result["stage_text"])
            self.assertEqual(world.runner_calls, [])

    def test_cancel_before_pull_stops_flow(self):
        world = MockOllamaWorld(server_up=True, model_present=False)
        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(world, tmp)
            setup._exists = lambda p: True
            setup.cancel()
            # run() clears a stale cancel at start; cancel mid-pull
            # via the progress callback instead:
            setup2 = make_setup(
                world, tmp,
                progress_cb=lambda snap: (
                    setup2.cancel()
                    if snap["state"] == "pulling_model" else None))
            setup2._exists = lambda p: True
            result = setup2.run(approved=True)
            self.assertEqual(result["state"], "cancelled")


class StartAppAndDiskPreflightTests(unittest.TestCase):
    def test_installed_but_down_starts_app_exe_and_polls(self):
        world = MockOllamaWorld(server_up=False, model_present=True)
        popen_calls = []

        def popen(argv, stdout=None, stderr=None):
            popen_calls.append(list(argv))
            world.server_up = True  # MOCK app brings the server up
            return object()

        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(world, tmp, popen=popen)
            setup._exists = lambda p: True  # ollama.exe + app.exe there
            result = setup.run(approved=True)
            self.assertEqual(result["state"], "done", result)
        self.assertEqual(len(popen_calls), 1)
        self.assertTrue(popen_calls[0][0].endswith("ollama app.exe"))
        # Nothing re-downloaded: no installer, no model pull.
        self.assertNotIn(OFFICIAL_INSTALLER_URL, world.opener_calls)
        self.assertFalse(any(u.endswith("/api/pull")
                             for u in world.opener_calls))
        self.assertEqual(world.runner_calls, [])

    def test_installed_but_down_then_pulls_missing_model(self):
        world = MockOllamaWorld(server_up=False, model_present=False)

        def popen(argv, stdout=None, stderr=None):
            world.server_up = True
            return object()

        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(world, tmp, popen=popen)
            setup._exists = lambda p: True
            result = setup.run(approved=True)
            self.assertEqual(result["state"], "done", result)
        self.assertTrue(any(u.endswith("/api/pull")
                            for u in world.opener_calls))
        self.assertNotIn(OFFICIAL_INSTALLER_URL, world.opener_calls)

    def test_app_missing_or_not_coming_up_is_frank_error(self):
        world = MockOllamaWorld(server_up=False, model_present=True)
        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(
                world, tmp,
                popen=lambda *a, **k: object(),  # never comes up
                start_timeout_s=0.05, poll_interval_s=0.01)
            setup._exists = lambda p: True
            result = setup.run(approved=True)
            self.assertEqual(result["state"], "error")
            self.assertIn("قائمة ابدأ", result["stage_text"])
        self.assertNotIn(OFFICIAL_INSTALLER_URL, world.opener_calls)

    def test_disk_preflight_blocks_before_any_download(self):
        world = MockOllamaWorld()
        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(world, tmp, disk_usage=_disk(1))
            result = setup.run(approved=True)
            self.assertEqual(result["state"], "error", result)
            self.assertIn("المساحة الفاضية", result["stage_text"])
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertNotIn(OFFICIAL_INSTALLER_URL, world.opener_calls)
        self.assertEqual(world.runner_calls, [])

    def test_disk_preflight_blocks_model_only_pull(self):
        world = MockOllamaWorld(server_up=True, model_present=False)
        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(world, tmp, disk_usage=_disk(1))
            setup._exists = lambda p: True
            result = setup.run(approved=True)
            self.assertEqual(result["state"], "error", result)
            self.assertIn("المساحة الفاضية", result["stage_text"])
        self.assertFalse(any(u.endswith("/api/pull")
                             for u in world.opener_calls))

    def test_unmeasurable_disk_does_not_block(self):
        world = MockOllamaWorld(server_up=True, model_present=False)

        def broken_disk(path):
            raise OSError("MOCK: cannot measure")

        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(world, tmp, disk_usage=broken_disk)
            setup._exists = lambda p: True
            result = setup.run(approved=True)
            self.assertEqual(result["state"], "done", result)
            self.assertIsNone(result["disk"]["free_gb"])


class WebUiWiringTests(unittest.TestCase):
    """The setup button endpoints, with a MOCK setup flow injected."""

    def _serve(self, setup):
        from eve.runtime import ColonyRuntime
        from eve.webui import make_handler
        runtime = ColonyRuntime(":memory:")
        server = HTTPServer(("127.0.0.1", 0),
                            make_handler(runtime, setup_flow=setup))
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(runtime.close)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def _post(self, url, payload):
        request = urllib.request.Request(
            url, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_page_has_setup_button_and_status_endpoint_is_safe(self):
        world = MockOllamaWorld()
        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(world, tmp)
            base = self._serve(setup)
            page = urllib.request.urlopen(base + "/", timeout=5).read(
            ).decode()
            self.assertIn("modelsetup", page)
            self.assertIn("ثبتي النموذج المحلي", page)
            status = json.loads(urllib.request.urlopen(
                base + "/api/model-setup/status", timeout=5).read())
            self.assertEqual(status["setup"]["state"], "idle")
            self.assertIn("frank_text", status["plan"])
            # Viewing the page/status downloaded nothing.
            self.assertEqual(world.opener_calls, [])
            self.assertEqual(world.runner_calls, [])

    def test_start_without_approval_is_403_and_downloads_nothing(self):
        world = MockOllamaWorld()
        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(world, tmp)
            base = self._serve(setup)
            code, payload = self._post(base + "/api/model-setup/start", {})
            self.assertEqual(code, 403)
            self.assertEqual(payload["setup"]["state"],
                             "awaiting_approval")
            self.assertEqual(world.opener_calls, [])
            self.assertEqual(world.runner_calls, [])

    def test_start_with_approval_runs_mock_flow_to_done(self):
        world = MockOllamaWorld()
        with tempfile.TemporaryDirectory() as tmp:
            setup = make_setup(world, tmp)
            base = self._serve(setup)
            code, _payload = self._post(base + "/api/model-setup/start",
                                        {"approved": True})
            self.assertEqual(code, 200)
            setup._thread.join(timeout=10)
            status = json.loads(urllib.request.urlopen(
                base + "/api/model-setup/status", timeout=5).read())
            self.assertEqual(status["setup"]["state"], "done")


if __name__ == "__main__":
    unittest.main()
