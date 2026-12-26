"""The way out for programs in a rehearsal: to the websites that a person has named, and to nothing else.

Behind the wall (wall.py) there is no network at all. With websites named, a program gets an HTTP proxy there, which this process serves. It
passes on encrypted connections to the named hosts and refuses everything else, also a connection that is made to a named host and then asks
for another one. What a program does on such a website can't be held back: the person decides that by naming it.
"""
from __future__ import annotations

import base64
import ipaddress
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import urllib.parse
import urllib.request

PORT, MOST = 3128, 64  # where the proxy is behind the wall; connections at once
HOST = re.compile(r"(\*\.)?([a-z0-9_]([a-z0-9_-]*[a-z0-9_])?\.)+[a-z][a-z0-9-]*[a-z0-9]", re.I)

# Runs behind the wall on Linux, where 127.0.0.1 is another one than outside: it leads from there to a socket in a folder
INSIDE = """import os, socket, sys, threading
s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1", int(sys.argv[2]))); s.listen(64)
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
while True:
    a = s.accept()[0]
    try: b = socket.socket(socket.AF_UNIX); b.connect(sys.argv[1])
    except OSError: a.close(); continue
    for x, y in ((a, b), (b, a)): threading.Thread(target=pour, args=(x, y), daemon=True).start()
"""


def read(given):
    """{host or *.host: port} from what a person wrote: registry.npmjs.org, *.pythonhosted.org npm.example.com:8443. ValueError says what is wrong."""
    out = {}
    for x in re.split(r"[\s,]+", given.strip()) if given.strip() else ():
        name = x.lower().partition("://")[2].partition("/")[0] if "://" in x else x.lower().rstrip("/")
        host, _, port = name.partition(":")
        if not HOST.fullmatch(host) or port and not (port.isdigit() and 0 < int(port) < 65536):
            raise ValueError("%s isn't a website's name, such as registry.npmjs.org or *.pythonhosted.org" % x[:100])
        out[host.rstrip(".")] = int(port or 443)
    return out


def named(host, port, sites):
    host = host.lower().rstrip(".")
    return any(port == p and (host == s or s.startswith("*.") and host.endswith(s[1:])) for s, p in sites.items())


def asks_for(hello):
    """The host that a TLS connection asks for, from its first bytes. None: it isn't one, or it doesn't say. b"": more bytes are needed."""
    body, at = b"", 0
    while True:  # its first message can come in several records
        if len(hello) < at + 5:
            return b"" if hello[:1] in (b"", b"\x16") else None
        if hello[at] != 22:
            return None
        size = int.from_bytes(hello[at + 3:at + 5], "big")
        if size > 16640:
            return None
        if len(hello) < at + 5 + size:
            return b""
        body, at = body + hello[at + 5:at + 5 + size], at + 5 + size
        if len(body) >= 4 and len(body) >= 4 + int.from_bytes(body[1:4], "big"):
            break
        if len(body) > 65536:
            return None
    try:
        if body[0] != 1:
            return None
        k = 4 + 2 + 32
        k += 1 + body[k]                                    # the session
        k += 2 + int.from_bytes(body[k:k + 2], "big")       # ciphers
        k += 1 + body[k]                                    # compression
        end = k + 2 + int.from_bytes(body[k:k + 2], "big")  # extensions
        k += 2
        while k + 4 <= end:
            kind, size = int.from_bytes(body[k:k + 2], "big"), int.from_bytes(body[k + 2:k + 4], "big")
            if kind == 0 and body[k + 6] == 0:
                n = int.from_bytes(body[k + 7:k + 9], "big")
                return body[k + 9:k + 9 + n].decode("ascii").lower() or None
            k += 4 + size
    except (IndexError, UnicodeDecodeError):
        pass
    return None


