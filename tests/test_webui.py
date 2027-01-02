import json
import unittest
import urllib.request

from eve import __version__
from eve.webui import launch_webui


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
        self.assertIn("محاكاة", page)
        status = json.loads(self._get("/api/status"))
        self.assertEqual(status["tools"], 21)
        reply = self._post("/api/chat", {"text": "ايه مهامي"})["reply"]
        self.assertTrue(reply)

    def test_version_stamp_and_status_pills(self):
        page = self._get("/")
        # Server-stamped version is visible before any JS runs.
        self.assertIn(__version__, page)
        for pill in ("pill-version", "pill-tools", "pill-model",
                     "pill-voice"):
            self.assertIn(f'id="{pill}"', page)
        # Pills are fed live from /api/status, incl. the voice tool.
        status = json.loads(self._get("/api/status"))
        self.assertEqual(status["version"], __version__)
        self.assertIn("voice", [t["id"] for t in status["tool_list"]])
        self.assertIn("ollama", status)

    def test_accessibility_and_progress_markers(self):
        page = self._get("/")
        self.assertIn('role="log"', page)               # chat log
        self.assertIn('id="progress"', page)            # typing indicator
        self.assertIn('role="progressbar"', page)       # setup progress
        self.assertIn('aria-label="اكتب رسالتك لـEVE"', page)
        self.assertIn('aria-expanded="false"', page)    # tools drawer
        self.assertIn(":focus-visible", page)
        self.assertIn("prefers-reduced-motion", page)
        self.assertIn('lang="ar" dir="rtl"', page)

    def test_approval_card_and_grouped_tools_markers(self):
        page = self._get("/")
        self.assertIn("approval-card", page)
        self.assertIn("محتاجة موافقتك", page)
        for group in ("العقل والذاكرة", "الشغل والدخل",
                      "البناء والتقنية", "الحماية والتحكم"):
            self.assertIn(group, page)
        # Unknown future tools still render (fallback group, no hiding).
        self.assertIn("أدوات تانية", page)

    def test_endpoints_unchanged_and_offline(self):
        page = self._get("/")
        for endpoint in ("/api/chat", "/api/tool", "/api/selfcheck",
                         "/api/status", "/api/model-setup/status",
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


if __name__ == "__main__":
    unittest.main()
