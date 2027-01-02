"""Model provider layer tests.

IMPORTANT: the HTTP server below is a FAKE Ollama (mock) returning
canned text labeled MOCK. It verifies EVE's provider plumbing —
discovery, RAM-aware selection, retry, timeout, embeddings, honest
offline fallback — and proves nothing about real model intelligence.
No real Ollama, no network beyond 127.0.0.1, no model download.
"""

import io
import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from eve.model_provider import (
    GIB,
    PREFERRED_MODELS,
    PROBE_TTL_NEGATIVE_S,
    PROBE_TTL_POSITIVE_S,
    DeviceProfile,
    ExternalProvider,
    OfflineProvider,
    OllamaProvider,
    ProviderError,
    budget_for_ram,
    detect_device,
    model_fits,
    normalize_messages,
    parse_meminfo,
    select_model,
    describe_models,
    target_params_for_ram,
)
from eve.model_router import ModelRouter

MOCK_TEXT = "MOCK-رد تجريبي من خادم وهمي، مش ذكاء حقيقي"
TAGS_8GB = {"models": [
    {"name": "llama3.1:8b", "size": 4_700_000_000},
    {"name": "qwen2.5:1.5b", "size": 986_000_000},
    {"name": "qwen2.5:3b", "size": 1_900_000_000},
    {"name": "nomic-embed-text", "size": 274_000_000},
]}


