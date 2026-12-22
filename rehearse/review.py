"""The review page: a small web server on 127.0.0.1, on a random port, that answers only with its secret key.

The key travels in the page's address, never in a cookie, and every request that changes anything must carry it in a
header, so other web pages open in the same browser cannot reach it (they can neither read the key nor send the
header without a cross-origin preflight, which this server never grants). The Host header is checked too, against
DNS rebinding.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import sys
import threading
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "page.html")


class ReviewServer:
    def __init__(self, session, port=0, key=None):
        self.session = session
        self.key = key or secrets.token_urlsafe(18)
        handler = self._handler()
        try:
            self.httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
        except OSError:
            if not port:
                raise
            self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)  # that port is taken: any free one
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = "http://127.0.0.1:%d/?key=%s" % (self.port, self.key)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True, name="rehearse-review")
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def _handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "rehearse"
            sys_version = ""

            def log_message(self, *args):
                pass

            def _host_ok(self):
                host = (self.headers.get("Host") or "").lower()
                return host in ("127.0.0.1:%d" % server.port, "localhost:%d" % server.port)

            def _key_ok(self, given):
                return hmac.compare_digest((given or "").encode("utf-8"), server.key.encode("utf-8"))

            def _send(self, code, body, ctype="application/json"):
                data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False,
                                                                        default=str).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", ctype + "; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                if ctype == "text/html":
                    self.send_header("Content-Security-Policy", (
                        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                        "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; "
                        "frame-ancestors 'none'"))
                self.end_headers()
                self.wfile.write(data)

            def _run(self, fn):
                try:
                    return self._send(200, fn())
                except Exception as e:  # noqa: BLE001
                    traceback.print_exc(file=sys.stderr)
                    return self._send(500, {"error": "%s: %s" % (type(e).__name__, e)})

            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(url.query)
                if not self._host_ok():
                    return self._send(403, {"error": "wrong host"})
                if not self._key_ok(self.headers.get("X-Rehearse-Key") or (query.get("key") or [""])[0]):
                    return self._send(403, b"This page needs its key. Run `rehearse review` to open it.",
                                      "text/plain")
                s = server.session
                if url.path == "/":
                    with open(PAGE, "rb") as f:
                        return self._send(200, f.read(), "text/html")
                if url.path == "/api/ping":
                    return self._send(200, {"ok": True, "session": s.state["session"]})
                if url.path == "/api/changes":
                    return self._run(s.changes)
                if url.path == "/api/check":
                    return self._run(s.check)
                return self._send(404, {"error": "not found"})

            def do_POST(self):
                url = urllib.parse.urlsplit(self.path)
                if not self._host_ok():
                    return self._send(403, {"error": "wrong host"})
                origin = (self.headers.get("Origin") or "").lower()
                if origin and origin not in ("http://127.0.0.1:%d" % server.port, "http://localhost:%d" % server.port):
                    return self._send(403, {"error": "wrong origin"})
                if not self._key_ok(self.headers.get("X-Rehearse-Key")):
                    return self._send(403, {"error": "missing key"})
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = -1
                if length < 0 or length > 1000000:
                    return self._send(413, {"error": "too large"})
                try:
                    body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                except ValueError:
                    return self._send(400, {"error": "not JSON"})
                if not isinstance(body, dict):
                    return self._send(400, {"error": "expected an object"})
                s = server.session

                def ids(name):
                    v = body.get(name) or []
                    return [str(x) for x in v] if isinstance(v, list) else []

                if url.path == "/api/apply":
                    req = str(body.get("request") or "") or None
                    return self._run(lambda: s.apply(ids("ids"), ids("accept"), ids("force"), request=req))
                if url.path == "/api/decline":
                    return self._run(lambda: s.decline(str(body.get("request") or ""), str(body.get("note") or "")))
                if url.path == "/api/discard":
                    return self._run(lambda: s.discard(ids("ids")))
                return self._send(404, {"error": "not found"})

        return Handler
