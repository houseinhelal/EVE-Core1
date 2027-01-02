"""v0.21: the brain conducts every tool."""

import io
import json
import os
import unittest
from unittest import mock

from eve import orchestrator
from eve.runtime import ColonyRuntime


class OrchestratorTests(unittest.TestCase):
    def test_all_tools_healthy(self):
        report = orchestrator.health()
        self.assertEqual(report["broken"], [])
        self.assertGreaterEqual(report["tools"], 20)

    def test_plan_is_governed(self):
        steps = orchestrator.plan("ابني متجر إلكتروني")
        self.assertTrue(any("الناقد" in step for step in steps))
        self.assertTrue(any("موافقتك" in step for step in steps))

    def test_speech_reaches_brain(self):
        rt = ColonyRuntime(":memory:")
        self.assertIn("أداة", rt.handle("ايه أدواتك؟"))
        self.assertIn("خطة محكومة", rt.handle("اعملي خطة ابني متجر"))


if __name__ == "__main__":
    unittest.main()


class _CountingTagsOpener:
    """MOCK /api/tags opener (tags=None -> connection refused)."""

    def __init__(self, tags):
        self.tags = tags
        self.calls = 0

    def __call__(self, request, timeout=None):
        self.calls += 1
        if self.tags is None:
            raise ConnectionRefusedError("MOCK: no ollama")
        body = json.dumps(self.tags).encode()

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.close()
                return False
        return Response(body)


class OllamaStatusDetectorTests(unittest.TestCase):
    """ollama_status is the single provider detector's view:
    qwen2.5:3b first, embeddings never count as chat, mode/reason
    always visible, probe TTL shared across calls."""

    def _status(self, opener):
        with mock.patch.dict(os.environ, {"EVE_OLLAMA": "1"}):
            os.environ.pop("EVE_OLLAMA_MODEL", None)
            return orchestrator.ollama_status(opener=opener)

    def test_qwen_preferred_and_mode_reason_visible(self):
        opener = _CountingTagsOpener({"models": [
            {"name": "llama3.2:3b", "size": 2_000_000_000},
            {"name": "qwen2.5:3b", "size": 1_900_000_000},
            {"name": "nomic-embed-text", "size": 274_000_000}]})
        status = self._status(opener)
        self.assertTrue(status["available"])
        self.assertEqual(status["model"], "qwen2.5:3b")
        self.assertEqual(status["mode"], "model")
        self.assertTrue(status["reason"])
        self.assertEqual(status["embedding_model"], "nomic-embed-text")
        self.assertNotIn("nomic-embed-text", status["models"])

    def test_embedding_only_reports_offline(self):
        opener = _CountingTagsOpener({"models": [
            {"name": "nomic-embed-text", "size": 274_000_000}]})
        status = self._status(opener)
        self.assertFalse(status["available"])
        self.assertIsNone(status["model"])
        self.assertEqual(status["mode"], "offline")
        self.assertTrue(status["reason"])
        self.assertEqual(status["models"], [])

    def test_absent_reports_offline_with_reason(self):
        status = self._status(_CountingTagsOpener(None))
        self.assertFalse(status["available"])
        self.assertEqual(status["mode"], "offline")
        self.assertTrue(status["reason"])

    def test_probe_ttl_shared_across_calls(self):
        opener = _CountingTagsOpener({"models": [
            {"name": "qwen2.5:3b", "size": 1_900_000_000}]})
        self._status(opener)
        self._status(opener)
        self.assertEqual(opener.calls, 1)  # cached positive probe
        down = _CountingTagsOpener(None)
        self._status(down)
        self._status(down)
        self.assertEqual(down.calls, 1)  # cached negative probe
