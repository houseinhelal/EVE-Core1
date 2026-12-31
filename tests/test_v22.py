"""v0.22: context, companion, reports, polish."""

import threading
import unittest
import urllib.request

from eve.companion import make_server
from eve.gui import QUICK_ACTIONS, THEME
from eve.reports import weekly_report
from eve.runtime import ColonyRuntime


class V22Tests(unittest.TestCase):
    def test_context_follow_up(self):
        rt = ColonyRuntime(":memory:")
        rt.handle("فكرني اشتري لبن")
        self.assertIn("آخر موضوع", rt.handle("وبعدين"))

    def test_weekly_report_by_speech(self):
        rt = ColonyRuntime(":memory:")
        rt.handle("اسمي حسين")
        self.assertIn("تقرير EVE الأسبوعي", rt.handle("تقرير أسبوعي"))

    def test_companion_serves_locally(self):
        server = make_server(ColonyRuntime(":memory:"), port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/", timeout=5) as response:
                self.assertIn("EVE", response.read().decode("utf-8"))
        finally:
            server.shutdown()

    def test_gui_theme(self):
        self.assertIn("accent", THEME)
        self.assertTrue(QUICK_ACTIONS)


if __name__ == "__main__":
    unittest.main()
