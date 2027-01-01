"""The review page: a small web server on 127.0.0.1, on a random port, that answers only with its secret key.

The key travels in the page's address, never in a cookie, and every request that changes anything must carry it in a
header, so other web pages open in the same browser cannot reach it (they can neither read the key nor send the
header without a cross-origin preflight, which this server never grants). The Host header is checked too, against
DNS rebinding.

Where the agent has a shell of its own, the address can work just once (once=True): the page then gets the key when it is
opened and keeps it to itself, so no file, log, list of running programs or browser history holds an address that still works.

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
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler

from . import events
from .passkeys import DECIDES, NotSigned, Passkeys
from .plans import NotIncluded
from .core import WORDS, NoLookupHTTPServer

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "page.html")


class ReviewServer:
    def __init__(self, session, port=0, key=None, guard=None, once=False):
        self.session = session
        self.guard = guard
        self.key = key or secrets.token_urlsafe(18)
        self.once, self._codes, self._lock, self._looked = once, {}, threading.Lock(), {}
        self.opened = lambda code: None  # told when somebody opens an address that works once
        self.hello = secrets.token_urlsafe(18) if once else self.key  # kept in the session's folder; with once it only answers a ping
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
        self.passkeys = Passkeys(session) if guard is None else None  # where a company signs its people in, it says who they are
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True, name="rehearse-review")
        self.thread.start()

    @property
    def url(self):
        return self._at()

    def _at(self, name=None):
        """The page's address. A browser keeps passkeys for localhost, and none for 127.0.0.1."""
        base = getattr(self.guard, "public_url", None)
        name = name or ("localhost" if self.passkeys and any(p["site"] == "localhost" for p in self.passkeys.trusted()) else "127.0.0.1")
        base = base.rstrip("/") if base else "%s://%s:%d" % (self.scheme, name, self.port)
        return base + "/" if self.once else "%s/?key=%s" % (base, self.key)

    def watched(self, on=None):
        """Whether somebody has the page in front of them (on="phone": on a phone): it asks for news every few seconds then."""
        return any(time.time() - at < 10 for where, at in self._looked.items() if on in (None, where))

    def last_look(self, seconds=4):
        """Before Rehearse ends: whoever has the page open still gets to see how it ended, and isn't left with a page that nobody answers."""
        if self.watched():
            self.session.over, since = True, time.time()
            while time.time() < since + seconds and not any(at > since for at in self._looked.values()):
                time.sleep(0.05)
            time.sleep(1.5 if self.watched("phone") else 0.3)  # for the answer to get there

    def address(self, seconds=120, name=None):
        """Where a browser opens the page. With once it is a new address each time, which works one time and for a while."""
        if not self.once:
            return self._at(name)
        code, now = secrets.token_urlsafe(18), time.time()
        with self._lock:
            self._codes = {c: until for c, until in self._codes.items() if until > now}
            self._codes[code] = now + seconds
        return "%s?open=%s" % (self._at(name), code)

    def _opens(self, code):
        with self._lock:
            good = self._codes.pop(code, 0) > time.time()
        if good:
            self.opened(code)
        return good

    def patiently(self, work, tell):
        """Do something that can take minutes. A browser doesn't wait for one answer that long, so it gets a number to ask again with."""
        with self._lock:
            self._working = {k: w for k, w in getattr(self, "_working", {}).items() if not w["done"].is_set() or time.time() - w["at"] < 600}
            n = secrets.token_hex(8)
            now = self._working[n] = {"done": threading.Event(), "at": time.time(), "tell": tell}

        def run():
            try:
                now["report"] = work()
            except Exception as e:  # noqa: BLE001
                traceback.print_exc(file=sys.stderr)
                now["report"] = {"error": "%s: %s" % (type(e).__name__, e)}
            finally:
                now["at"] = time.time()
                now["done"].set()
        threading.Thread(target=run, daemon=True, name="rehearse-apply").start()
        return self.working(n)

    def working(self, n):
        now = getattr(self, "_working", {}).get(n)
        if now is None:
            return {"error": "that has been answered already"}
        if not now["done"].wait(1.5):
            return {"working": n, "testing": now["tell"]()}
        with self._lock:
            self._working.pop(n, None)
        return now["report"]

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
                if quiet:
                    return None
                phone = urllib.parse.unquote(self.headers.get("X-Rehearse-Phone") or "")  # phone.py says so, with the key
                return events.person(via="phone", phone=phone) if phone else events.person()

            def _may_act(self):
                return server.guard is None or server.guard.may_act(self)

            def _key_ok(self, given, key=None):
                return hmac.compare_digest((given or "").encode("utf-8"), (key or server.key).encode("utf-8"))

            def _page(self, key=""):
                nonce = secrets.token_urlsafe(18).encode("ascii")  # only the page's own script runs, whatever text it shows
                own = b'<script nonce="%s">window.REHEARSE_KEY = "%s"</script>\n' % (nonce, key.encode("ascii")) if key else b""
                with open(PAGE, "rb") as f:
                    page = f.read().replace(b"<script>", own + b'<script nonce="%s">' % nonce, 1)
                return self._send(200, page, "text/html", nonce.decode("ascii"))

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

            def _long(self, answer):
                return self._send(500 if set(answer) == {"error"} else 200, answer)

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
                how = WORDS["review"][0].upper() + WORDS["review"][1:]
                if server.once and url.path == "/":  # without its key the page holds nothing but its own looks
                    code = (query.get("open") or [""])[0]
                    if code and not server._opens(code):
                        return self._denied("used address", body=("This address worked once, and not for long. %s for a new one."
                                                                  % how).encode("utf-8"), ctype="text/plain")
                    return self._page(server.key if code else "")
                given = self.headers.get("X-Rehearse-Key") or (query.get("key") or [""])[0]
                if not self._key_ok(given) and not (url.path == "/api/ping" and self._key_ok(given, server.hello)):
                    text = "This page needs its key. %s to open it." % how
                    return self._denied("missing key", body={"error": text}) if server.once else self._denied(
                        "missing key", body=text.encode("utf-8"), ctype="text/plain")
                s = server.session
                if url.path == "/":
                    return self._page()
                phone = bool(self.headers.get("X-Rehearse-Phone"))
                if url.path == "/api/ping":
                    return self._send(200, {"ok": True, "session": s.state["session"]})
                if url.path == "/api/changes":
                    server._looked["phone" if self.headers.get("X-Rehearse-Phone") else "computer"] = time.time()
                    if server.guard is None:
                        return self._run(lambda: dict(s.changes(), passkeys=server.passkeys.shown(phone)))
                    return self._run(lambda: dict(s.changes(), viewer=self._actor(), may_act=self._may_act()))
                if url.path == "/api/check":
                    return self._run(s.check)
                if url.path == "/api/settings" and getattr(s, "held", None):  # in the plugin of an app that has no place for them
                    return self._run(s.held.settings)
                if url.path == "/api/phone" and getattr(s, "phones", None):
                    return self._run(s.phones.show)
                if url.path == "/api/working":
                    return self._long(server.working((query.get("id") or [""])[0]))
                if url.path == "/api/run":
                    n = (query.get("n") or [""])[0]
                    return self._run(lambda: s.run_output(int(n) if n.isdigit() else 0))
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
                if url.path in ("/api/apply", "/api/decline", "/api/discard", "/api/undo", "/api/stop", "/api/hurry", "/api/settings", "/api/end") and not self._may_act():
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

                actor, phone = self._actor(), bool(self.headers.get("X-Rehearse-Phone"))
                nothing = url.path == "/api/undo" and bool(body.get("keep"))  # to leave everything as it is takes nobody's finger
                if server.passkeys and (url.path == "/api/passkey" or url.path in DECIDES and not nothing and server.passkeys.needed()):
                    try:
                        if url.path == "/api/passkey":
                            return self._send(200, server.passkeys.do(body, phone, actor))
                        actor = server.passkeys.check(url.path, body)
                    except (NotSigned, NotIncluded) as e:
                        return self._denied(str(e))
                if url.path == "/api/apply":
                    req = str(body.get("request") or "") or None
                    seen = body.get("seen") if isinstance(body.get("seen"), dict) else None
                    tests = [n for n in body.get("tests") or [] if type(n) is int] if isinstance(body.get("tests"), list) else []

                    wait = body.get("wait") if isinstance(body.get("wait"), bool) else None

                    def apply():
                        return s.apply(ids("ids"), ids("accept"), ids("force"), request=req, actor=actor, seen=seen, tests=tests, wait=wait)
                    return self._long(server.patiently(apply, lambda: s.testing)) if body.get("patient") is True else self._run(apply)
                if url.path == "/api/decline":
                    def decline():
                        with events.acting(actor):
                            return s.decline(str(body.get("request") or ""), str(body.get("note") or ""))
                    return self._run(decline)
                if url.path == "/api/stop":  # they changed their mind about what they had approved
                    return self._run(lambda: s.call_off(ids("ids") or None, actor=actor))
                if url.path == "/api/hurry":
                    return self._long(server.patiently(lambda: s.hurry(actor=actor), lambda: s.testing))
                if url.path in ("/api/settings", "/api/end") and getattr(s, "held", None):
                    return self._long(s.save_settings(body) if url.path == "/api/settings" else s.held.end())
                if url.path == "/api/phone" and getattr(s, "phones", None):
                    try:
                        return self._send(200, s.phones.do(body))
                    except NotIncluded as e:
                        return self._send(403, {"error": str(e)})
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
