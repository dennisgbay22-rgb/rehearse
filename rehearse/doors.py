"""The doors in the wall around an AI app (inside.py): ports behind the wall that lead to this process, and to nothing else.

websites.py has the one to the websites that somebody has named. Here are the other two: one to Rehearse's own tools, and one to the AI that
the app talks to. That one keeps the person's key outside: the app gets a key that is good for nothing but this door, and the real one is put
in here. So nothing behind the wall can read it, and whatever goes to the AI's maker goes to the person's own account there, never to another.
"""
from __future__ import annotations

import hmac
import http.client
import json
import os
import secrets
import select
import shutil
import socket
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler

from .core import tls_context

TOOLS, KEY = 3129, 3130  # where they are behind the wall; the websites' is websites.PORT

# Runs behind the wall on Linux, where 127.0.0.1 is another one than outside: each port leads from there to a socket in a folder
INSIDE = """import os, select, socket, sys, threading, time
doors, backs = [], []
for port, to in zip(sys.argv[1::2], sys.argv[2::2]):
    if port.startswith("back"): backs.append((int(port[4:]), to)); continue
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1", int(port))); s.listen(64); doors.append((s, to))
if os.fork(): os._exit(0)
os.setsid(); null = os.open(os.devnull, os.O_RDWR)
for n in (0, 1, 2): os.dup2(null, n)
def pour(a, b):
    try:
        while True:
            data = a.recv(65536)
            if not data: break
            b.sendall(data)
    except OSError: pass
    for x in (a, b):
        try: x.shutdown(socket.SHUT_RDWR)
        except OSError: pass
def serve(s, to):
    while True:
        a = s.accept()[0]
        try: b = socket.socket(socket.AF_UNIX); b.connect(to)
        except OSError: a.close(); continue
        for x, y in ((a, b), (b, a)): threading.Thread(target=pour, args=(x, y), daemon=True).start()
def waits(port):
    for name in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(name) as f:
                if any(x[3] == "0A" and x[1].endswith(":%04X" % port) for x in map(str.split, f.readlines()[1:])): return True
        except OSError: pass
    return False
def back(port, to):
    while True:
        try:
            while not waits(port): time.sleep(.3)
            b = socket.socket(socket.AF_UNIX); b.connect(to); b.sendall(b"%d\\n" % port)
            while not select.select([b], [], [], .5)[0] and waits(port): pass
            first = b.recv(65536) if select.select([b], [], [], 0)[0] else b""
            if not first: b.close(); time.sleep(.3); continue
            a = socket.create_connection(("127.0.0.1", port)); a.sendall(first)
            for x, y in ((a, b), (b, a)): threading.Thread(target=pour, args=(x, y), daemon=True).start()
        except OSError: time.sleep(.5)
for d in backs: threading.Thread(target=back, args=d, daemon=True).start()
for d in doors[1:]: threading.Thread(target=serve, args=d, daemon=True).start()
serve(*doors[0])
"""

# What an app starts as its tool server: it only passes the lines on, through the door to the tools
BRIDGE = """import os, socket, sys, threading
s = socket.create_connection(("127.0.0.1", int(sys.argv[1]))); s.sendall((sys.argv[2] + "\\n").encode())
def out():
    while True:
        data = s.recv(65536)
        if not data: os._exit(0)
        while data: data = data[os.write(1, data):]
threading.Thread(target=out, daemon=True).start()
while True:
    data = os.read(0, 65536)
    if not data: break
    s.sendall(data)
"""


class Door:
    """One of them: it listens here, and behind the wall a port leads to it."""

    def __init__(self, port, unix, name):
        self.folder = tempfile.mkdtemp(prefix="rh-") if unix else None
        if unix:
            self.at = os.path.join(self.folder, name)
            self._s = socket.socket(socket.AF_UNIX)
            self._s.bind(self.at)
            self.port = port
        else:
            self._s = socket.socket()
            self._s.bind(("127.0.0.1", 0))
            self.port = self._s.getsockname()[1]
            self.at = "127.0.0.1:%d" % self.port
        self.word = secrets.token_urlsafe(24)  # whoever comes through says it first: on a Mac, every program of this computer could knock here
        self._s.listen(64)
        threading.Thread(target=self._serve, daemon=True, name="rehearse-door-" + name).start()

    def door(self):
        return {"port": self.port, "socket" if self.folder else "address": self.at}

    def _serve(self):
        while True:
            try:
                s = self._s.accept()[0]
            except OSError:
                return
            threading.Thread(target=self._one, args=(s,), daemon=True).start()

    def _one(self, s):
        try:
            self.answer(s)
        except (OSError, ValueError, http.client.HTTPException):
            pass
        finally:
            try:  # somebody who was turned away may still be talking: Windows would cut them off before they have read why
                s.shutdown(socket.SHUT_WR)
                s.settimeout(0.5)
                for _ in range(64):
                    if not s.recv(65536):
                        break
            except OSError:
                pass
            s.close()

    def answer(self, s):
        raise NotImplementedError

    def close(self):
        try:
            self._s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._s.close()
        if self.folder:
            shutil.rmtree(self.folder, ignore_errors=True)