def _public(address):
    ip = ipaddress.ip_address(address.partition("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return not (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast)


class Way:
    """The proxy, for as long as one program runs."""

    def __init__(self, sites, unix):
        self.sites, self.reached, self.refused, self._lock, self._many = dict(sites), {}, {}, threading.Lock(), threading.Semaphore(MOST)
        self.folder = tempfile.mkdtemp(prefix="rh-") if unix else None
        if unix:
            self._s = socket.socket(socket.AF_UNIX)
            self._s.bind(os.path.join(self.folder, "out"))
            with open(os.path.join(self.folder, "in.py"), "w", encoding="utf-8") as f:
                f.write(INSIDE)
            self.port = PORT
        else:
            self._s = socket.socket()
            self._s.bind(("127.0.0.1", 0))
            self.port = self._s.getsockname()[1]
        self._s.listen(MOST)
        self._open = set()
        threading.Thread(target=self._serve, daemon=True, name="rehearse-way-out").start()

    def close(self):
        for s in [self._s] + list(self._open):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()
        if self.folder:
            shutil.rmtree(self.folder, ignore_errors=True)

    def behind_the_wall(self, command):
        """(the command, what it has to see to find the way, its environment)"""
        env = {k: "http://127.0.0.1:%d" % self.port for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy")}
        env.update(NO_PROXY="localhost,127.0.0.1,::1", no_proxy="localhost,127.0.0.1,::1")
        java = "-Dhttps.proxyHost=127.0.0.1 -Dhttps.proxyPort=%d" % self.port
        env.update(MAVEN_OPTS=java, GRADLE_OPTS=java)
        if not self.folder:
            return command, [], env
        python = os.path.realpath(sys.executable)
        shown = [(self.folder, "/run/rehearse")] + [(p, p) for p in {os.path.realpath(sys.base_prefix)} if p not in ("/usr", "/")]
        return "'%s' -I -S /run/rehearse/in.py /run/rehearse/out %d && {\n%s\n}" % (python.replace("'", "'\\''"), self.port, command), shown, env

    def _serve(self):
        while True:
            try:
                s = self._s.accept()[0]
            except OSError:
                return
            threading.Thread(target=self._one, args=(s,), daemon=True).start()

    def _count(self, where, name):
        with self._lock:
            if len(where) < 50 or name in where:
                where[name] = where.get(name, 0) + 1

    def _one(self, s):
        out = None
        with self._many:
            self._open.add(s)
            try:
                s.settimeout(30)
                out = self._passes(s)
                if out is not None:
                    self._pour(s, out)
            except (OSError, ValueError):
                pass
            finally:
                for x in (s, out):
                    if x is not None:
                        self._open.discard(x)
                        x.close()

    def _passes(self, s):
        """A connection to the website that is asked for, once it is sure that it is one of those named."""
        head = b""
        while b"\r\n\r\n" not in head:
            data = s.recv(4096)
            if not data or len(head) > 65536:
                return None
            head += data
        head, _, more = head.partition(b"\r\n\r\n")
        found = re.match(rb"CONNECT \[?([A-Za-z0-9._:-]+?)\]?:(\d{1,5}) HTTP/1\.[01]\r?\n?", head + b"\r\n")
        if not found:
            words = head.split(b"\r\n")[0].split(b" ")
            asked = urllib.parse.urlsplit(words[1].decode("ascii", "replace")).hostname if len(words) > 2 else None
            return self._no(s, "%s without encryption" % (asked or "a website"), "Only encrypted connections (https) are passed on.")
        host, port = found.group(1).decode("ascii").lower(), int(found.group(2))
        if not named(host, port, self.sites):
            return self._no(s, host if port == 443 else "%s:%d" % (host, port), "Programs here may only reach %s." % ", ".join(sorted(self.sites)))
        try:
            out = _connect(host, port)
        except (OSError, ValueError) as e:
            s.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n%s\n" % str(e).encode("utf-8", "replace"))
            return None
        try:
            s.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
            wants = asks_for(more)
            while wants == b"":  # the host inside the encrypted connection must be the same: many sites share one address
                data = s.recv(16384)
                if not data:
                    raise OSError("it hung up")
                more += data
                wants = asks_for(more)
            if wants != host.rstrip("."):
                self._count(self.refused, "%s, which asked for %s" % (host, wants) if wants else "%s, but not with ordinary https" % host)
                raise OSError("another host")
            out.sendall(more)
        except OSError:
            out.close()
            return None
        self._count(self.reached, host)
        return out

    def _no(self, s, name, why):
        self._count(self.refused, name)
        text = ("Rehearse: %s\n" % why).encode("utf-8")
        s.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(text) + text)
        return None

    def _pour(self, a, b):
        self._open.add(b)
        for x in (a, b):
            x.settimeout(600)

        def one_way(x, y):
            try:
                while True:
                    data = x.recv(65536)
                    if not data:
                        break
                    y.sendall(data)
            except OSError:
                pass
            for z in (x, y):
                try:
                    z.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        t = threading.Thread(target=one_way, args=(b, a), daemon=True)
        t.start()
        one_way(a, b)
        t.join()


def _connect(host, port):
    """A connection to this host, through the proxy that this computer is set to use, if there is one."""
    proxy = urllib.request.getproxies().get("https")
    if proxy and not urllib.request.proxy_bypass(host):
        p = urllib.parse.urlsplit(proxy if "://" in proxy else "http://" + proxy)
        if p.scheme != "http":
            raise ValueError("this computer's proxy (%s) isn't one that programs can go through" % p.scheme)
        s = socket.create_connection((p.hostname, p.port or 80), 30)
        try:
            key = base64.b64encode(urllib.parse.unquote("%s:%s" % (p.username, p.password or "")).encode()).decode() if p.username else ""
            s.sendall(("CONNECT %s:%d HTTP/1.1\r\nHost: %s:%d\r\n%s\r\n" % (host, port, host, port, "Proxy-Authorization: Basic %s\r\n" % key if key else "")).encode("ascii"))
            answer = b""
            while b"\r\n\r\n" not in answer:
                data = s.recv(1)  # not one byte of what comes after it
                if not data or len(answer) > 65536:
                    raise OSError("this computer's proxy hung up")
                answer += data
            if not re.match(rb"HTTP/1\.[01] 200\b", answer):
                raise OSError("this computer's proxy said: %s" % answer.split(b"\r\n")[0].decode("ascii", "replace"))
            return s
        except BaseException:
            s.close()
            raise
    for family, kind, proto, _, address in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        if not _public(address[0]):
            raise ValueError("%s leads to this computer itself" % host)
        s = socket.socket(family, kind, proto)
        s.settimeout(30)
        try:
            s.connect(address)
            return s
        except OSError as e:
            s.close()
            last = e
    raise last
