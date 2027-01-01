"""Approve from your phone.

A phone is paired once, with a code from the review page (or from the terminal, `rehearse phone`): its camera reads it, or the person opens it as a
link or types it. Then both show a number, and the person says whether it is the same. From then on that phone can open the same review page
wherever it is, as long as Rehearse is open on the computer, and it can be told when something waits.

The two never reach each other directly. Both connect to a relay on the internet (tools/phone_relay/), which passes sealed messages between them.
The key to the messages is agreed during the pairing (Diffie-Hellman) and never travels, so the relay can't read a message, change one unnoticed or
make one up, and it keeps none. The code only brings the two together: whoever sees it learns nothing, and whoever uses it first shows another
number. The page that the phone shows comes from Rehearse's website, not from the relay.

What a phone may ask for is what the review page needs to show the changes and to decide about them (MAY). Settings, keys and passwords stay on
the computer. An answer goes to the question of one moment: a message that somebody recorded and sends again later is of no use.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import os
import platform
import queue
import re
import secrets
import selectors
import socket
import struct
import threading
import time
import urllib.parse
import urllib.request

from . import __version__, plans, push
from .core import LOCAL_HOSTS, atomic_write, patiently, tls_context, visible

SITE = "https://dennisgbay22-rgb.github.io/rehearse/"
RELAY = "wss://rehearse-phone.dennisgbay22.workers.dev"
PIECE = 256 * 1024  # what goes into one sealed message; the relay takes a little more
MOST = 12 * 1024 * 1024  # of one answer
TIME_TO_PAIR = 300
NOW = re.compile(rb'"now": [0-9.]+')  # the clock in what the page is told, which moves when nothing else does
WATCHED = 12  # seconds until an alert looks again whether somebody still has the page open
QUIET = 45  # seconds without a word, before asking whether the relay is still there
MAY = {"GET": ("/api/changes", "/api/check", "/api/working", "/api/run", "/api/picture"),
       "POST": ("/api/apply", "/api/decline", "/api/discard", "/api/undo", "/api/stop", "/api/hurry", "/api/advise", "/api/whatif", "/api/passkey")}


def b64(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


# the seal

class Seal:
    """What two who share a secret need to talk in private. Each direction has its own keys, and so have alerts.

    A message is hidden under a key stream as long as itself, which HKDF-SHA-256 (RFC 5869) makes of the key and a random number, and then signed
    with HMAC-SHA-256 over all of it. Both are in Python and in every browser, and are fast there.
    """

    def __init__(self, secret, me):
        def make(what):
            return hmac.new(secret, b"rehearse phone 1: " + what, hashlib.sha256).digest()
        self.room, self.password, self._make = b64(make(b"room")[:16]), b64(make(b"password")), make
        self._keys = {(way, what): (make(b"%s %s, hide" % (what, way)), make(b"%s %s, sign" % (what, way)))
                      for way in (b"to phone", b"to computer") for what in (b"message", b"alert")}
        self._out, self._in = (b"to phone", b"to computer") if me == "computer" else (b"to computer", b"to phone")

    def number(self, salt):
        """The number that both show, so that a person sees whether it is really these two."""
        n = int.from_bytes(self._make(b"number " + salt)[:8], "big") % 1000000
        return "%03d %03d" % (n // 1000, n % 1000)

    def close(self, data, what=b"message"):
        hide, sign = self._keys[self._out, what]
        nonce = secrets.token_bytes(24)
        text = _under(hide, nonce, data)
        return nonce + text + hmac.new(sign, nonce + text, hashlib.sha256).digest()

    def open(self, sealed, what=b"message"):
        """What it says, or None when it isn't from the other side."""
        hide, sign = self._keys[self._in, what]
        if len(sealed) < 56 or not hmac.compare_digest(sealed[-32:], hmac.new(sign, sealed[:-32], hashlib.sha256).digest()):
            return None
        return _under(hide, sealed[:24], sealed[24:-32])