class Back(Door):
    """The other way round: from the person's browser to an app that signs in there. At the end the browser is sent to a port of this computer, and
    the app waits on the same one behind the wall, where 127.0.0.1 is another. So the port is opened here too, for as long as the app waits."""

    def __init__(self, to):
        self.to, self.listener, self.waiting, self.lock = to, None, 0, threading.Lock()
        super().__init__("back%d" % to, True, "back")

    def answer(self, s):
        if s.recv(20) != b"%d\n" % self.to:
            return
        with self.lock:
            self.waiting += 1
            if self.listener is None:
                at = socket.socket()
                try:
                    at.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    at.bind(("127.0.0.1", self.to))
                    at.listen(16)
                    at.setblocking(False)
                    self.listener = at
                except OSError:  # somebody else is signing in with the same app, and the browser belongs to them
                    at.close()
            at = self.listener
        came = None
        try:
            while at is not None and came is None:
                ready = select.select([at, s], [], [], 30)[0]
                if s in ready:  # the app has stopped waiting
                    break
                if at in ready:
                    try:
                        came = at.accept()[0]
                    except BlockingIOError:
                        pass
        except (OSError, ValueError):  # the run is over
            pass
        finally:
            with self.lock:
                self.waiting -= 1
            threading.Timer(0 if came is None else 3, self._shut).start()  # its next step can be another visit, a moment later
        if came is not None:
            came.setblocking(True)
            other = threading.Thread(target=pour, args=(s, came), daemon=True)
            other.start()
            pour(came, s)
            other.join(60)
            came.close()

    def _shut(self, over=False):
        with self.lock:
            if self.listener is not None and (over or not self.waiting):
                self.listener.close()
                self.listener = None

    def close(self):
        self._shut(True)
        super().close()


def pour(a, b):
    """What comes from one goes to the other, until it ends."""
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    try:
        b.shutdown(socket.SHUT_WR)
    except OSError:
        pass


class Tools(Door):
    """To Rehearse's tools, the same that it offers any app."""

    def __init__(self, served, unix):
        self.served = served
        super().__init__(TOOLS, unix, "tools")

    def answer(self, s):
        from .server import serve
        with s.makefile("rb") as come, s.makefile("wb") as go:
            if not hmac.compare_digest(come.readline(200).strip(), self.word.encode()):
                return
            serve(self.served, come, go)

    def command(self, python, script):
        """What the app starts to reach them."""
        return [python, "-I", "-S", script, str(self.port), self.word]


