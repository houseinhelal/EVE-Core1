import json
import unittest
import urllib.request
from pathlib import Path

from eve import __version__
from eve.webui import launch_webui

ANDROID_INDEX = (Path(__file__).resolve().parents[1]
                 / "android/app/src/main/assets/index.html")


class WebUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = launch_webui(db_path=":memory:", port=0,
                                  open_browser=False)
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def _get(self, path):
        return urllib.request.urlopen(
            f"http://127.0.0.1:{self.port}{path}").read().decode()

    def _post(self, path, payload):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req).read())

    def test_page_status_and_chat(self):
        page = self._get("/")
        self.assertIn("EVE", page)
        self.assertIn("محادثة جديدة", page)
        status = json.loads(self._get("/api/status"))
        self.assertEqual(status["tools"], 21)
        reply = self._post("/api/chat", {"text": "ايه مهامي"})["reply"]
        self.assertTrue(reply)

    def test_clean_chat_layout_no_internal_names(self):
        page = self._get("/")
        # ChatGPT-simple shell: history sidebar, composer, tools menu,
        # settings panel, memory/context indicator.
        for marker in ('id="sidebar"', 'id="history"', 'id="new-chat"',
                       'id="history-search"', 'id="tools-menu"',
                       'id="tools-btn"', 'id="settings"',
                       'id="settings-btn"', 'id="memory-indicator"',
                       'id="empty"'):
            self.assertIn(marker, page)
        # Internal machinery names stay out of the main UI.
        for hidden in ("Zooid", "Neural Bus", "colony", "مستعمرة",
                       "خلايا", "النواة"):
            self.assertNotIn(hidden, page)

    def test_voice_and_attach_are_honest(self):
        page = self._get("/")
        for marker in ('id="mic-btn"', 'id="attach-btn"',
                       'id="attach-input"', 'type="file"',
                       "SpeechRecognition", "Win+H"):
            self.assertIn(marker, page)
        # Text attachments are read and sent in-message; images are
        # metadata-only and labelled as such (no fake vision).
        self.assertIn("[مرفق نصي:", page)
        self.assertIn("مش بتشوف محتوى الصور", page)
        self.assertIn("هيوصل اسمها وحجمها بس", page)

    def test_version_stamp_and_live_status(self):
        page = self._get("/")
        # Server-stamped version is visible before any JS runs.
        self.assertIn(__version__, page)
        self.assertIn('id="status-line"', page)
        self.assertIn('id="memory-note"', page)
        status = json.loads(self._get("/api/status"))
        self.assertEqual(status["version"], __version__)
        self.assertIn("voice", [t["id"] for t in status["tool_list"]])
        self.assertIn("ollama", status)
        self.assertIn("events_remembered", status["runtime"])

    def test_accessibility_and_progress_markers(self):
        page = self._get("/")
        self.assertIn('role="log"', page)               # chat log
        self.assertIn('id="progress"', page)            # typing indicator
        self.assertIn('role="progressbar"', page)       # setup progress
        self.assertIn('aria-label="اكتب رسالتك لـEVE"', page)
        self.assertIn('aria-expanded="false"', page)    # drawers/menus
        self.assertIn('aria-label="اتكلم بدل ما تكتب"', page)
        self.assertIn('aria-label="ارفق ملف أو صورة"', page)
        self.assertIn(":focus-visible", page)
        self.assertIn("prefers-reduced-motion", page)
        self.assertIn('lang="ar" dir="rtl"', page)

    def test_first_run_model_banner_and_visible_mode_reason(self):
        page = self._get("/")
        # Banner shell: frank size, approve + dismiss buttons.
        for marker in ('id="model-banner"', 'id="model-banner-text"',
                       'id="model-banner-approve"',
                       'id="model-banner-dismiss"',
                       "موافق، ثبتي النموذج المحلي", "مش دلوقتي",
                       "٣ جيجا", "٥ جيجا فاضية", "qwen2.5:3b",
                       "وضع أوفلاين", "وضع النموذج المحلي"):
            self.assertIn(marker, page)
        # Approve reuses the existing approval-gated endpoints;
        # dismiss persists in localStorage.
        self.assertIn("startModelSetup(true)", page)
        self.assertIn('"/api/model-setup/start",{approved:true}', page)
        self.assertIn("eve_model_banner_dismissed_v1", page)
        self.assertIn(
            "localStorage.setItem(MODEL_BANNER_DISMISSED", page)
        self.assertIn("updateModelBanner(j.ollama)", page)
        # Status API carries the visible mode + reason.
        status = json.loads(self._get("/api/status"))
        self.assertIn(status["ollama"]["mode"], ("model", "offline"))
        self.assertIsInstance(status["ollama"]["reason"], str)
        self.assertTrue(status["ollama"]["reason"])

    def test_status_resilience_no_false_unreachable_banner(self):
        page = self._get("/")
        # Status fetch has a timeout and retries before giving up.
        for marker in ("fetchJSONWithTimeout", "AbortController",
                       "STATUS_TIMEOUT_MS=5000", "STATUS_ATTEMPTS=3",
                       "attempt<STATUS_ATTEMPTS"):
            self.assertIn(marker, page)
        # The unreachable banner is gated on repeated failed rounds
        # with no recent successful contact; chat/tool replies count
        # as contact and reset the counter (chat working => no banner).
        self.assertIn("STATUS_BANNER_AFTER=3", page)
        self.assertIn("statusFailures>=STATUS_BANNER_AFTER", page)
        self.assertIn("!recentlyOk", page)
        self.assertIn("!statusLiveOk", page)
        self.assertIn("function markContactOk()", page)
        self.assertGreaterEqual(page.count("markContactOk();"), 2)
        gate = page.index("statusFailures>=STATUS_BANNER_AFTER")
        banner = page.index("مش قادرة أوصل لـEVE المحلية")
        self.assertLess(gate, banner)
        # Concurrent loadStatus callers are deduped, recovery retries
        # are scheduled instead of leaving a dead banner forever.
        self.assertIn("if(statusInFlight)return statusInFlight", page)
        self.assertIn("scheduleStatusRetry(15000)", page)

    def test_settings_never_stuck_checking_and_use_cache(self):
        page = self._get("/")
        # No settings/status note can sit on "checking…" forever.
        self.assertNotIn("بتحقق", page)
        # Last known status is cached and repainted on boot and when
        # Settings opens; without one, an honest fallback is shown.
        for marker in ("eve_last_status_v1", "readCachedStatus()",
                       "cacheStatus(j)", "applyStatus(statusInfo,true)",
                       "applyStatusFallback()",
                       "آخر حالة معروفة",
                       "لسه ما وصلش عدد الأحداث المحفوظة"):
            self.assertIn(marker, page)
        # Build stamp (version+sha) is what the UI shows, not the
        # plain version alone.
        self.assertIn("j.build||j.version", page)
        status = json.loads(self._get("/api/status"))
        self.assertIn("build", status)
        self.assertTrue(status["build"].startswith(__version__))

    def test_approval_card_marker(self):
        page = self._get("/")
        self.assertIn("approval-card", page)
        self.assertIn("محتاجة موافقتك", page)

    def test_endpoints_unchanged_and_offline(self):
        page = self._get("/")
        for endpoint in ("/api/chat", "/api/tool", "/api/selfcheck",
                         "/api/status", "/api/history",
                         "/api/model-setup/status",
                         "/api/model-setup/start",
                         "/api/model-setup/cancel"):
            self.assertIn(endpoint, page)
        # No external CDN/fonts/scripts: fully offline page.
        self.assertNotIn('src="http', page)
        self.assertNotIn('href="http', page)
        self.assertNotIn("@import", page)

    def test_tool_and_model_setup_endpoints_still_work(self):
        result = self._post("/api/tool", {"tool": "voice"})
        self.assertIn("reply", result)
        self.assertEqual(result["version"], __version__)
        setup = json.loads(self._get("/api/model-setup/status"))
        self.assertIn("setup", setup)
        self.assertIn("plan", setup)

    def test_conversation_id_and_history_endpoint(self):
        result = self._post("/api/chat", {
            "text": "ايه مهامي", "conversation_id": "chat-test1"})
        self.assertTrue(result["reply"])
        self.assertEqual(result["conversation_id"], "chat-test1")
        history = json.loads(
            self._get("/api/history?conversation_id=chat-test1"))
        self.assertEqual(history["conversation_id"], "chat-test1")
        contents = [m["content"] for m in history["messages"]]
        self.assertIn("ايه مهامي", contents)
        roles = [m["role"] for m in history["messages"]]
        self.assertIn("assistant", roles)
        # A different conversation does not leak this one's turns.
        other = json.loads(
            self._get("/api/history?conversation_id=chat-other"))
        self.assertNotIn("ايه مهامي",
                         [m["content"] for m in other["messages"]])
        # Plain chat without conversation_id keeps working.
        plain = self._post("/api/chat", {"text": "ايه مهامي"})
        self.assertTrue(plain["reply"])


class AndroidUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = ANDROID_INDEX.read_text(encoding="utf-8")

    def test_pairing_sync_history_logic_preserved(self):
        for endpoint in ("/api/pair", "/api/chat", "/api/sync",
                         "/api/history"):
            self.assertIn(endpoint, self.page)
        for marker in ("eve_central_conn", "eve_central_queue",
                       "client_msg_id", "conversation_id",
                       'id="pairCard"', 'id="syncBtn"',
                       'id="unpairBtn"', 'id="queueBanner"'):
            self.assertIn(marker, self.page)

    def test_clean_chat_shell_and_honest_voice_attach(self):
        for marker in ('id="sidebar"', 'id="history"', 'id="new-chat"',
                       'id="quick"', 'id="mic-btn"', 'id="attach-btn"',
                       'id="attach-input"', 'id="memory-indicator"',
                       "SpeechRecognition"):
            self.assertIn(marker, self.page)
        self.assertIn("[مرفق نصي:", self.page)
        self.assertIn("مش بتشوف محتوى الصور", self.page)
        self.assertIn("الإملاء الصوتي مش متاح في نسخة الموبايل", self.page)
        for hidden in ("Zooid", "Neural Bus", "colony", "مستعمرة",
                       "خلايا", "النواة", "العقل المركزي"):
            self.assertNotIn(hidden, self.page)
        self.assertNotIn('src="http', self.page)
        self.assertNotIn('href="http', self.page)
        self.assertNotIn("@import", self.page)
        self.assertIn('lang="ar" dir="rtl"', self.page)


if __name__ == "__main__":
    unittest.main()
