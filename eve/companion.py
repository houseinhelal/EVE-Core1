"""Mobile companion: talk to EVE on the PC from your phone.

A tiny local web page (stdlib only) served on the home network.
It binds to localhost by default; exposing it beyond the home
network is the owner's explicit choice, never a default.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

PAGE = """<!DOCTYPE html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<title>EVE</title></head><body>
<h1>EVE — مساعدك</h1>
<form method="post"><input name="text" size="40"
placeholder="كلم EVE بالمصري"><button>ابعت</button></form>
<p>{reply}</p></body></html>"""


def make_server(runtime, host: str = "127.0.0.1", port: int = 8765):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self._send(PAGE.format(reply="أهلًا يا حسين، أنا صاحية."))

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            data = parse_qs(self.rfile.read(length).decode("utf-8"))
            text = data.get("text", [""])[0]
            self._send(PAGE.format(reply=runtime.handle(text)))

        def _send(self, body: str):
            payload = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):  # quiet
            pass

    return HTTPServer((host, port), Handler)
