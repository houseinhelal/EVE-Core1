"""Mobile companion: talk to EVE on the PC from your phone.

A tiny local web page (stdlib only) served on the home network.
It binds to localhost by default; exposing it beyond the home
network is the owner's explicit choice, never a default.

Audit hardening (2027-01-02): the reply is HTML-escaped before it is
inserted into the page (the runtime echoes user text, so an
unescaped reply was a stored/reflected XSS in the owner's browser),
request bodies are size-capped and validated instead of crashing the
handler, and responses carry basic security headers. The server
stays single-threaded on purpose: the runtime's SQLite connections
are not thread-safe, so a threading server would trade a slow
request for corrupted state.
"""

from __future__ import annotations

import html
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

PAGE = """<!DOCTYPE html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<title>EVE</title></head><body>
<h1>EVE — مساعدك</h1>
<form method="post"><input name="text" size="40"
placeholder="كلم EVE بالمصري"><button>ابعت</button></form>
<p>{reply}</p></body></html>"""

MAX_BODY_BYTES = 64 * 1024


def make_server(runtime, host: str = "127.0.0.1", port: int = 8765):
    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # a stalled client must not hang EVE forever

        def do_GET(self):
            self._send(PAGE.format(reply=html.escape("أهلًا يا حسين، أنا صاحية.")))

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", 0))
            except (TypeError, ValueError):
                length = -1
            if length < 0 or length > MAX_BODY_BYTES:
                self._send(PAGE.format(reply=html.escape(
                    "الطلب كبير أو غلط، ابعت رسالة أقصر.")), status=413)
                return
            try:
                data = parse_qs(
                    self.rfile.read(length).decode("utf-8", errors="strict")
                )
            except (UnicodeDecodeError, OSError):
                self._send(PAGE.format(reply=html.escape(
                    "ما فهمتش الرسالة، حاول تاني.")), status=400)
                return
            text = data.get("text", [""])[0]
            self._send(PAGE.format(reply=html.escape(str(runtime.handle(text)))))

        def _send(self, body: str, status: int = 200):
            payload = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header(
                "Content-Security-Policy", "default-src 'none'; form-action 'self'"
            )
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):  # quiet
            pass

    return HTTPServer((host, port), Handler)
