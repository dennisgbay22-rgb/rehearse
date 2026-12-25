"""Local stand-ins for the outside world: a web API, a mail server, and a running Rehearse to drive over MCP."""
import hashlib
import json
import os
import queue
import shutil
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["REHEARSE_NO_UPDATE_CHECK"] = "1"  # tests never ask GitHub for releases; UpdateNotice uses a stand-in

from rehearse.core import NoLookupHTTPServer  # noqa: E402
from rehearse.mcpclient import MCPClient, result_text  # noqa: E402

DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class FakeAPI:
    """Tickets (honouring Idempotency-Key), a JSON status with fields that change on their own, a text page with a
    rotating token line, and an endpoint that always fails."""

    def __init__(self):
        self.release = "v9.9.9"
        self.tickets, self.by_key, self.requests = {}, {}, []
        self.balance, self.price = 100, 12
        self.card = 200  # what /pay answers a new key with
        self.cut = 0  # how many tickets are made without an answer
        self.lock = threading.Lock()
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj, ctype="application/json", location=None):
                data = obj.encode() if isinstance(obj, str) else json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                if location:
                    self.send_header("Location", location)
                    self.send_header("X-Shop-Request-Id", "req_" + location.rsplit("/", 1)[1])
                self.end_headers()
                self.wfile.write(data)

            def _record(self, body=None):
                with api.lock:
                    api.requests.append({"method": self.command, "path": self.path, "headers": dict(self.headers),
                                         "body": body})

            def do_GET(self):
                self._record()
                if self.path == "/status":
                    return self._send(200, {"balance": api.balance, "server_time": time.time(),
                                            "request_id": str(uuid.uuid4())})
                if self.path == "/releases/latest":  # GitHub's answer about the newest release
                    return self._send(200, {"tag_name": api.release,
                                            "html_url": "https://github.com/dennisgbay22-rgb/rehearse/releases/tag/"
                                                        + api.release})
                if self.path == "/clock":  # a clock that ticks once a second, as many services' are
                    return self._send(200, {"balance": api.balance, "now": int(time.time())})
                if self.path.startswith("/away?to="):  # an open redirect
                    return self._send(302, {}, location=urllib.parse.unquote(self.path.split("=", 1)[1]))
                if self.path == "/echo":
                    return self._send(200, {"headers": dict(self.headers)})
                if self.path == "/page":
                    return self._send(200, "<h1>Prices</h1>\ncsrf: %s\nprice: %d\n<footer>ok</footer>\n" % (
                        uuid.uuid4().hex, api.price), "text/html")
                if self.path.startswith("/tickets/"):
                    t = api.tickets.get(self.path.rsplit("/", 1)[1])
                    return self._send(200, t) if t else self._send(404, {"error": "no such ticket"})
                return self._send(404, {"error": "not found"})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    body = json.loads(raw or b"null")
                except ValueError:
                    body = raw.decode()
                self._record(body)
                if self.path == "/fail":
                    return self._send(500, {"error": "the service is down"})
                if self.path == "/issues":  # as GitHub answers when someone opens one
                    return self._send(201, {"number": 12, "url": "https://api.github.com/repos/acme/shop/issues/12",
                                            "html_url": "https://github.com/acme/shop/issues/12"})
                if self.path.startswith("/say/"):
                    return self._send(int(self.path[5:]), {"error": "no"})
                if self.path == "/tickets" and api.cut:  # it does what it is asked, and then the line goes dead
                    api.cut -= 1
                    with api.lock:
                        t = {"id": 500 + len(api.tickets), "url": "http://example.test/t/x", "title": (body or {}).get("title")}
                        api.tickets[str(t["id"])] = api.by_key[self.headers.get("Idempotency-Key")] = t
                    self.close_connection = True
                    return self.connection.shutdown(2)
                if self.path == "/pay":  # as Stripe does it: a repeated key gets the first answer again
                    key = self.headers.get("Idempotency-Key")
                    with api.lock:
                        code = api.by_key.setdefault(key, api.card)
                    return self._send(code, {"id": "ch_1"} if code == 200 else {"error": "card problem %d" % code})
                if self.path == "/tickets":
                    key = self.headers.get("Idempotency-Key")
                    with api.lock:
                        if key and key in api.by_key:
                            return self._send(201, api.by_key[key])
                        n = str(500 + len(api.tickets))
                        t = {"id": int(n), "url": "http://example.test/t/%s" % n, "title": (body or {}).get("title")}
                        api.tickets[n] = t
                        if key:
                            api.by_key[key] = t
                    return self._send(201, t, location="/tickets/" + n)
                return self._send(404, {"error": "not found"})

            def do_DELETE(self):
                self._record()
                n = self.path.rsplit("/", 1)[1]
                if self.path.startswith("/tickets/") and n in api.tickets:
                    if api.tickets[n].get("title") == "locked":
                        return self._send(409, {"error": "this ticket is locked"})
                    del api.tickets[n]
                    return self._send(200, {"deleted": True})
                return self._send(404, {"error": "no such ticket"})

        self.httpd = NoLookupHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def writes(self):
        return [r for r in self.requests if r["method"] != "GET"]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class FakeSMTP:
    """Just enough SMTP to receive mail."""

    def __init__(self):
        self.messages = []
        self.reject = None  # a reply such as "554 refused" to give to DATA instead of taking the message
        self.cut = 0  # how many messages are taken without an answer
        box = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                def say(line):
                    self.wfile.write((line + "\r\n").encode())
                say("220 fake smtp")
                mail = {"from": None, "to": [], "data": ""}
                while True:
                    line = self.rfile.readline()
                    if not line:
                        return
                    cmd = line.decode().strip()
                    up = cmd.upper()
                    if up.startswith(("EHLO", "HELO")):
                        say("250 fake")
                    elif up.startswith("MAIL FROM"):
                        mail["from"] = cmd.split(":", 1)[1].strip()
                        say("250 ok")
                    elif up.startswith("RCPT TO"):
                        mail["to"].append(cmd.split(":", 1)[1].strip().strip("<>"))
                        say("250 ok")
                    elif up == "DATA" and box.reject:
                        say(box.reject)
                    elif up == "DATA":
                        say("354 go on")
                        lines = []
                        while True:
                            d = self.rfile.readline().decode()
                            if d in (".\r\n", ".\n", ""):
                                break
                            lines.append(d)
                        mail["data"] = "".join(lines)
                        box.messages.append(dict(mail))
                        if box.cut:
                            box.cut -= 1
                            return
                        mail = {"from": None, "to": [], "data": ""}
                        say("250 queued")
                    elif up == "QUIT":
                        say("221 bye")
                        return
                    else:
                        say("250 ok")

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class RehearseCase(unittest.TestCase):
    """Each test gets a fresh world and a Rehearse running as a real MCP server in front of it."""

    budget = []
    plan = "team"  # what this computer has, as if `rehearse key` had saved a key

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rehearse-test-")
        self.ws = os.path.join(self.tmp, "ws")
        os.makedirs(self.ws)
        with open(os.path.join(self.ws, "notes.txt"), "w", newline="\n", encoding="utf-8") as f:
            f.write("line one\nline two\n")
        self.db = os.path.join(self.ws, "shop.db")
        conn = sqlite3.connect(self.db)
        conn.executescript("""
            CREATE TABLE orders (id INTEGER PRIMARY KEY, total INTEGER, status TEXT, note TEXT, at TEXT);
            INSERT INTO orders (id, total, status) VALUES (1, 4000, 'open'), (2, 2500, 'open');
        """)
        conn.commit()
        conn.close()
        self.api = FakeAPI()
        self.smtp = FakeSMTP()
        self.uplog = os.path.join(self.tmp, "upstream.log")
        self.home = os.path.join(self.tmp, "home")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}  # a person's computer, wherever these tests run
        self.env.update({
            "REHEARSE_HOME": self.home, "PYTHONPATH": ROOT,
            "REHEARSE_SMTP_HOST": "127.0.0.1", "REHEARSE_SMTP_PORT": str(self.smtp.port),
            "REHEARSE_SMTP_SECURITY": "none", "REHEARSE_SMTP_FROM": "Agent <agent@example.com>",
            "FAKE_UPSTREAM_LOG": self.uplog, "FAKE_UPSTREAM_STATE": os.path.join(self.tmp, "upstream.json")})
        self.env.pop("REHEARSE_EMAIL_DIR", None)
        self.env.pop("PYTHONUNBUFFERED", None)  # behave as agent apps and CI do
        self.env.update(self.more_env())
        self.client = None
        if self.plan != "free":
            os.makedirs(self.home, exist_ok=True)
            with open(os.path.join(self.home, "key.json"), "w", encoding="utf-8") as f:
                json.dump({"key": "TEST", "mark": hashlib.sha256(b"rehearse key TEST").hexdigest()[:16], "plan": self.plan, "checked": time.time()}, f)
        for k in ("REHEARSE_LICENSE_KEY", "REHEARSE_LICENSE", "REHEARSE_LICENSE_FILE"):
            self.env.pop(k, None)
        self.start()

    def more_env(self):
        """Extra environment for the Rehearse under test (the stand-in services exist by now)."""
        return {}

    def start(self, extra=()):
        cmd = [sys.executable, "-m", "rehearse", "serve", "--workspace", self.ws, "--sqlite", self.db]
        for b in self.budget:
            cmd += ["--budget", b]
        cmd += list(extra) + ["--", sys.executable, os.path.join(ROOT, "tests", "fake_upstream.py")]
        self.stderr = open(os.path.join(self.tmp, "rehearse.log"), "ab")
        self.client = MCPClient(cmd, env=self.env, stderr=self.stderr)
        self.client.start()
        for _ in range(100):
            try:
                with open(os.path.join(self.home, "current.json"), encoding="utf-8") as f:
                    self.info = json.load(f)
                if self.info["pid"] == self.client.proc.pid:
                    return
            except (OSError, ValueError):
                pass
            time.sleep(0.05)
        raise AssertionError("rehearse did not publish its review page")

    def stop(self):
        if self.client:
            self.client.close()
            self.client = None
            self.stderr.close()

    def review_later(self):
        """`rehearse review` once the agent's app is closed. It ends with the test."""
        proc = subprocess.Popen([sys.executable, "-m", "rehearse", "review", "--no-open"], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(proc.wait, timeout=10)
        self.addCleanup(proc.terminate)
        lines = queue.Queue()
        threading.Thread(target=lambda: [lines.put(x) for x in proc.stdout], daemon=True).start()
        deadline = time.time() + 30
        while True:
            try:
                if lines.get(timeout=max(0.1, deadline - time.time())).startswith("http://"):
                    break
            except queue.Empty:
                self.fail("rehearse review showed no address within 30 seconds")
        with open(os.path.join(self.home, "current.json"), encoding="utf-8") as f:
            self.info = json.load(f)
        self.assertEqual(self.info["pid"], proc.pid)
        return proc

    def tearDown(self):
        self.stop()
        self.api.close()
        self.smtp.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # driving it

    def tool(self, name, **args):
        res = self.client.call(name, args)
        return result_text(res), bool(res.get("isError"))

    def ok(self, name, **args):
        text, err = self.tool(name, **args)
        self.assertFalse(err, text)
        return text

    def token(self, text):
        import re
        return re.search(r"rh-[a-z2-7]{8}", text).group(0)

    def api_call(self, path, body=None, headers=None, raw=False):
        h = {"X-Rehearse-Key": self.info["key"], "Content-Type": "application/json"}
        h.update(headers or {})
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.info["port"], path), headers=h,
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with DIRECT.open(req, timeout=60) as r:
                data = r.read()
                return (r.status, data) if raw else json.loads(data)
        except urllib.error.HTTPError as e:
            if raw:
                return e.code, e.read()
            raise

    def changes(self):
        return self.api_call("/api/changes")

    def unit(self, n):
        return next(u for u in self.changes()["units"] if u["n"] == n)

    def apply(self, ns=None, accept=(), force=()):
        units = self.changes()["units"]
        ids = [u["id"] for u in units if ns is None or u["n"] in ns]
        return self.api_call("/api/apply", {"ids": ids, "accept": list(accept),
                                            "force": [u["id"] for u in units if u["n"] in force]})

    def real_rows(self, sql):
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    def upstream_calls(self, name=None):
        try:
            with open(self.uplog, encoding="utf-8") as f:
                calls = [json.loads(x) for x in f]
        except OSError:
            return []
        return [c for c in calls if name is None or c["tool"] == name]
