"""Approving from a phone: the seal, the code for the camera, the alerts, and the whole way through a relay.

The phone is played by a program here that speaks as docs/assets/phone.js does. The page itself, in real browsers, is tested at the end.
"""
import hashlib
import http.server
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import ROOT, RehearseCase  # noqa: E402
from standin_relay import Relay, Website  # noqa: E402
from test_browser import BROWSER, REQUIRED, WAIT, sync_playwright  # noqa: E402

from rehearse import phone, push, qr  # noqa: E402

SITE = "http://127.0.0.1:1"


def until(true, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        got = true()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError("it didn't happen within %d seconds" % seconds)


class PhoneLine(phone.Line):
    """The same connection, from the other side."""
    origin = SITE

    def _shake_hands(self, host, path, password, more=""):
        super()._shake_hands(host, path.replace("/computer", "/phone"), password, "Origin: %s\r\n" % self.origin)


class Phone:
    """What a phone does, without its screen."""

    def __init__(self, relay, secret):
        self.relay, self.secret, self.answers, self.words, self.over = relay, secret, {}, [], False
        self.seal = phone.Seal(secret, "phone")
        self.dial()

    def dial(self):
        self.line = PhoneLine(self.relay, self.seal.room, self.seal.password)
        threading.Thread(target=self._listen, args=(self.line,), daemon=True).start()

    def _listen(self, line):
        try:
            for m in line.listen():
                if isinstance(m, str):
                    self.words.append(m)
                    continue
                head, body = phone.unpacked(self.seal.open(m))
                self.answers.setdefault(head["id"], []).append((head, body))
        except OSError:
            self.over = True

    def send(self, head, body=b""):
        head = dict(head, id=head.get("id") or phone.b64(os.urandom(16)))
        sealed = self.seal.close(phone.packed(head, body))
        self.line.send(sealed)
        return head["id"], sealed

    def ask(self, head, body=b"", seconds=15):
        n, _ = self.send(head, body)
        until(lambda: self.whole(n), seconds)
        head, _ = self.answers[n][0]
        return head, b"".join(b for _, b in sorted(self.answers[n], key=lambda x: x[0].get("part", 0)))

    def whole(self, n):
        return n in self.answers and len(self.answers[n]) >= self.answers[n][0][0].get("parts", 1)

    def who(self):
        head, body = self.ask({"ask": "who"})
        return dict(json.loads(body), line=head["from"])

    def call(self, path, body=None, to=None, **more):
        head, text = self.ask(dict({"ask": "GET" if body is None else "POST", "to": to or self.at, "path": path}, **more), b"" if body is None else json.dumps(body).encode())
        return head, json.loads(text) if text else None

    def close(self):
        self.line.close()


class TheSeal(unittest.TestCase):

    def test_only_the_two_can_read_it_and_only_in_one_direction(self):
        one, other, third = phone.Seal(b"k" * 32, "computer"), phone.Seal(b"k" * 32, "phone"), phone.Seal(b"l" * 32, "phone")
        for size in (0, 1, 31, 32, 33, 8160, 8161, 300000):
            data = os.urandom(size)
            self.assertEqual(other.open(one.close(data)), data)
            self.assertEqual(one.open(other.close(data)), data)
        m = one.close(b"apply it")
        self.assertNotIn(b"apply", m)
        self.assertNotEqual(m, one.close(b"apply it"))
        for wrong in (one.open(m), third.open(m), other.open(m, b"alert"), other.open(m[:-1]), other.open(m[1:]), other.open(b""), *(
                other.open(m[:i] + bytes((m[i] ^ 1,)) + m[i + 1:]) for i in range(len(m)))):
            self.assertIsNone(wrong)

    def test_it_stays_the_same_in_every_version(self):
        """A phone that was paired long ago, with its page from the website, has to go on understanding this."""
        s = phone.Seal(bytes(range(32)), "phone")
        self.assertEqual((s.room, s.password, s.number(b"salt")), ("lRsq-kcSHTAxvlGlG5YqaQ", "As6mBEzX9H7OnIYDb1DKYXulG9hUJna8tm9HiOym_ag", "428 436"))
        self.assertEqual(phone._under(b"k" * 32, b"n" * 24, bytes(8200))[-8:].hex(), "30acf4a10c13954b")
        self.assertEqual(s.open(phone.unb64("AAECAwQFBgcICQoLDA0ODxAREhMUFRYXfjEOxaazMBe60lFYn2t0LNd8boTDjMYVrISzW_mCXTaBqlHIWA")), b"hello")


class TheWords(unittest.TestCase):
    @unittest.skipUnless(os.path.exists(os.path.join(ROOT, "claude-plugin", ".claude-plugin", "plugin.json")), "stands beside an installed copy, which has no plugin")
    def test_the_plugin_names_every_place_that_it_goes_to(self):
        with open(os.path.join(ROOT, "claude-plugin", ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
            hosts = json.load(f)["network"]["hosts"]
        self.assertIn(phone.RELAY.split("//")[1], hosts)
        for service in push.SERVICES:
            self.assertTrue(service in hosts or "*." + service in hosts, service)


class TheCode(unittest.TestCase):

    def test_a_camera_can_read_it(self):
        """Compared once with two known libraries and read by a third. From then on it only has to stay as it was."""
        self.assertEqual(hashlib.sha256(repr(qr.code("https://dennisgbay22-rgb.github.io/rehearse/phone.html#1.abcdefghijklmnopqrstuv")).encode()).hexdigest()[:16], "3b04d16beb318f65")
        self.assertEqual([len(qr.code("x" * n)) for n in (1, 14, 15, 26, 27, 42, 43, 62, 63, 84, 85, 106, 107, 122, 123, 152, 153, 180, 181, 213)],
                         [21, 21, 25, 25, 29, 29, 33, 33, 37, 37, 41, 41, 45, 45, 49, 49, 53, 53, 57, 57])
        with self.assertRaises(ValueError):
            qr.code("x" * 214)

    def test_the_real_address_fits_a_small_one(self):
        self.assertEqual(len(qr.code("%sphone.html#1.%s" % (phone.SITE, phone.new_code()))), 37)


class AnAlert(unittest.TestCase):

    def test_as_the_standard_has_it(self):
        """RFC 8291, appendix A."""
        got = push.body(b"When I grow up, I want to be a watermelon", push._un64("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"),
                        push._un64("BTBZMqHH6r4Tts7J_aSIgg"), key=push._un64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), salt=push._un64("DGv6ra1nlYgDCS1FRnbzlw"))
        self.assertEqual(push._b64(got), "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3"
                                         "oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")

    def test_the_signature_is_right(self):
        key = push.new_key()
        s = push.signed(key, b"hello")
        r, t, e = int.from_bytes(s[:32], "big"), int.from_bytes(s[32:], "big"), int.from_bytes(hashlib.sha256(b"hello").digest(), "big")
        w = pow(t, -1, push.N)
        self.assertEqual(push._add(push._times(e * w % push.N, push.G), push._times(r * w % push.N, push._point(push.public(key))))[0] % push.N, r)

    def test_only_push_services_that_browsers_use(self):
        good = {"p256dh": push._b64(push.public(push.new_key())), "auth": push._b64(bytes(16))}
        for host in ("fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com", "wns2-by3p.notify.windows.com"):
            self.assertEqual(push.checked({"endpoint": "https://%s/x" % host, "keys": good, "more": 1}), {"endpoint": "https://%s/x" % host, "keys": good})
        for bad in ("http://fcm.googleapis.com/x", "https://evil.example/x", "https://fcm.googleapis.com.evil.example/x", "https://evilfcm.googleapis.com/x", "https://127.0.0.1/x", "file:///etc/passwd", ""):
            with self.assertRaises(ValueError, msg=bad):
                push.checked({"endpoint": bad, "keys": good})
        for keys in ({}, dict(good, auth="AA"), dict(good, p256dh=push._b64(b"\4" + bytes(64))), None):
            with self.assertRaises(ValueError):
                push.checked({"endpoint": "https://fcm.googleapis.com/x", "keys": keys})


class PushService:
    """A browser's push service, and the browser that can read what comes."""

    def __init__(self):
        self.key, self.auth, self.got, self.status, me = push.new_key(), os.urandom(16), [], 201, self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                me.got.append((dict(self.headers), me.read(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(me.status)
                self.send_header("Content-Length", "0")
                self.end_headers()
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.subscription = {"endpoint": "http://127.0.0.1:%d/push/1" % self.httpd.server_address[1], "expirationTime": None,
                             "keys": {"p256dh": push._b64(push.public(self.key)), "auth": push._b64(self.auth)}}

    def read(self, body):
        salt, theirs, text = body[:16], body[21:86], body[86:]
        first = push._mac(push._mac(self.auth, push._shared(self.key, theirs)), b"WebPush: info\0" + push.public(self.key) + theirs + b"\1")
        made = push._mac(salt, first)
        key, nonce = push._mac(made, b"Content-Encoding: aes128gcm\0\1")[:16], push._mac(made, b"Content-Encoding: nonce\0\1")[:12]
        plain = push.sealed(key, nonce, text[:-16])[:-16]  # hiding it twice shows it
        assert push.sealed(key, nonce, plain) == text and plain.endswith(b"\2")
        return plain[:-1]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class WithARelay(RehearseCase):
    plan = "pro"
    site = SITE

    def setUp(self):
        self.relay, self.push = Relay(self.site), PushService()
        self.addCleanup(self.relay.close)
        self.addCleanup(self.push.close)
        super().setUp()

    def more_env(self):
        return {"REHEARSE_PHONE_RELAY": self.relay.address, "REHEARSE_PHONE_SITE": self.site + "/", "REHEARSE_TEST_PUSH": "1", "REHEARSE_ALERT_AFTER": "0.3"}

    def phones(self, **do):
        return self.api_call("/api/phone", do or None)

    def book(self):
        return phone.Book(self.home).phones()


class InOneProcess(WithARelay):

    def start(self, extra=()):
        from rehearse.session import Session
        self.patches = mock.patch.dict(os.environ, {k: v for k, v in self.env.items() if k.startswith("REHEARSE")})
        self.patches.start()
        self.addCleanup(self.patches.stop)
        for k in [k for k in os.environ if k.startswith("GITHUB_")]:  # a person's computer, wherever these tests run
            del os.environ[k]
        self.s = Session(home=self.home, workspace=self.ws, sqlite=self.db, agent="Claude Code", log=lambda m: None)
        self.addCleanup(self.end)
        self.info = {"port": self.s.review.port, "key": self.s.review.key}
        self.phoned = []

    def end(self):
        for p in self.phoned:
            p.close()
        self.s.phones.close()
        self.s.review.close()
        self.s.alerts.close()

    def tool(self, name, **args):
        r = self.s.call(name, args)
        return r["content"][0]["text"], bool(r.get("isError"))

    def paired(self, name="Chrome on Android", yes=True):
        self.phones(do="pair")
        p = self.phone(self.first())
        mine, n = push.new_key(), phone.b64(os.urandom(16))
        me = push.public(mine)
        head, _ = p.ask({"ask": "pair", "id": n, "name": name, "commit": phone.b64(hashlib.sha256(me).digest())})
        key = phone.agreed(mine, phone.unb64(head["key"]), me, phone.unb64(head["key"]), phone.unb64(head["salt"]))
        p.send({"ask": "key", "id": n, "key": phone.b64(me)})
        shown = until(lambda: self.phones()["pairing"].get("number"))
        self.assertEqual(shown, phone.Seal(key, "phone").number(phone.unb64(head["salt"])))
        self.phones(do="yes" if yes else "no")
        said = until(lambda: [h for h, _ in p.answers[n] if "paired" in h])[0]
        self.assertEqual(said["paired"], yes)
        if not yes:
            return None
        self.assertEqual(self.phones()["pairing"]["state"], "done")
        p = self.phone(key)
        p.at = p.who()["line"]
        return p

    def first(self):
        """What a phone has that was given the code."""
        return phone.from_code(self.phones()["pairing"]["typed"].replace("-", ""))

    def phone(self, secret):
        """One that knows a secret. It tries again until the computer is there."""
        def there():
            try:
                return Phone(self.relay.address, secret)
            except OSError:
                return None
        self.phoned.append(until(there))
        return self.phoned[-1]


class FromThePhone(InOneProcess):

    def test_from_the_code_to_the_approval(self):
        self.ok("edit_file", path="notes.txt", old_text="line one", new_text="line 1")
        self.ok("sql", sql="update orders set total = 1 where id = 1")
        p = self.paired()
        about = p.who()
        self.assertEqual((about["folder"], about["waiting"], about["agent"]), ("ws", 2, "Claude Code"))
        head, now = p.call("/api/changes")
        self.assertEqual([u["title"] for u in now["units"]], [u["title"] for u in self.changes()["units"]])
        self.assertTrue(p.call("/api/changes", have=head["mark"])[0].get("same"))
        self.assertEqual(p.call("/api/check")[0]["status"], 200)
        first = now["units"][0]
        told = []
        from rehearse import events
        events.listen(told.append)
        self.addCleanup(events.forget, told.append)
        _, done = p.call("/api/apply", {"ids": [first["id"]], "seen": {first["id"]: first["version"]}, "patient": True})
        while "working" in done:
            _, done = p.call("/api/working?id=" + done["working"])
        self.assertEqual(done["applied"], [first["id"]], done)
        with open(os.path.join(self.ws, "notes.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "line 1\nline two\n")
        self.assertEqual([u["status"] for u in self.changes()["units"]], ["applied", "staged"])
        who = [n["actor"] for n in told if n["event"].startswith("change.") and n.get("actor")][-1]
        self.assertEqual((who["via"], who["phone"]), ("phone", "Chrome on Android"))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.home, "phones.json")).st_mode), 0o600)

    def test_what_a_phone_may_not_do(self):
        p = self.paired()
        for path, body in (("/", None), ("/api/settings", None), ("/api/phone", None), ("/api/ping", None), ("/api/settings", {"KEY": "x"}), ("/api/phone", {"do": "pair"}),
                           ("/api/end", {}), ("/api/apply", None), ("/api/changes", {}), ("//api/changes", None), ("/api/../api/settings", None), ("http://127.0.0.1/api/settings", None)):
            head, said = p.call(path, body)
            self.assertEqual((head["status"], said), (403, {"error": "That can only be done on the computer itself."}), path)
        for ask in ("PUT", "DELETE", "", None):
            self.assertEqual(p.ask({"ask": ask, "to": p.at, "path": "/api/changes"})[0]["status"], 403)

    def test_a_message_that_is_sent_again_does_nothing(self):
        self.ok("write_file", path="a.txt", content="a\n")
        p = self.paired()
        u = p.call("/api/changes")[1]["units"][0]
        n, sealed = p.send({"ask": "POST", "to": p.at, "path": "/api/discard"}, json.dumps({"ids": [u["id"]]}).encode())
        until(lambda: p.whole(n))
        self.assertEqual(p.call("/api/changes")[1]["units"], [])
        p.line.send(sealed)
        time.sleep(0.5)
        self.assertEqual(len(p.answers[n]), 1)
        self.relay.hang_up()  # a new connection has a new name, so the old message is for nobody
        until(lambda: p.over)
        until(lambda: self.phones()["phones"][0]["here"], 30)
        until(lambda: self._dials(p), 20)
        was, p.at = p.at, p.who()["line"]
        self.assertNotEqual(was, p.at)
        p.line.send(sealed)
        p.send({"ask": "GET", "to": was, "path": "/api/changes", "id": "old"})
        self.assertEqual(p.call("/api/changes")[0]["status"], 200)
        self.assertEqual((len(p.answers[n]), "old" in p.answers), (1, False))

    @staticmethod
    def _dials(p):
        try:
            p.dial()
            return True
        except OSError:
            return False

    def test_the_wrong_number_pairs_nothing(self):
        self.assertIsNone(self.paired(yes=False))
        self.assertEqual((self.book(), self.phones()["pairing"]["state"]), ([], "over"))
        self.assertIn("somebody else", self.phones()["pairing"]["why"])

    def test_a_code_works_for_the_first_phone_only_and_the_key_must_be_the_promised_one(self):
        self.phones(do="pair")
        one, other = self.phone(self.first()), self.phone(self.first())
        promised, another = push.public(push.new_key()), push.public(push.new_key())
        one.ask({"ask": "pair", "id": "one", "name": "x" * 90 + "\n\u202e", "commit": phone.b64(hashlib.sha256(promised).digest())})
        other.send({"ask": "pair", "id": "other", "name": "Late", "commit": phone.b64(hashlib.sha256(another).digest())})
        other.send({"ask": "key", "id": "other", "key": phone.b64(another)})
        time.sleep(0.4)
        self.assertEqual(self.phones()["pairing"]["state"], "waiting")
        self.assertNotIn("salt", str(other.answers.get("other")))
        one.send({"ask": "key", "id": "one", "key": phone.b64(another)})
        until(lambda: self.phones()["pairing"]["state"] == "over")
        self.assertEqual(self.book(), [])

    def test_a_code_is_over_when_it_is_cancelled_or_too_old(self):
        self.phones(do="pair")
        p = self.phone(self.first())
        self.assertNotIn("pairing", self.phones(do="cancel"))
        until(lambda: "forgotten" in p.words)
        self.phones(do="pair")
        self.s.phones.pairing.until = time.time() - 1
        until(lambda: self.phones()["pairing"]["state"] == "over")
        self.assertIn("time was up", self.phones()["pairing"]["why"])

    def test_a_removed_phone_is_out_at_once(self):
        p = self.paired()
        gone = self.book()[0]
        self.assertEqual(self.phones(do="remove", id=gone["id"])["phones"], [])
        until(lambda: "forgotten" in p.words or p.over)
        with self.assertRaises(OSError):
            Phone(self.relay.address, phone.unb64(gone["key"]))

    def test_the_phone_can_leave_by_itself(self):
        p = self.paired()
        p.ask({"ask": "leave", "to": p.at})
        until(lambda: not self.book())

    def test_more_than_one_phone_comes_with_team(self):
        self.paired()
        self.assertEqual(self.phones()["one"]["plan"], "Team")
        from urllib.error import HTTPError
        with self.assertRaises(HTTPError) as e:
            self.phones(do="pair")
        self.assertIn("comes with the Team plan", e.exception.read().decode())
        self.plans("team")
        self.assertNotIn("one", self.phones())
        self.paired("Safari on an iPhone")
        self.assertEqual([p["name"] for p in self.phones()["phones"]], ["Chrome on Android", "Safari on an iPhone"])

    def plans(self, plan):
        with open(os.path.join(self.home, "key.json"), encoding="utf-8") as f:
            saved = json.load(f)
        with open(os.path.join(self.home, "key.json"), "w", encoding="utf-8") as f:
            json.dump(dict(saved, plan=plan, checked=time.time()), f)

    def test_without_a_plan(self):
        self.plans("free")
        self.assertEqual(self.phones()["missing"]["plan"], "Pro")
        from urllib.error import HTTPError
        with self.assertRaises(HTTPError):
            self.phones(do="pair")
        self.assertEqual(self.book(), [])

    def test_a_large_answer_comes_in_pieces(self):
        self.ok("write_file", path="large.txt", content="".join("%d %s\n" % (i, os.urandom(20).hex()) for i in range(300)))
        with mock.patch.object(phone, "PIECE", 1000):
            self.pieces()

    def pieces(self):
        p = self.paired()
        head, now = p.call("/api/changes")
        self.assertGreater(head["parts"], 2)
        self.assertEqual(now["units"], self.changes()["units"])

    def test_alerts(self):
        p = self.paired()
        self.assertEqual(p.ask({"ask": "push", "to": p.at}, json.dumps(self.push.subscription).encode())[0]["status"], 200)
        self.assertEqual(p.ask({"ask": "push", "to": p.at}, json.dumps(dict(self.push.subscription, endpoint="https://evil.example/")).encode())[0]["status"], 500)
        self.assertTrue(self.phones()["phones"][0]["alerts"])
        self.ok("write_file", path="secret plans.txt", content="a\n")
        until(lambda: self.push.got)
        headers, data = self.push.got[0]
        self.assertNotIn(b"secret", data)
        seal = phone.Seal(phone.unb64(self.book()[0]["key"]), "phone")
        self.assertEqual(data[:22].decode(), seal.room)
        said = json.loads(seal.open(phone.unb64(data[22:].decode()), b"alert"))
        self.assertEqual((said["title"], said["lines"]), ("Rehearse: 1 change is waiting for your approval", ["#1 Create secret plans.txt"]))
        token, key = re.fullmatch(r"vapid t=([\w.-]+), k=([\w-]+)", headers["Authorization"]).groups()
        self.assertEqual(key, p.who()["push"])
        self.assertEqual(json.loads(phone.unb64(token.split(".")[1]))["aud"], "http://127.0.0.1:%d" % self.push.httpd.server_address[1])
        self.assertEqual((headers["Ttl"], headers["Content-Encoding"]), ("43200", "aes128gcm"))
        p.call("/api/changes")  # somebody is looking at it there: nothing to tell
        with mock.patch.object(phone, "WATCHED", 1):
            self.ok("write_file", path="b.txt", content="b\n")
            time.sleep(1.5)
            self.assertEqual(len(self.push.got), 1)
            self.s.review._looked.clear()  # they put it away without deciding
            until(lambda: len(self.push.got) == 2)
            p.call("/api/changes")
            self.ok("write_file", path="d.txt", content="d\n")
            time.sleep(0.6)
            self.apply()  # they decided
            self.s.review._looked.clear()
            time.sleep(2)
            self.assertEqual(len(self.push.got), 2)
        self.push.status = 410
        self.ok("write_file", path="c.txt", content="c\n")
        until(lambda: len(self.push.got) == 3)
        until(lambda: not self.phones()["phones"][0]["alerts"])

    def test_the_relay_sees_nothing_but_sealed_messages(self):
        if self.relay.passed is None:
            self.skipTest("the real relay tells nobody what it passes on, not even a test")
        self.ok("write_file", path="secret plans.txt", content="the salary list\n")
        p = self.paired()
        p.call("/api/changes")
        self.assertGreater(len(self.relay.passed), 5)
        for _, m in self.relay.passed:
            for word in (b"secret", b"salary", b"/api/", b"Android"):  # nothing shorter: a sealed message is random, and "ask" can stand in it by chance
                self.assertNotIn(word, m)
            with self.assertRaises(ValueError):
                json.loads(m)

    def test_two_rehearsals_on_one_computer(self):
        from rehearse.session import Session
        p = self.paired()
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        two = Session(home=self.home, workspace=other, log=lambda m: None)
        try:
            def both():
                n, _ = p.send({"ask": "who"})
                time.sleep(0.4)
                return {json.loads(b)["folder"] for _, b in p.answers.get(n, [])} == {"ws", "other"}
            until(both)
        finally:
            two.phones.close()
            two.review.close()
            two.alerts.close()


@unittest.skipUnless(os.path.isdir(os.path.join(ROOT, "docs", "phone")), "these tests run beside an installed copy, which has no website")
class ThePageOfThisVersion(unittest.TestCase):
    def test_it_is_made_from_the_review_page(self):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "phone_pages.py"), "check"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


@unittest.skipIf(sync_playwright is None, "Playwright isn't installed")
@unittest.skipUnless(os.path.isdir(os.path.join(ROOT, "docs", "phone")), "these tests run beside an installed copy, which has no website")
class OnARealPage(InOneProcess):
    """The page itself, on a phone's screen, beside the review page on the computer."""

    def setUp(self):
        self.website = Website()
        self.addCleanup(self.website.close)
        self.site, self.problems = self.website.address, []
        super().setUp()
        self.website.relay = self.relay.address
        self.pw = sync_playwright().start()
        self.addCleanup(self.pw.stop)
        try:
            self.browser = getattr(self.pw, BROWSER).launch(**self.how())
        except Exception as e:  # noqa: BLE001
            if REQUIRED and not self.how():
                raise
            self.skipTest("Playwright has no such %s here: %s" % (BROWSER, str(e)[:200]))
        self.addCleanup(self.browser.close)

    def how(self):
        return {}

    def screen(self, context=None):
        """A phone's browser, or one more page in it."""
        if context is None:
            like = dict(self.pw.devices["iPhone 15" if BROWSER == "webkit" else "Pixel 7"], permissions=["notifications"] if BROWSER == "chromium" else [])
            like.pop("default_browser_type")
            if BROWSER == "firefox":
                like.pop("is_mobile")
            if BROWSER == "webkit":  # on a real one, this is said only by a page that stands on the Home Screen
                like["user_agent"] = like["user_agent"].replace("iPhone", "Phone")
            context = self.browser.new_context(**like)
            context.set_default_timeout(WAIT)
        page = context.new_page()
        page.on("pageerror", lambda e: self.problems.append("script error: %s" % e))
        page.on("console", lambda m: self.problems.append(m.text) if m.type == "error" and "ws://" not in m.text and "404" not in m.text else None)
        return page

    def desk(self):
        page = self.browser.new_page()
        page.set_default_timeout(WAIT)
        page.on("pageerror", lambda e: self.problems.append("script error: %s" % e))
        page.goto(self.s.review.url)
        page.click("#phonesOpen")
        return page

    def review(self, page):
        """The review page in its frame. Where a browser could show alerts, that is offered first."""
        page.wait_for_selector("[data-open], #stage iframe")
        if page.locator("[data-open]").count():
            page.click("[data-open]")
        return page.wait_for_selector("#stage iframe").content_frame()

    def test_from_the_typed_code_to_the_approval(self):
        for i in range(7):
            self.ok("write_file", path="note %d with a name that takes some room.txt" % i, content="%d\n" % i)
        desk, page = self.desk(), self.screen()
        desk.click('[data-phone="pair"]')
        typed = desk.inner_text(".typed")
        page.goto(self.site + "/phone.html")
        page.fill("#code", "wrong")
        page.click("form .go")
        self.assertIn("8 letters and numbers", page.inner_text(".told.bad"))
        page.fill("#code", typed.lower().replace("-", " "))
        page.click("form .go")
        page.wait_for_selector(".same")
        desk.wait_for_selector("#phones .same")
        self.assertEqual(page.inner_text(".same").strip(), desk.inner_text("#phones .same").strip())
        self.assertNotIn(typed.replace("-", ""), page.url)
        desk.click('[data-phone="yes"]')
        review = self.review(page)
        review.wait_for_selector("#list .item")
        self.assertEqual(review.locator("#settingsOpen:visible, #phonesOpen:visible").count(), 0)
        review.wait_for_selector("text=Nothing has changed since the rehearsal")
        review.click("#apply")
        review.wait_for_selector('#note:has-text("been on your screen yet")')
        self.assertFalse(any(n.startswith("note 0") for n in os.listdir(self.ws)), "nothing is approved that was never on the screen")
        last = review.locator("#list .item").last
        last.scroll_into_view_if_needed()
        last.locator("input").uncheck()
        review.click("#apply")
        review.wait_for_selector('#note:has-text("Applied 6 changes")')
        self.assertEqual([u["status"] for u in self.changes()["units"]], ["applied"] * 6 + ["staged"])
        desk.wait_for_selector("#phones .phone")
        desk.click("[data-unpair]")
        page.wait_for_selector("text=no longer knows this phone")
        self.assertEqual(self.problems, [])

    def test_the_page_may_be_closed_before_the_computer_says_yes(self):
        self.phones(do="pair")
        page = self.screen()
        page.goto(self.s.phones.pairing.address)
        page.wait_for_selector(".same")
        until(lambda: self.phones()["pairing"].get("number"))
        context = page.context
        page.close()
        self.phones(do="yes")
        again = self.screen(context)
        again.goto(self.site + "/phone.html")
        self.review(again).wait_for_selector("text=Nothing is waiting yet")
        self.assertEqual(self.problems, [])


class AnAlertOnAPhone(OnARealPage):
    """Google's push service can't be asked here, so its part is played. Everything else is what happens on a phone."""
    test_from_the_typed_code_to_the_approval = test_the_page_may_be_closed_before_the_computer_says_yes = None

    def how(self):
        if BROWSER != "chromium":
            self.skipTest("only Chromium lets a test bring an alert")
        return {"channel": "chromium"}  # the complete one: the small one for tests has no alerts

    def test_it_says_what_waits_and_only_that_phone_can_read_it(self):
        self.phones(do="pair")
        page = self.screen()
        page.goto(self.s.phones.pairing.address)
        page.wait_for_selector(".same")
        until(lambda: self.phones()["pairing"].get("number"))
        self.phones(do="yes")
        page.wait_for_selector("[data-alerts]")
        page.evaluate("(to) => { PushManager.prototype.subscribe = async () => ({toJSON: () => to}); PushManager.prototype.getSubscription = async () => null; }", self.push.subscription)
        page.click("[data-alerts]")
        page.wait_for_selector("text=Alerts are on")
        page.goto("about:blank")
        self.ok("write_file", path="secret plans.txt", content="a\n")
        until(lambda: self.push.got)
        page.goto(self.site + "/phone.html")
        workers, protocol = [], page.context.new_cdp_session(page)
        protocol.on("ServiceWorker.workerRegistrationUpdated", lambda e: workers.extend(e["registrations"]))
        protocol.send("ServiceWorker.enable")
        shown = """async () => { const out = []; for (const r of await navigator.serviceWorker.getRegistrations()) for (const n of await r.getNotifications()) out.push(n.title + "|" + n.body); return out; }"""
        for data, says in ((self.push.got[0][1].decode(), "1 change is waiting for your approval|#1 Create secret plans.txt\nws on "), ("rubbish", "Rehearse|Something waits for you on your computer.")):
            page.wait_for_timeout(300)
            protocol.send("ServiceWorker.deliverPushMessage", {"origin": self.site, "registrationId": workers[0]["registrationId"], "data": data})
            for _ in range(50):
                page.wait_for_timeout(100)
                if any(x.startswith(says) for x in page.evaluate(shown)):
                    break
            else:
                self.fail("%r isn't shown: %r" % (says, page.evaluate(shown)))
        self.assertEqual(self.problems, [])


if __name__ == "__main__":
    unittest.main()
