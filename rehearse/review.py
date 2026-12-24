"""The review page: a small web server on 127.0.0.1, on a random port, that answers only with its secret key.

The key travels in the page's address, never in a cookie, and every request that changes anything must carry it in a
header, so other web pages open in the same browser cannot reach it (they can neither read the key nor send the
header without a cross-origin preflight, which this server never grants). The Host header is checked too, against
DNS rebinding.

A plugin can put a guard in front of it (Rehearse Enterprise signs people in with the company's identity provider):
then the page may also be served to a team over HTTPS, and every action is attributed to the person signed in.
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
from http.server import BaseHTTPRequestHandler

from . import events
from .core import NoLookupHTTPServer

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "page.html")


class ReviewServer:
    def __init__(self, session, port=0, key=None, guard=None):
        self.session = session
        self.guard = guard
        self.key = key or secrets.token_urlsafe(18)
        handler = self._handler()
        host = getattr(guard, "host", None) or "127.0.0.1"  # only a guard may serve beyond this computer
        try:
            self.httpd = NoLookupHTTPServer((host, port), handler)
        except OSError:
            if not port:
                raise
            self.httpd = NoLookupHTTPServer((host, 0), handler)  # that port is taken: any free one
        tls = getattr(guard, "ssl_context", None)
        if tls is not None:  # the handshake happens in each request's own thread
            self.httpd.socket = tls.wrap_socket(self.httpd.socket, server_side=True, do_handshake_on_connect=False)
        self.scheme = "https" if tls is not None else "http"
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        base = getattr(guard, "public_url", None)
        self.url = "%s/?key=%s" % (base.rstrip("/") if base else "%s://127.0.0.1:%d" % (self.scheme, self.port),
                                   self.key)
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
                if host in ("127.0.0.1:%d" % server.port, "localhost:%d" % server.port):
                    return True
                return bool(server.guard is not None and server.guard.host_ok(host))

            def _denied(self, reason, code=403, body=None, ctype="application/json"):
                events.emit("review.denied", session=server.session.state["session"], reason=reason,
                            client=self.client_address[0], path=urllib.parse.urlsplit(self.path).path,
                            actor=self._actor(quiet=True))
                return self._send(code, body if body is not None else {"error": reason}, ctype)

            def _actor(self, quiet=False):
                if server.guard is not None:
                    return server.guard.identity(self)
                return None if quiet else events.person()

            def _may_act(self):
                return server.guard is None or server.guard.may_act(self)

            def _key_ok(self, given):
                return hmac.compare_digest((given or "").encode("utf-8"), server.key.encode("utf-8"))

            def _send(self, code, body, ctype="application/json", nonce=""):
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
                        "default-src 'none'; script-src 'nonce-" + nonce + "'; style-src 'unsafe-inline'; "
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
                if server.guard is not None and server.guard.handle(self, "GET"):
                    return None
                url = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(url.query)
                if not self._host_ok():
                    return self._denied("wrong host")
                if not self._key_ok(self.headers.get("X-Rehearse-Key") or (query.get("key") or [""])[0]):
                    return self._denied("missing key", body=b"This page needs its key. Run `rehearse review` to "
                                                             b"open it.", ctype="text/plain")
                s = server.session
                if url.path == "/":
                    nonce = secrets.token_urlsafe(18)  # only the page's own script runs, whatever text it shows
                    with open(PAGE, "rb") as f:
                        page = f.read().replace(b"<script>", b'<script nonce="%s">' % nonce.encode("ascii"), 1)
                    return self._send(200, page, "text/html", nonce)
                if url.path == "/api/ping":
                    return self._send(200, {"ok": True, "session": s.state["session"]})
                if url.path == "/api/changes":
                    if server.guard is None:
                        return self._run(s.changes)
                    return self._run(lambda: dict(s.changes(), viewer=self._actor(), may_act=self._may_act()))
                if url.path == "/api/check":
                    return self._run(s.check)
                if url.path == "/api/picture":
                    return self._run(lambda: s.file_picture((query.get("id") or [""])[0], (query.get("side") or [""])[0]) or {})
                return self._send(404, {"error": "not found"})

            def do_POST(self):
                if server.guard is not None and server.guard.handle(self, "POST"):
                    return None
                url = urllib.parse.urlsplit(self.path)
                if not self._host_ok():
                    return self._denied("wrong host")
                origin = (self.headers.get("Origin") or "").lower()
                local = ("%s://127.0.0.1:%d" % (server.scheme, server.port),
                         "%s://localhost:%d" % (server.scheme, server.port))
                if origin and origin not in local and not (server.guard is not None and server.guard.origin_ok(origin)):
                    return self._denied("wrong origin")
                if not self._key_ok(self.headers.get("X-Rehearse-Key")):
                    return self._denied("missing key")
                if url.path in ("/api/apply", "/api/decline", "/api/discard", "/api/undo") and not self._may_act():
                    return self._denied("only approvers can do that")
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

                actor = self._actor()
                if url.path == "/api/apply":
                    req = str(body.get("request") or "") or None
                    seen = body.get("seen") if isinstance(body.get("seen"), dict) else None
                    return self._run(lambda: s.apply(ids("ids"), ids("accept"), ids("force"), request=req,
                                                     actor=actor, seen=seen))
                if url.path == "/api/decline":
                    def decline():
                        with events.acting(actor):
                            return s.decline(str(body.get("request") or ""), str(body.get("note") or ""))
                    return self._run(decline)
                if url.path == "/api/undo" and body.get("keep"):
                    return self._run(s.keep)
                if url.path == "/api/undo":
                    return self._run(lambda: s.undo(ids("ids"), actor=actor))
                if url.path == "/api/advise":  # it decides nothing either
                    return self._run(s.advise)
                if url.path == "/api/whatif":  # pretending changes nothing, so anyone who can look may ask
                    try:
                        return self._send(200, {"outcome": s.whatif(body.get("assume"))})
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                if url.path == "/api/discard":
                    return self._run(lambda: s.discard(ids("ids"), actor=actor))
                return self._send(404, {"error": "not found"})

        return Handler