class FakeOllama:
    """Canned-response fake Ollama on an ephemeral localhost port."""

    def __init__(self, tags=None, chat_failures=0, chat_delay=0.0,
                 embed_404=False):
        self.tags = TAGS_8GB if tags is None else tags
        self.chat_failures = chat_failures
        self.chat_delay = chat_delay
        self.embed_404 = embed_404
        self.requests = []  # (path, payload)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code, payload):
                body = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                outer.requests.append((self.path, None))
                if self.path == "/api/tags":
                    self._send(200, outer.tags)
                else:
                    self._send(404, {"error": "mock: unknown"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append((self.path, payload))
                if self.path == "/api/chat":
                    if outer.chat_delay:
                        time.sleep(outer.chat_delay)
                    if outer.chat_failures > 0:
                        outer.chat_failures -= 1
                        self._send(500, {"error": "mock failure"})
                        return
                    self._send(200, {
                        "message": {"role": "assistant",
                                    "content": MOCK_TEXT},
                        "prompt_eval_count": 11, "eval_count": 7})
                elif self.path == "/api/embed":
                    if outer.embed_404:
                        self._send(404, {"error": "mock: old ollama"})
                    else:
                        self._send(200, {"embeddings": [
                            [0.1, 0.2, 0.3]] * len(payload["input"])})
                elif self.path == "/api/embeddings":
                    self._send(200, {"embedding": [0.4, 0.5]})
                else:
                    self._send(404, {"error": "mock: unknown"})

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass  # client timeout test breaks the pipe on purpose

        self.server = Server(("127.0.0.1", 0), Handler)
        self.host = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    def paths(self):
        return [path for path, _ in self.requests]


def provider_for(fake, ram_gb=8, **kwargs):
    kwargs.setdefault("sleep_fn", lambda _s: None)
    return OllamaProvider(host=fake.host, ram_bytes=int(ram_gb * GIB),
                          **kwargs)


class DeviceAndSizingTests(unittest.TestCase):
    def test_parse_meminfo(self):
        total, available = parse_meminfo(
            "MemTotal:       8192000 kB\nMemAvailable:   4096000 kB\n")
        self.assertEqual(total, 8192000 * 1024)
        self.assertEqual(available, 4096000 * 1024)

    def test_detect_device_explicit_and_real(self):
        profile = detect_device(ram_bytes=8 * GIB)
        self.assertEqual((profile.ram_gb, profile.ram_source),
                         (8.0, "explicit"))
        real = detect_device()  # this machine; must never raise
        self.assertGreater(real.total_ram_bytes, 0)
        self.assertTrue(real.cpu_count)
        self.assertIn(real.ram_source,
                      {"/proc/meminfo", "windows", "sysconf",
                       "assumed-8gb", "env"})

    def test_8gb_budget_and_target(self):
        self.assertEqual(budget_for_ram(8 * GIB), 3_800_000_000)
        self.assertEqual(target_params_for_ram(8 * GIB), 3.0)
        self.assertGreater(budget_for_ram(16 * GIB),
                           budget_for_ram(8 * GIB))

    def test_model_fits_8gb_gate_unchanged(self):
        self.assertFalse(model_fits("llama3.1:8b")[0])
        self.assertIn("8 جيجا", model_fits("llama3.1:8b")[1])
        self.assertFalse(model_fits("big:3b", 9_000_000_000)[0])
        self.assertTrue(model_fits("qwen2.5:3b", 1_900_000_000)[0])
        # Unknown size and unknown params: refuse to run blind.
        self.assertFalse(model_fits("mystery")[0])
        # Same 8B model fits a genuinely bigger machine.
        self.assertTrue(model_fits("llama3.1:8b", 4_700_000_000,
                                   ram_bytes=16 * GIB)[0])

    def test_selection_prefers_3b_on_8gb_rejects_oversized(self):
        models = describe_models(TAGS_8GB["models"], 8 * GIB)
        name, _ = select_model(models, 8 * GIB)
        self.assertEqual(name, "qwen2.5:3b")  # ~3B over 1.5B; 8B out
        rejected = {m["name"] for m in models if not m["fits"]}
        self.assertEqual(rejected, {"llama3.1:8b"})
        only_big = describe_models(
            [{"name": "llama3.1:8b", "size": 4_700_000_000}], 8 * GIB)
        name, reason = select_model(only_big, 8 * GIB)
        self.assertIsNone(name)
        self.assertIn("8 جيجا", reason)


class FakeServerProviderTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"EVE_OLLAMA": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("EVE_OLLAMA_MODEL", None)

    def test_discovery_health_and_chat_with_context(self):
        with FakeOllama() as fake:
            provider = provider_for(fake)
            health = provider.health()
            self.assertTrue(health["ok"])
            self.assertEqual(health["model"], "qwen2.5:3b")
            self.assertEqual(health["embedding_model"],
                             "nomic-embed-text")
            self.assertEqual([r["name"] for r in health["rejected"]],
                             ["llama3.1:8b"])
            self.assertEqual(health["device"]["ram_gb"], 8.0)
            result = provider.chat([
                {"role": "system", "content": "انت EVE"},
                {"role": "user", "content": "ازيك"},
                {"role": "assistant", "content": "تمام"},
                {"role": "user", "content": "فاكر كلامنا؟"}])
            self.assertEqual(result["text"], MOCK_TEXT)
            self.assertEqual(result["usage"]["output_tokens"], 7)
            chat_payload = next(p for path, p in fake.requests
                                if path == "/api/chat")
            self.assertEqual(chat_payload["model"], "qwen2.5:3b")
            self.assertEqual(len(chat_payload["messages"]), 4)
            self.assertEqual(chat_payload["messages"][0]["role"],
                             "system")
            self.assertTrue(provider.event_log)

    def test_embeddings_modern_and_legacy_fallback(self):
        with FakeOllama() as fake:
            provider = provider_for(fake)
            self.assertEqual(provider.embed("عسل"), [0.1, 0.2, 0.3])
            self.assertEqual(len(provider.embeddings(["a", "b"])), 2)
        with FakeOllama(embed_404=True) as fake:
            provider = provider_for(fake)
            self.assertEqual(provider.embed("عسل"), [0.4, 0.5])
            self.assertIn("/api/embeddings", fake.paths())

    def test_no_embedding_model_returns_none_not_fake(self):
        tags = {"models": [{"name": "qwen2.5:3b",
                            "size": 1_900_000_000}]}
        with FakeOllama(tags=tags) as fake:
            provider = provider_for(fake)
            self.assertIsNone(provider.embed("عسل"))

    def test_bounded_retry_recovers_then_gives_up(self):
        with FakeOllama(chat_failures=1) as fake:
            provider = provider_for(fake, retries=1)
            result = provider.chat([{"role": "user", "content": "x"}])
            self.assertEqual(result["attempts"], 2)
        with FakeOllama(chat_failures=99) as fake:
            provider = provider_for(fake, retries=2)
            with self.assertRaises(ProviderError):
                provider.chat([{"role": "user", "content": "x"}])
            self.assertEqual(fake.paths().count("/api/chat"), 3)

    def test_chat_timeout_is_bounded(self):
        with FakeOllama(chat_delay=1.0) as fake:
            provider = provider_for(fake, retries=0, chat_timeout=0.2)
            started = time.monotonic()
            with self.assertRaises(ProviderError):
                provider.chat([{"role": "user", "content": "x"}])
            self.assertLess(time.monotonic() - started, 2.5)  # CI-load tolerant; still < delay+retry

    def test_forced_model_missing_or_oversized_refused(self):
        with FakeOllama() as fake:
            missing = provider_for(fake, model="nope:3b")
            self.assertFalse(missing.probe()["available"])
            self.assertIn("مش متثبت", missing.probe()["reason"])
            big = provider_for(fake, model="llama3.1:8b")
            self.assertFalse(big.probe()["available"])
            self.assertIn("8 جيجا", big.probe()["reason"])

    def test_remote_host_blocked_without_explicit_opt_in(self):
        provider = OllamaProvider(host="http://192.168.1.50:11434",
                                  ram_bytes=8 * GIB)
        status = provider.probe()
        self.assertFalse(status["available"])
        self.assertIn("EVE_OLLAMA_ALLOW_REMOTE", status["reason"])

    def test_absent_ollama_frank_offline_via_router(self):
        # Port 9 (discard) on localhost: nothing listening in practice;
        # use a just-closed ephemeral port for determinism.
        with FakeOllama() as fake:
            host = fake.host
        provider = OllamaProvider(host=host, ram_bytes=8 * GIB,
                                  probe_timeout=0.3,
                                  sleep_fn=lambda _s: None)
        router = ModelRouter(providers=[provider, ExternalProvider(),
                                        OfflineProvider()])
        status = router.status()
        self.assertEqual(status["mode"], "offline")
        self.assertIn("من غير نموذج لغوي", status["frank"])
        result = router.chat([{"role": "user", "content": "ازيك"}])
        self.assertEqual(result["mode"], "offline")
        self.assertIn("من غير نموذج لغوي", result["text"])
        self.assertTrue(router.routing_log)

    def test_router_uses_provider_and_logs(self):
        with FakeOllama() as fake:
            router = ModelRouter(providers=[
                provider_for(fake), ExternalProvider(),
                OfflineProvider()])
            result = router.chat([{"role": "user", "content": "ازيك"}])
            self.assertEqual((result["mode"], result["model"]),
                             ("model", "qwen2.5:3b"))
            self.assertEqual(router.routing_log[-1]["outcome"], "ok")
            self.assertEqual(router.embed("عسل"), [0.1, 0.2, 0.3])
            self.assertEqual(router.status()["embedding_model"],
                             "nomic-embed-text")
            self.assertTrue(router.health()["ok"])


class ExternalAndOfflineTests(unittest.TestCase):
    def test_external_disabled_by_default_and_never_calls(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("EVE_EXTERNAL_MODEL", None)
            external = ExternalProvider()
        self.assertFalse(external.enabled)
        self.assertFalse(external.available()["available"])
        self.assertIn("مقفول", external.available()["reason"])
        with self.assertRaises(ProviderError):
            external.chat([{"role": "user", "content": "x"}])
        self.assertIsNone(external.embed("x"))

    def test_external_explicit_opt_in_still_unconfigured(self):
        external = ExternalProvider(enabled=True)
        status = external.available()
        self.assertFalse(status["available"])  # no key/cost approval
        self.assertIn("مش مربوط", status["reason"])
        router = ModelRouter(providers=[external, OfflineProvider()])
        self.assertEqual(router.chat(
            [{"role": "user", "content": "x"}])["mode"], "offline")
        self.assertIsNone(router.embedder())

    def test_offline_declares_itself(self):
        offline = OfflineProvider()
        self.assertTrue(offline.health()["ok"])
        result = offline.chat([{"role": "user", "content": "x"}])
        self.assertEqual(result["mode"], "offline")
        self.assertIn("من غير نموذج لغوي", result["text"])
        self.assertIsNone(offline.embed("x"))

    def test_normalize_messages_bounds_context(self):
        messages = [{"role": "system", "content": "s"}] + [
            {"role": "user", "content": f"m{i}"} for i in range(60)]
        cleaned = normalize_messages(messages)
        self.assertLessEqual(len(cleaned), 40)
        self.assertEqual(cleaned[0]["role"], "system")
        self.assertEqual(cleaned[-1]["content"], "m59")
        with self.assertRaises(ProviderError):
            normalize_messages([])
        with self.assertRaises(ProviderError):
            normalize_messages([{"role": "user", "content": "  "}])

    def test_device_profile_dict(self):
        profile = DeviceProfile(total_ram_bytes=8 * GIB, cpu_count=4)
        self.assertEqual(profile.to_dict()["ram_gb"], 8.0)


class _CountingOpener:
    """MOCK /api/tags opener counting probes; fails when tags=None."""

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


class ProbeCachePreferenceAndOptionsTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"EVE_OLLAMA": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("EVE_OLLAMA_MODEL", None)

    def test_qwen25_3b_is_first_preference_and_wins_selection(self):
        self.assertEqual(PREFERRED_MODELS[0], "qwen2.5:3b")
        models = describe_models([
            {"name": "llama3.2:3b", "size": 2_000_000_000},
            {"name": "qwen2.5:3b", "size": 1_900_000_000}], 8 * GIB)
        name, _ = select_model(models, 8 * GIB)
        self.assertEqual(name, "qwen2.5:3b")

    def test_negative_probe_cached_15s_then_reprobed(self):
        now = [1000.0]
        opener = _CountingOpener(None)
        provider = OllamaProvider(
            opener=opener, ram_bytes=8 * GIB,
            clock_fn=lambda: now[0], sleep_fn=lambda _s: None)
        first = provider.probe()
        self.assertFalse(first["available"])
        self.assertEqual(first["mode"], "offline")
        self.assertTrue(first["reason"])
        now[0] += PROBE_TTL_NEGATIVE_S - 1
        provider.probe()
        self.assertEqual(opener.calls, 1)  # still cached
        now[0] += 2  # past the 15 s negative TTL
        provider.probe()
        self.assertEqual(opener.calls, 2)

    def test_positive_probe_cached_60s_then_reprobed(self):
        now = [1000.0]
        opener = _CountingOpener({"models": [
            {"name": "qwen2.5:3b", "size": 1_900_000_000}]})
        provider = OllamaProvider(
            opener=opener, ram_bytes=8 * GIB,
            clock_fn=lambda: now[0], sleep_fn=lambda _s: None)
        status = provider.probe()
        self.assertTrue(status["available"])
        self.assertEqual(status["mode"], "model")
        self.assertIn("qwen2.5:3b", status["reason"])
        now[0] += PROBE_TTL_NEGATIVE_S + 1  # >15 s, <60 s
        provider.probe()
        self.assertEqual(opener.calls, 1)  # positive TTL is longer
        now[0] += PROBE_TTL_POSITIVE_S
        provider.probe()
        self.assertEqual(opener.calls, 2)
        provider.probe(refresh=True)
        self.assertEqual(opener.calls, 3)

    def test_chat_failure_invalidates_probe_cache(self):
        with FakeOllama(chat_failures=99) as fake:
            provider = provider_for(fake, retries=0)
            self.assertTrue(provider.probe()["available"])
            self.assertEqual(fake.paths().count("/api/tags"), 1)
            with self.assertRaises(ProviderError):
                provider.chat([{"role": "user", "content": "x"}])
            # Within the 60 s positive TTL, but the failure dropped
            # the cache, so this really re-probes.
            provider.probe()
            self.assertEqual(fake.paths().count("/api/tags"), 2)

    def test_chat_payload_keep_alive_and_options(self):
        with FakeOllama() as fake:
            provider = provider_for(fake)
            provider.chat([{"role": "user", "content": "ازيك"}])
            payload = next(p for path, p in fake.requests
                           if path == "/api/chat")
            self.assertTrue(payload["keep_alive"])
            self.assertEqual(payload["options"]["num_ctx"], 4096)
            self.assertEqual(payload["options"]["num_predict"], 500)
            self.assertIn("repeat_penalty", payload["options"])

    def test_embedding_only_is_not_a_chat_model(self):
        tags = {"models": [{"name": "nomic-embed-text",
                            "size": 274_000_000}]}
        with FakeOllama(tags=tags) as fake:
            status = provider_for(fake).probe()
            self.assertFalse(status["available"])
            self.assertEqual(status["mode"], "offline")
            self.assertIsNone(status["model"])
            self.assertEqual(status["embedding_model"],
                             "nomic-embed-text")
            self.assertTrue(status["reason"])
            forced = provider_for(fake, model="nomic-embed-text")
            self.assertFalse(forced.probe()["available"])


if __name__ == "__main__":
    unittest.main()
