import json
import unittest
import urllib.request

from eve.webui import launch_webui


class WebUITests(unittest.TestCase):
    def test_page_status_and_chat(self):
        server = launch_webui(db_path=":memory:", port=0, open_browser=False)
        try:
            port = server.server_address[1]
            page = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode()
            self.assertIn("EVE", page)
            self.assertIn("محاكاة", page)
            status = json.loads(urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/status").read())
            self.assertEqual(status["tools"], 21)
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/chat",
                data=json.dumps({"text": "ايه مهامي"}).encode(),
                headers={"Content-Type": "application/json"})
            reply = json.loads(urllib.request.urlopen(req).read())["reply"]
            self.assertTrue(reply)
        finally:
            server.shutdown()


if __name__ == "__main__":
    unittest.main()
