"""A stand-in for the relay (tools/phone_relay/worker.js), with the same rules, for tests on a computer without Cloudflare's runtime.

With REHEARSE_TEST_WORKERD, the path of the `workerd` program (npm install workerd), the tests use the real relay in the real runtime instead.
"""
import base64
import functools
import hashlib
import http.server
import os
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OTHER = {"computer": "phone", "phone": "computer"}
MOST = {"computer": 12, "phone": 6}
CONFIG = """using Workerd = import "/workerd/workerd.capnp";
const config :Workerd.Config = (services = [(name = "main", worker = .relay)], sockets = [(name = "http", address = "127.0.0.1:%d", http = (), service = "main")]);
const relay :Workerd.Worker = (
  modules = [(name = "worker.js", esModule = embed "worker.js")], compatibilityDate = "2026-12-01",
  durableObjectNamespaces = [(className = "Pair", uniqueKey = "pairs", enableSql = true)], durableObjectStorage = (inMemory = void),
  bindings = [(name = "PAIRS", durableObjectNamespace = "Pair"), (name = "SITES", text = "https://elsewhere.example %s")]
);
"""


class Website:
    """Rehearse's website on this computer, with the phone's page talking to the relay of a test."""
    WAY = "wss://rehearse-phone.dennisgbay22.workers.dev"

    def __init__(self):
        me = self
        me.relay = me.WAY

        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send_head(self):
                path = self.translate_path(self.path)
                if os.path.basename(path) not in ("phone.js", "phone.html"):
                    return super().send_head()
                import io
                with open(path, encoding="utf-8") as f:
                    data = f.read().replace(me.WAY, me.relay).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/javascript" if path.endswith(".js") else "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                return io.BytesIO(data)
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=os.path.join(ROOT, "docs")))
        self.httpd.daemon_threads = True
        self.address = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Relay:
    def __new__(cls, site, port=0):
        return object.__new__(Real if os.environ.get("REHEARSE_TEST_WORKERD") and cls is Relay else cls)

    def __init__(self, site, port=0):
        self.site, self.pairs, self.lock, self.passed, self.sockets = site, {}, threading.RLock(), [], set()
        self.listener = socket.create_server(("127.0.0.1", port))
        self.port = self.listener.getsockname()[1]
        self.address = "ws://127.0.0.1:%d" % self.port
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                s, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(s,), daemon=True).start()

    def _serve(self, s):
        f = s.makefile("rb")
        try:
            first = f.readline().decode("latin-1")
            said = {}
            while True:
                line = f.readline().decode("latin-1").strip()
                if not line:
                    break
                k, _, v = line.partition(":")
                said[k.lower()] = v.strip()
            m = re.match(r"GET /1/([\w-]{22})/(computer|phone) HTTP", first)
            name, _, password = said.get("sec-websocket-protocol", "").partition(",")
            why = 404 if not m else 426 if said.get("upgrade") != "websocket" else 400 if name.strip() != "rehearse-1" or not re.fullmatch(r"[\w-]{43}", password.strip()) else 0
            if not why:
                room, side = m.groups()
                if (said.get("origin") != self.site) if side == "phone" else "origin" in said:
                    why = 403
            key = base64.b64encode(hashlib.sha1((said.get("sec-websocket-key", "") + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
            with self.lock:  # one thing at a time, as in the real one: whoever is let in hears everything from then on
                if not why:
                    pair = self.pairs.get(room)
                    if pair is None and side == "phone":
                        why = 404
                    elif pair is None:
                        pair = self.pairs[room] = {"password": password.strip(), "computer": [], "phone": []}
                    elif pair["password"] != password.strip():
                        why = 403
                    if not why and len(pair[side]) >= MOST[side]:
                        why = 429
                if not why:
                    s.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + key + b"\r\nSec-WebSocket-Protocol: rehearse-1\r\n\r\n")
                    self.sockets.add(s)
                    pair[side].append(s)
                    for x in pair[OTHER[side]]:
                        self._send(x, 1, b"here")
            if why:
                s.sendall(b"HTTP/1.1 %d No\r\nContent-Length: 0\r\nConnection: close\r\n\r\n" % why)
                return
            try:
                self._listen(f, s, room, pair, side)
            finally:
                with self.lock:
                    self.sockets.discard(s)
                    if s in pair[side]:
                        pair[side].remove(s)
                    for x in pair["phone"] if side == "computer" else ():
                        self._send(x, 1, b"gone")
        except (OSError, ValueError, struct.error):
            pass
        finally:
            f.close()
            s.close()

    def _listen(self, f, s, room, pair, side):
        have, kind = b"", 0
        while True:
            head = f.read(2)
            if len(head) < 2:
                return
            n = head[1] & 127
            n = struct.unpack(">H", f.read(2))[0] if n == 126 else struct.unpack(">Q", f.read(8))[0] if n == 127 else n
            mask = f.read(4)
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(f.read(n)))
            op = head[0] & 15
            kind = op or kind
            if op == 8:
                self._send(s, 8, data)
                return
            if op == 9:
                self._send(s, 10, data)
            if op > 2:
                continue
            have += data
            if not head[0] & 128:
                continue
            whole, have = have, b""
            with self.lock:
                if kind == 1:
                    if whole == b"ping":
                        self._send(s, 1, b"pong")
                    elif whole == b"forget" and side == "computer":
                        self.pairs.pop(room, None)
                        for x in pair["phone"]:
                            self._send(x, 1, b"forgotten")
                        for x in pair["phone"] + pair["computer"]:
                            self._send(x, 8, struct.pack(">H", 4001) + b"forgotten")
                        return
                elif len(whole) > 300 * 1024:
                    self._send(s, 8, struct.pack(">H", 1009))
                    return
                else:
                    self.passed.append((side, whole))
                    for x in pair[OTHER[side]]:
                        self._send(x, 2, whole)

    @staticmethod
    def _send(s, kind, data):
        n = len(data)
        head = bytes([128 | kind, n if n < 126 else 126 if n < 65536 else 127]) + (b"" if n < 126 else struct.pack(">H" if n < 65536 else ">Q", n))
        try:
            s.sendall(head + data)
        except OSError:
            pass

    def hang_up(self):
        """As when a network goes away."""
        with self.lock:
            for s in list(self.sockets):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def close(self):
        self.listener.close()
        self.hang_up()


class Real(Relay):
    """The relay itself, in the program that runs it at Cloudflare."""

    def __init__(self, site, port=0):
        self.site, self.passed = site, None
        with socket.create_server(("127.0.0.1", port)) as s:
            self.port = s.getsockname()[1]
        self.address, self.at = "ws://127.0.0.1:%d" % self.port, tempfile.mkdtemp(prefix="rehearse-relay-")
        shutil.copy(os.path.join(ROOT, "tools", "phone_relay", "worker.js"), self.at)
        with open(os.path.join(self.at, "config.capnp"), "w", encoding="utf-8") as f:
            f.write(CONFIG % (self.port, site))
        self._start()

    def _start(self):
        self.program = subprocess.Popen([os.environ["REHEARSE_TEST_WORKERD"], "serve", os.path.join(self.at, "config.capnp")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        until = time.time() + 20
        while time.time() < until:
            try:
                socket.create_connection(("127.0.0.1", self.port), 1).close()
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("the relay didn't start")

    def hang_up(self):
        self.program.kill()
        self.program.wait()
        self._start()

    def close(self):
        self.program.kill()
        self.program.wait()
        shutil.rmtree(self.at, ignore_errors=True)