class Key(Door):
    """To the AI, with the person's own key put in on the way."""

    KEYS = ("x-api-key", "x-goog-api-key", "api-key")  # where an AI wants its key, if not as a bearer token
    HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "proxy-connection", "te", "trailer", "transfer-encoding", "upgrade", "host", "content-length",
           "expect"}

    def __init__(self, to, header, key, unix, count=None):
        """to: the AI's address. header: where its key goes (x-api-key, or authorization for a bearer token). key: None for an AI that needs none."""
        self.to, self.header, self.key, self.asked = urllib.parse.urlsplit(to.rstrip("/")), (header or "").lower(), key, 0
        super().__init__(KEY, unix, "key")

    def environment(self):
        return "http://127.0.0.1:%d" % self.port, self.word

    def answer(self, s):
        door = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 900

            def log_message(self, *a):
                pass

            def handle_any(self):
                try:
                    door.pass_on(self)
                except (OSError, http.client.HTTPException, ValueError) as e:
                    self.close_connection = True
                    door.refuse(self, 502, "Rehearse couldn't reach the AI: %s" % e)
            do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = handle_any
        Handler(s, ("127.0.0.1", 0), None)

    @staticmethod
    def refuse(h, code, why):
        data = json.dumps({"type": "error", "error": {"type": "api_error", "message": why}}).encode("utf-8")
        try:
            h.send_response(code)
            h.send_header("Content-Type", "application/json")
            h.send_header("Content-Length", str(len(data)))
            h.end_headers()
            h.wfile.write(data)
        except OSError:
            pass

    def pass_on(self, h):
        shown = (next((h.headers[k] for k in self.KEYS if h.headers.get(k)), None) or (h.headers.get("authorization") or "").partition(" ")[2]).strip()
        if not hmac.compare_digest(shown.encode("utf-8", "replace"), self.word.encode()):
            h.close_connection = True
            return self.refuse(h, 401, "This door is for the app that Rehearse has started.")
        if not h.path.startswith("/") or h.path.startswith("//"):
            return self.refuse(h, 400, "That isn't an address of the AI.")
        body = self._body(h)
        send = {k: v for k, v in h.headers.items() if k.lower() not in self.HOP and k.lower() not in self.KEYS + ("authorization", "cookie")}
        if self.key:
            send[self.header] = "Bearer " + self.key if self.header == "authorization" else self.key
        send["Host"] = self.to.netloc.rpartition("@")[2]
        self.asked += 1
        c = self._connection()
        try:
            c.request(h.command, self.to.path + h.path, body=body, headers=dict(send, **{"Content-Length": str(len(body))} if body is not None else {}))
            r = c.getresponse()
            h.send_response(r.status, r.reason)
            for k, v in r.getheaders():
                if k.lower() not in self.HOP and k.lower() != "set-cookie":
                    h.send_header(k, v)
            if h.command == "HEAD" or r.status in (204, 304):
                h.send_header("Content-Length", r.getheader("Content-Length") or "0")
                h.end_headers()
                return
            h.send_header("Transfer-Encoding", "chunked")
            h.end_headers()
            while True:
                data = r.read1(65536)  # an answer comes in pieces, and each goes on at once
                if not data:
                    break
                h.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")
                h.wfile.flush()
            h.wfile.write(b"0\r\n\r\n")
        finally:
            c.close()

    @staticmethod
    def _body(h):
        if "chunked" in (h.headers.get("transfer-encoding") or "").lower():
            out = b""
            while True:
                size = int(h.rfile.readline(100).split(b";")[0], 16)
                if size < 0 or len(out) + size > 512 * 1024 * 1024:
                    raise ValueError("that is too much at once")
                out += h.rfile.read(size)
                h.rfile.readline(10)
                if size == 0:
                    return out
        if h.headers.get("content-length") is None:
            return None
        size = int(h.headers["content-length"])
        if not 0 <= size <= 512 * 1024 * 1024:
            raise ValueError("that is too much at once")
        return h.rfile.read(size)

    def _connection(self):
        secure, host, port = self.to.scheme == "https", self.to.hostname, self.to.port or (443 if self.to.scheme == "https" else 80)
        proxy = urllib.request.getproxies().get(self.to.scheme)
        if proxy and not urllib.request.proxy_bypass(host):
            if secure:
                from .websites import _through
                c = http.client.HTTPSConnection(host, port, timeout=600, context=tls_context())
                c.sock = tls_context().wrap_socket(_through(proxy, host, port), server_hostname=host)
                c.sock.settimeout(600)
                return c
        return http.client.HTTPSConnection(host, port, timeout=600, context=tls_context()) if secure else http.client.HTTPConnection(host, port, timeout=600)


def python():
    """The Python that runs Rehearse, as a program behind the wall finds it, and the folder that it needs to see for that."""
    at = os.path.realpath(sys.executable)
    return at, [(p, p) for p in {os.path.realpath(sys.base_prefix)} if p not in ("/usr", "/")]


def leads(doors, command, folder="/run/rehearse"):
    """For Rehearse's own wall on Linux: (the command with these doors open, what it has to see for that). Each door's socket is shown in a
    folder of its own, and a small program behind the wall leads from the ports to them."""
    shown, args = [], []
    for d in doors:
        name = os.path.basename(d.folder)
        shown.append((d.folder, "%s/%s" % (folder, name)))
        args += [str(d.port), "%s/%s/%s" % (folder, name, os.path.basename(d.at))]
    at, needs = python()
    with open(os.path.join(doors[0].folder, "in.py"), "w", encoding="utf-8") as f:
        f.write(INSIDE)
    return "'%s' -I -S %s/%s/in.py %s && {\n%s\n}" % (at.replace("'", "'\\''"), folder, os.path.basename(doors[0].folder), " ".join(args), command), shown + needs