def _under(key, nonce, data):
    first, stream = hmac.digest(nonce, key, "sha256"), []
    for piece in range(-(-len(data) // 8160)):  # what HKDF gives at once
        t, about = b"", piece.to_bytes(4, "big")
        for i in range(1, 1 + min(255, -(-(len(data) - 8160 * piece) // 32))):
            t = hmac.digest(first, t + about + bytes((i,)), "sha256")
            stream.append(t)
    return (int.from_bytes(data, "big") ^ int.from_bytes(b"".join(stream)[:len(data)], "big")).to_bytes(len(data), "big")


def packed(head, body=b""):
    return json.dumps(head, separators=(",", ":")).encode("utf-8") + b"\n" + body


def unpacked(data):
    head, _, body = data.partition(b"\n")
    head = json.loads(head.decode("utf-8"))
    if not isinstance(head, dict):
        raise ValueError("not an object")
    return head, body


# the way there

class Gone(OSError):
    """The relay isn't there, doesn't want us, or has hung up."""

    def __init__(self, text, status=0):
        super().__init__(text)
        self.status = status


class Line:
    """A connection to the relay that stays open (a WebSocket, RFC 6455). One thread listens; any may send."""

    def __init__(self, relay, room, password, timeout=20):
        u = urllib.parse.urlsplit(relay)
        safe, host = u.scheme == "wss", u.hostname
        if u.scheme not in ("ws", "wss") or not host or (not safe and host not in LOCAL_HOSTS):
            raise Gone("the relay's address must begin with wss://")
        port = u.port or (443 if safe else 80)
        kind, more = (http.client.HTTPSConnection, {"context": tls_context()}) if safe else (http.client.HTTPConnection, {})
        proxy = urllib.request.getproxies().get("https") if safe and not urllib.request.proxy_bypass(host) else None
        try:
            if proxy:
                p = urllib.parse.urlsplit(proxy if "://" in proxy else "http://" + proxy)
                who = "%s:%s" % (urllib.parse.unquote(p.username), urllib.parse.unquote(p.password or "")) if p.username else None
                c = kind(p.hostname, p.port or 80, timeout=timeout, **more)
                c.set_tunnel(host, port, {"Proxy-Authorization": "Basic " + base64.b64encode(who.encode("utf-8")).decode("ascii")} if who else {})
            else:
                c = kind(host, port, timeout=timeout, **more)
            c.connect()
        except (OSError, http.client.HTTPException) as e:
            raise Gone(str(e)) from None
        self.sock, self._have, self._part = c.sock, b"", b""
        self._sends, (self._wake, self._waker) = queue.Queue(), socket.socketpair()
        self._wake.setblocking(False)
        try:
            self._shake_hands(host if port in (80, 443) else "%s:%d" % (host, port), "%s/1/%s/computer" % (u.path.rstrip("/"), room), password)
        except (OSError, http.client.HTTPException) as e:
            self.close()
            raise e if isinstance(e, Gone) else Gone(str(e)) from None

    def _shake_hands(self, host, path, password, more=""):
        key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        self.sock.sendall(("GET %s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n"
                           "Sec-WebSocket-Protocol: rehearse-1, %s\r\nUser-Agent: rehearse/%s\r\n%s\r\n" % (path, host, key, password, __version__, more)).encode("ascii"))
        while b"\r\n\r\n" not in self._have:
            more = self.sock.recv(4096)
            if not more or len(self._have) > 65536:
                raise Gone("the relay hung up")
            self._have += more
        head, _, self._have = self._have.partition(b"\r\n\r\n")
        first, *lines = head.decode("latin-1").split("\r\n")
        said = {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in lines)}
        status = first.split(" ")[1] if " " in first else ""
        if status != "101":
            raise Gone("the relay answered %s" % first[:80], int(status) if status.isdigit() else 0)
        good = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()).decode("ascii")
        if said.get("sec-websocket-accept") != good:
            raise Gone("that isn't a relay")

    def send(self, message=""):
        """bytes: a sealed message. A text is for the relay itself. Nothing: only look again at what there is to do."""
        self._sends.put(message)
        try:
            self._waker.send(b"x")
        except OSError:
            pass

    def _frame(self, kind, data):
        mask = secrets.token_bytes(4)
        n = len(data)
        head = bytes([0x80 | kind, 0x80 | (n if n < 126 else 126 if n < 65536 else 127)])
        head += b"" if n < 126 else struct.pack(">H" if n < 65536 else ">Q", n)
        times = (mask * (n // 4 + 1))[:n]
        self.sock.sendall(head + mask + (int.from_bytes(data, "big") ^ int.from_bytes(times, "big")).to_bytes(n, "big"))

    def _next(self):
        """The next frame that has arrived whole, or None."""
        have = self._have
        if len(have) < 2:
            return None
        n, at = have[1] & 127, 2
        if n > 125:
            size = 2 if n == 126 else 8
            if len(have) < 2 + size:
                return None
            n, at = int.from_bytes(have[2:2 + size], "big"), 2 + size
        if n > MOST:
            raise Gone("a message that is too large")
        if len(have) < at + n:
            return None
        self._have = have[at + n:]
        return have[0], have[at:at + n]

    def listen(self, tick=None):
        """Each message, bytes or str, for as long as the connection holds. tick() is called now and then, and ends it by returning True."""
        with selectors.DefaultSelector() as s:
            s.register(self.sock, selectors.EVENT_READ, "relay")
            s.register(self._wake, selectors.EVENT_READ, "us")
            heard = asked = time.monotonic()
            while True:
                frame = self._next()
                while frame:
                    heard = time.monotonic()
                    first, data = frame
                    kind = first & 15
                    if kind == 8:
                        raise Gone("the relay hung up", int.from_bytes(data[:2], "big") if len(data) > 1 else 0)
                    if kind == 9:
                        self._frame(10, data)
                    elif kind < 3:
                        self._part += data
                        self._kind = kind or self._kind
                        if first & 128:
                            whole, self._part = self._part, b""
                            if self._kind == 1:
                                whole = whole.decode("utf-8", "replace")
                            if whole != "pong":
                                yield whole
                    frame = self._next()
                while True:
                    try:
                        m = self._sends.get_nowait()
                    except queue.Empty:
                        break
                    if m:
                        self._frame(1 if isinstance(m, str) else 2, m.encode("utf-8") if isinstance(m, str) else m)
                if tick and tick():
                    return
                waiting = getattr(self.sock, "pending", lambda: 0)()
                ready = ["relay"] if waiting else [k.data for k, _ in s.select(5)]
                if "us" in ready:
                    try:
                        self._wake.recv(4096)
                    except OSError:
                        pass
                if "relay" in ready:
                    try:
                        more = self.sock.recv(65536)
                    except socket.timeout:
                        more = None  # only a part of what TLS needs has arrived
                    if more == b"":
                        raise Gone("the relay hung up")
                    self._have += more or b""
                now = time.monotonic()
                if now - heard > 2 * QUIET:
                    raise Gone("no word from the relay")
                if now - max(heard, asked) > QUIET:
                    asked = now
                    self._frame(1, b"ping")

    def last(self, word):
        """One more word for the relay, and nothing after it. Then wait until it hangs up: a connection that is closed while something unread is in it can
        take what was said last along with it."""
        self._frame(1, word)
        until = time.monotonic() + 3
        while time.monotonic() < until:
            frame = self._next()
            if frame and frame[0] & 15 == 8:
                return
            if not frame:
                self.sock.settimeout(max(0.1, until - time.monotonic()))
                more = self.sock.recv(65536)
                if not more:
                    return
                self._have += more

    def close(self):
        for s in (self.sock, self._wake, self._waker):
            try:
                s.close()
            except OSError:
                pass


def relay():
    """Where the relay is. A company can run one of its own."""
    return (os.environ.get("REHEARSE_PHONE_RELAY") or RELAY).rstrip("/")


# which phones there are

class Book:
    """The phones that this computer trusts, in a file that only this user may read."""

    def __init__(self, home):
        self.path, self._lock = os.path.join(home, "phones.json"), threading.RLock()

    def mark(self):
        try:
            s = os.stat(self.path)
            return s.st_mtime_ns, s.st_size
        except OSError:
            return None

    def read(self):
        try:
            with patiently(open, self.path, "rb") as f:
                found = json.loads(f.read().decode("utf-8"))
            return found if isinstance(found, dict) and isinstance(found.get("phones"), list) else {"phones": []}
        except (OSError, ValueError):
            return {"phones": []}

    def _write(self, found):
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        atomic_write(self.path, json.dumps(found, indent=1).encode("utf-8"))

    def phones(self):
        return self.read()["phones"]

    def add(self, name, key):
        phone = {"id": secrets.token_hex(4), "name": name, "key": b64(key), "added": time.time()}
        with self._lock:
            found = self.read()
            found["phones"].append(phone)
            self._write(found)
        return phone

    def change(self, id_, **new):
        with self._lock:
            found = self.read()
            for p in found["phones"]:
                if p["id"] == id_:
                    p.update(new)
                    self._write(found)
                    return p
        return None

    def remove(self, id_):
        with self._lock:
            found = self.read()
            gone = [p for p in found["phones"] if p["id"] == id_]
            found["phones"] = [p for p in found["phones"] if p["id"] != id_]
            self._write(found)
        return gone[0] if gone else None

    def push_key(self):
        """This computer's own key for sending alerts, by which a phone's push service knows it."""
        with self._lock:
            found = self.read()
            if not found.get("push_key"):
                found["push_key"] = b64(push.new_key())
                self._write(found)
        return unb64(found["push_key"])


def forget_at_relay(key):
    """Tell the relay that this pair is no more. It would forget it by itself later."""
    seal = Seal(unb64(key), "computer")
    try:
        line = Line(relay(), seal.room, seal.password, timeout=8)
        try:
            line.last(b"forget")
        finally:
            line.close()
    except OSError:
        pass


LETTERS = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # none that look like another


def new_code():
    return "".join(secrets.choice(LETTERS) for _ in range(8))


def from_code(code):
    """The secret for the first few messages, which only bring the two together."""
    return hashlib.sha256(b"rehearse code 1: " + code.encode("ascii")).digest()


def agreed(mine, theirs, phones, computers, salt):
    """The key that the two have from now on: what only they can work out, tied to everything that was said on the way."""
    return hmac.digest(push._shared(mine, theirs), b"rehearse pairing 1" + phones + computers + salt, "sha256")


def cleaned(name):
    return visible(" ".join(str(name or "").split()))[:40] or "A phone"


class Pairing:
    """One try at pairing a phone. Its code works once, and for five minutes."""

    def __init__(self, book, done=lambda phone: None):
        self.book, self.done = book, done
        self.code, self.until = new_code(), time.time() + TIME_TO_PAIR
        self.state, self.name, self.number, self.why = "waiting", "", "", ""
        self._seal, self._line, self._key, self._salt, self._mine = Seal(from_code(self.code), "computer"), None, None, secrets.token_bytes(32), push.new_key()
        self._commit, self._hello = None, None
        self.page = "%sphone.html" % (os.environ.get("REHEARSE_PHONE_SITE") or SITE)
        self.address, self.typed = "%s#1.%s" % (self.page, self.code), "%s-%s" % (self.code[:4], self.code[4:])
        threading.Thread(target=self._run, daemon=True, name="rehearse-pairing").start()

    def _say(self, head):
        self._line.send(self._seal.close(packed(head)))

    def _over(self):
        if self.state in ("waiting", "number") and time.time() > self.until:
            self.state, self.why = "over", "The time was up."
        return self.state not in ("waiting", "number")

    def _run(self):
        """Twice, if need be: a phone's network can take a moment, and so can ours."""
        while not self._over():
            try:
                self._line = Line(relay(), self._seal.room, self._seal.password)
                self.why = ""
            except OSError as e:
                self.why = "Rehearse's relay can't be reached (%s)." % e
                time.sleep(3)
                continue
            try:
                for m in self._line.listen(self._over):
                    if isinstance(m, bytes):
                        self._hear(m)
                self._line.last(b"forget")
            except (OSError, ValueError, KeyError) as e:
                if self._commit and self.state == "waiting":  # half-way through, nobody could be sure who is on the other side now
                    self.state, self.why = "over", str(e)
            finally:
                self._line.close()
            while self.state == "number" and not self._over():  # all that is left is what the person says, and the phone finds that out by itself
                time.sleep(0.2)

    def _hear(self, sealed):
        said = self._seal.open(sealed)
        if said is None:
            return
        head, _ = unpacked(said)
        if head.get("ask") == "pair" and self._commit is None:  # it says which key it will show, before it sees ours, so that nobody can look for a fitting one
            self._commit, self.name, self._hello = unb64(str(head["commit"])), cleaned(head.get("name")), str(head["id"])
            self._say({"id": self._hello, "salt": b64(self._salt), "key": b64(push.public(self._mine))})
        elif head.get("ask") == "key" and self._commit and self._key is None and str(head.get("id")) == self._hello:
            theirs = unb64(str(head["key"]))
            if not hmac.compare_digest(hashlib.sha256(theirs).digest(), self._commit):
                self.state, self.why = "over", "That wasn't the phone that asked first."
                return
            self._key = agreed(self._mine, theirs, theirs, push.public(self._mine), self._salt)
            self.number, self.state = Seal(self._key, "computer").number(self._salt), "number"
            self.until = max(self.until, time.time() + 120)

    def answer(self, yes):
        """What the person says to the number."""
        if self.state != "number":
            return
        if yes:
            phone = self.book.add(self.name, self._key)
            self._say({"id": self._hello, "paired": True, "computer": platform.node()})
            self.state = "done"
            self.done(phone)
        else:
            self._say({"id": self._hello, "paired": False})
            self.state, self.why = "over", "That was somebody else's phone. It has nothing. Try again with a new code."
        self._line.send()  # so that it looks again at once

    def cancel(self):
        if self.state in ("waiting", "number"):
            if self.state == "number":
                self._say({"id": self._hello, "paired": False})
            self.state = "over"
            if self._line:
                self._line.send()


# a rehearsal, and the phones that may look at it

class Phones:
    """Keeps a line open for each phone of this computer, and answers them, for one rehearsal."""

    def __init__(self, session):
        self.s, self.book, self.lines, self.pairing = session, Book(session.home), {}, None
        self._closed, self._lock, self._again = threading.Event(), threading.Lock(), threading.Event()
        threading.Thread(target=self._watch, daemon=True, name="rehearse-phones").start()

    def allowed(self):
        return plans.includes(self.s.tier(False), "phone")

    def _watch(self):
        """Another rehearsal, or the terminal, can pair or remove a phone at any time."""
        before = 0
        while not self._closed.is_set():
            now = self.book.mark()
            if now != before:
                before = now
                for p in self.book.phones() if now else ():
                    with self._lock:
                        if p["id"] not in self.lines:
                            self.lines[p["id"]] = None
                            threading.Thread(target=self._keep, args=(p,), daemon=True, name="rehearse-phone").start()
            self._again.wait(15)
            self._again.clear()

    def _known(self, phone):
        return any(p["id"] == phone["id"] for p in self.book.phones())

    def _keep(self, phone):
        """The line for one phone, again and again until the phone is removed or this rehearsal ends."""
        seal, wait = Seal(unb64(phone["key"]), "computer"), 2
        try:
            while not self._closed.is_set() and self._known(phone):
                if not self.allowed():
                    self._closed.wait(60)
                    continue
                at = time.time()
                try:
                    line = Line(relay(), seal.room, seal.password)
                except OSError:
                    line = None
                if line:
                    try:
                        self._serve(phone, seal, line)
                    except (OSError, ValueError):
                        pass
                    finally:
                        self.lines[phone["id"]] = None
                        line.close()
                wait = 2 if time.time() - at > 60 else min(60, wait * 2)
                self._closed.wait(wait * (0.7 + secrets.randbelow(60) / 100))
        finally:
            with self._lock:
                self.lines.pop(phone["id"], None)

    def _serve(self, phone, seal, line):
        me, seen, busy = secrets.token_urlsafe(16), set(), threading.BoundedSemaphore(8)
        self.lines[phone["id"]] = line
        looked = [self.book.mark()]

        def over():
            if self._closed.is_set():
                return True
            now = self.book.mark()
            if now != looked[0]:
                looked[0] = now
                return not self._known(phone)
            return len(seen) > 50000  # a new line, and so a new name, before this gets too long

        def answer(head, body):
            try:
                self._answer(phone, seal, line, me, head, body)
            except Exception as e:  # noqa: BLE001 - whatever a phone asks, the rehearsal goes on
                self._reply(seal, line, {"id": head.get("id"), "from": me, "status": 500}, json.dumps({"error": str(e)}).encode("utf-8"))
            finally:
                busy.release()

        for m in line.listen(over):
            said = seal.open(m) if isinstance(m, bytes) else None
            if said is None:
                continue
            head, body = unpacked(said)
            if head.get("ask") != "who":  # that one is a question to all, and changes nothing
                if head.get("to") != me or head.get("id") in seen or not isinstance(head.get("id"), str):
                    continue
                seen.add(head["id"])
            busy.acquire()
            threading.Thread(target=answer, args=(head, body), daemon=True, name="rehearse-phone-answer").start()

    @staticmethod
    def _reply(seal, line, head, body=b""):
        parts = max(1, -(-len(body) // PIECE))
        for i in range(parts):
            line.send(seal.close(packed(dict(head, part=i, parts=parts) if parts > 1 else head, body[i * PIECE:(i + 1) * PIECE])))

    def _answer(self, phone, seal, line, me, head, body):
        back = {"id": head.get("id"), "from": me}
        if head.get("ask") == "who":
            return self._reply(seal, line, back, json.dumps(dict(self.about(), push=b64(push.public(self.book.push_key())))).encode("utf-8"))
        if head.get("ask") == "push":  # where this phone wants its alerts, or that it wants none
            to = json.loads(body.decode("utf-8")) if body else None
            self.book.change(phone["id"], push=push.checked(to) if to else None)
            return self._reply(seal, line, dict(back, status=200), b"{}")
        if head.get("ask") == "leave":  # the person took this computer off the phone
            self._reply(seal, line, dict(back, status=200), b"{}")
            self.book.remove(phone["id"])
            return line.send()
        method, path = head.get("ask"), str(head.get("path") or "")
        if urllib.parse.urlsplit(path).path not in MAY.get(method, ()):
            return self._reply(seal, line, dict(back, status=403), json.dumps({"error": "That can only be done on the computer itself."}).encode("utf-8"))
        status, text = self._ask_the_page(method, path, body, phone)
        mark = b64(hashlib.sha256(NOW.sub(b"", text)).digest())
        if status == 200 and head.get("have") == mark:  # nothing new since that phone asked last
            return self._reply(seal, line, dict(back, status=200, same=True, now=time.time()))
        return self._reply(seal, line, dict(back, status=status, mark=mark), text)

    def _ask_the_page(self, method, path, body, phone):
        """What the page on this computer would be told."""
        review = self.s.review
        c = http.client.HTTPConnection("127.0.0.1", review.port, timeout=600)
        try:
            c.request(method, path, body if method == "POST" else None, {
                "X-Rehearse-Key": review.key, "X-Rehearse-Phone": urllib.parse.quote(phone["name"]), "Content-Type": "application/json"})
            r = c.getresponse()
            text = r.read(MOST + 1)
            return (r.status, text) if len(text) <= MOST else (413, b'{"error": "This is too much for a phone. Look at it on the computer."}')
        finally:
            c.close()

    def about(self):
        """What a phone shows before the changes themselves are there."""
        return {"computer": platform.node(), "folder": os.path.basename(self.s.root) or self.s.root, "version": __version__,
                "agent": self.s.state.get("agent") or "", "waiting": len(self.s._waiting()), "session": self.s.state["session"]}

    def tell(self, alert, again=0):
        """An alert to each phone that wants them. While somebody has the page open on one it waits, and comes if they put it away without deciding."""
        if again and (self._closed.is_set() or not self.s._waiting()):
            return
        if self.s.review.watched("phone"):
            if again < 60 and alert["event"] in ("waiting", "asked", "escalated"):
                later = threading.Timer(WATCHED, self.tell, (alert, again + 1))
                later.daemon = True
                later.start()
            return
        for p in self.book.phones():
            if not p.get("push") or not self.allowed():
                continue
            seal = Seal(unb64(p["key"]), "computer")
            text = json.dumps({"title": alert["title"][:120], "lines": [x[:160] for x in alert["lines"][:7]], "where": alert["where"][:120]}).encode("utf-8")
            try:
                gone = push.send(p["push"], (seal.room + b64(seal.close(text, b"alert"))).encode("ascii"), self.book.push_key(), soon=alert["event"] in (
                    "asked", "escalated", "failed", "unknown", "approved"))
                if gone:
                    self.book.change(p["id"], push=None)
            except (OSError, ValueError):
                continue

    # what the review page's own part about phones asks

    def show(self):
        """For the page on this computer."""
        p = self.pairing
        now = {"phones": [{"id": x["id"], "name": x["name"], "added": x["added"], "alerts": bool(x.get("push")), "here": bool(self.lines.get(x["id"]))} for x in self.book.phones()]}
        if not self.allowed():
            now["missing"] = plans.offer("phone")
        elif now["phones"] and not plans.includes(self.s.tier(False), "phones"):
            now["one"] = plans.offer("phones")
        if p:
            from . import qr
            now["pairing"] = {"state": p.state, "why": p.why, "name": p.name, "number": p.number, "left": max(0, round(p.until - time.time()))}
            if p.state == "waiting":
                now["pairing"].update(code=["".join("1" if x else "0" for x in row) for row in qr.code(p.address)], address=p.address, typed=p.typed, page=p.page.split("://", 1)[-1])
        return now

    def do(self, what):
        do = str(what.get("do") or "")
        if do == "pair":
            plans.require(self.s.tier(), "phone")
            if self.book.phones():
                plans.require(self.s.tier(), "phones")
            if self.pairing:
                self.pairing.cancel()
            self.pairing = Pairing(self.book, lambda phone: self._again.set())
        elif do in ("yes", "no") and self.pairing:
            self.pairing.answer(do == "yes")
        elif do == "cancel" and self.pairing:
            self.pairing.cancel()
            self.pairing = None
        elif do == "remove":
            gone = self.book.remove(str(what.get("id") or ""))
            if gone:
                threading.Thread(target=forget_at_relay, args=(gone["key"],), daemon=True, name="rehearse-forget").start()
        return self.show()

    def close(self):
        self._closed.set()
        self._again.set()
        for line in list(self.lines.values()):
            if line:
                line.send()
