"""Approve with a fingerprint or a face: what a signature is good for, and everything it isn't good for. With a device made here, and in a real browser
with the one that Chromium has for tests."""
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from helpers import ROOT, RehearseCase

sys.path.insert(0, ROOT)

from rehearse import passkeys, push  # noqa: E402
from test_browser import BROWSER, REQUIRED, WAIT, sync_playwright  # noqa: E402
import test_phone  # noqa: E402

SPKI = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")


def b64(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def un64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Device:
    """A device with one passkey: it answers as a browser would."""

    def __init__(self, site="localhost"):
        self.key, self.id, self.site, self.count = push.new_key(), b64(os.urandom(32)), site, 0
        self.public = SPKI + push.public(self.key)

    def _about(self, kind, options, origin, flags, **more):
        client = json.dumps(dict({"type": kind, "challenge": options["challenge"], "origin": origin, "crossOrigin": False}, **more)).encode("utf-8")
        return client, hashlib.sha256(self.site.encode("ascii")).digest() + bytes([flags]) + self.count.to_bytes(4, "big")

    def made(self, options, origin, flags=0x45, **more):
        client, device = self._about("webauthn.create", options, origin, flags, **more)
        return {"id": self.id, "client": b64(client), "device": b64(device + b"the rest"), "alg": -7, "key": b64(self.public),
                "ways": ["usb", "<b>", 7, "smart-card"]}

    def signed(self, options, origin, flags=0x05, kind="webauthn.get", **more):
        client, device = self._about(kind, options, origin, flags, **more)
        raw = push.signed(self.key, device + hashlib.sha256(client).digest())
        both = b"".join(b"\2" + bytes([len(x)]) + x for x in ((b"\0" if n[0] > 127 else b"") + n for n in ((raw[:32].lstrip(b"\0") or b"\0"), (raw[32:].lstrip(b"\0") or b"\0"))))
        return {"id": self.id, "client": b64(client), "device": b64(device), "signature": b64(b"\x30" + bytes([len(both)]) + both)}


class Arithmetic(unittest.TestCase):
    @unittest.skipUnless(shutil.which("openssl"), "there is no openssl here")
    def test_signatures_that_others_have_made(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)

        def openssl(*args):
            return subprocess.run(["openssl"] + list(args), check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=tmp).stdout
        key, text = "key.pem", "text"  # on Windows, openssl can't read a path with every letter in it
        with open(os.path.join(tmp, text), "wb") as f:
            f.write(b"hello")
        for alg, make in ((-7, ("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256")), (-257, ("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048"))):
            openssl(*make, "-out", key)
            public, signature = openssl("pkey", "-in", key, "-pubout", "-outform", "DER"), openssl("dgst", "-sha256", "-sign", key, text)
            self.assertTrue(passkeys._usable(alg, public))
            self.assertTrue(passkeys.holds(alg, public, b"hello", signature))
            self.assertFalse(passkeys.holds(alg, public, b"hallo", signature))
            for k in (0, 5, len(signature) // 2, len(signature) - 1):
                self.assertFalse(passkeys.holds(alg, public, b"hello", signature[:k] + bytes([signature[k] ^ 1]) + signature[k + 1:]), k)
            for bad in (b"", b"\x30", signature[:-1], b"\x30\x06\x02\x01\x00\x02\x01\x00", b"\x30\x84\xff\xff\xff\xff"):
                self.assertFalse(passkeys.holds(alg, public, b"hello", bad))
            self.assertFalse(passkeys._usable(alg, public[:-1]))
            self.assertFalse(passkeys._usable(-7 if alg == -257 else -257, public))
        openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:1024", "-out", key)
        self.assertFalse(passkeys._usable(-257, openssl("pkey", "-in", key, "-pubout", "-outform", "DER")))  # too short to trust
        self.assertFalse(passkeys._usable(-7, SPKI + b"\4" + b"\1" * 64))  # no point of the curve

    def test_a_decision_is_one_text(self):
        a = passkeys.decision("/api/apply", {"ids": ["u1"], "seen": {"u1": "x", "u2": "y"}, "proof": {}, "patient": True})
        self.assertEqual(a, passkeys.decision("/api/apply", {"seen": {"u2": "y", "u1": "x"}, "ids": ["u1"]}))
        self.assertNotEqual(a, passkeys.decision("/api/apply", {"ids": ["u1", "u2"], "seen": {"u1": "x", "u2": "y"}}))
        self.assertNotEqual(a, passkeys.decision("/api/undo", {"ids": ["u1"], "seen": {"u1": "x", "u2": "y"}}))


class WithADevice(RehearseCase):
    plan = "pro"

    def setUp(self):
        super().setUp()
        self.origin = "http://localhost:%d" % self.info["port"]

    def post(self, path, body):
        code, data = self.api_call(path, body, raw=True)
        return code, json.loads(data)

    def key(self, **body):
        return self.api_call("/api/passkey", body)

    def added(self, person="Ada", device=None):
        device = device or Device()
        return device, self.key(do="add", made=device.made(self.key(do="new", person=person), self.origin), name="Chrome on Linux")

    def asked(self, path, body):
        return self.key(do="ask", path=path, body=body)

    def sign(self, device, path, body, **how):
        return dict(body, proof=device.signed(self.asked(path, body), how.pop("origin", self.origin), **how))

    def body(self):
        units = self.changes()["units"]
        return {"ids": [u["id"] for u in units], "seen": {u["id"]: u["version"] for u in units}, "accept": [], "force": []}


class Signed(WithADevice):
    def test_every_yes_takes_one_once_there_is_one(self):
        self.ok("write_file", path="a.txt", content="a")
        self.assertEqual(self.changes()["passkeys"], {"offer": None, "needed": False, "here": False, "all": [], "waiting": [], "ended": None})
        device, now = self.added()
        self.assertEqual((now["needed"], now["here"], [p["person"] for p in now["all"]]), (True, True, ["Ada"]))
        self.assertEqual(self.asked("/api/hurry", {})["passkeys"], [{"id": device.id, "ways": ["usb", "smart-card"]}])
        code, said = self.post("/api/apply", self.body())
        self.assertEqual((code, said["error"]), (403, "This takes your finger, your face or the code that unlocks your device."))
        whole = self.body()
        for path, body in (("/api/undo", {"ids": ["u1"]}), ("/api/hurry", {}), ("/api/apply", dict(whole, keep=True)), ("/api/apply", dict(whole, patient=True)), ("/api/hurry", {"keep": True}),
                           ("/api/apply", dict(whole, proof=True)), ("/api/apply", dict(whole, proof={})), ("/api/apply", dict(whole, proof={"client": "e30"})), ("/api/end", {"keep": True})):
            self.assertEqual(self.post(path, body)[0], 403, (path, body))  # whatever else it says
        self.assertFalse(os.path.exists(os.path.join(self.ws, "a.txt")))
        for path, body in (("/api/decline", {"request": "r1"}), ("/api/stop", {}), ("/api/undo", {"keep": True}), ("/api/whatif", {"assume": {}}), ("/api/discard", {"ids": []})):
            self.assertEqual(self.post(path, body)[0], 200, path)  # these let nothing happen
        code, said = self.post("/api/apply", self.sign(device, "/api/apply", self.body()))
        self.assertEqual((code, said["applied"]), (200, ["u1"]))
        self.assertEqual(self.unit(1)["signed"], "Ada")
        folder = os.path.join(self.home, "sessions", self.changes()["session"])
        with open(os.path.join(folder, "receipt.txt"), encoding="utf-8") as f:
            self.assertRegex(f.read(), r"Create a\.txt .*\[signed by Ada\]")
        with open(os.path.join(folder, passkeys.RECORD), encoding="utf-8") as f:
            kept = [json.loads(x) for x in f]
        self.assertEqual(len(kept), 1)
        k = kept[0]
        self.assertEqual((k["by"], json.loads(k["decision"])[1]["ids"]), ("Ada", ["u1"]))
        # whoever has the record can check it without Rehearse: the number that was signed is made of what was decided
        self.assertEqual(json.loads(un64(k["client"]))["challenge"], b64(passkeys.question(un64(k["nonce"]), k["decision"])))
        self.assertTrue(passkeys.holds(k["alg"], un64(k["key"]), un64(k["device"]) + hashlib.sha256(un64(k["client"])).digest(), un64(k["signature"])))

    def test_what_a_signature_isn_t_good_for(self):
        self.ok("write_file", path="a.txt", content="a")
        device, _ = self.added()
        good = self.sign(device, "/api/apply", dict(self.body(), ids=[]))
        self.ok("write_file", path="b.txt", content="b")

        def no(body, why, path="/api/apply"):
            code, said = self.post(path, body)
            self.assertEqual(code, 403, said)
            self.assertIn(why, said["error"])
        no(dict(good, ids=["u1"]), "That was for something else")  # the yes was for nothing at all
        no(good, "used already")  # and each takes one try
        body = self.body()
        no(dict(self.sign(device, "/api/undo", {"ids": ["u1"]}), **body), "That was for something else")
        no(dict(self.sign(device, "/api/apply", body), ids=["u1"]), "That was for something else")
        no(dict(self.sign(device, "/api/apply", body), force=["u1"]), "That was for something else")
        no(self.sign(device, "/api/apply", body, origin="http://localhost:3000"), "came from another page")
        no(self.sign(device, "/api/apply", body, origin="http://127.0.0.1:%d" % self.info["port"]), "came from another page")
        no(self.sign(device, "/api/apply", body, flags=0x01), "didn't ask for your finger")
        no(self.sign(device, "/api/apply", body, flags=0x04), "didn't ask for your finger")
        no(self.sign(device, "/api/apply", body, kind="webauthn.create"), "isn't an answer from a passkey")
        no(self.sign(device, "/api/apply", body, crossOrigin=True), "isn't an answer from a passkey")
        other = Device()
        no(self.sign(other, "/api/apply", body), "doesn't know that passkey")
        other.id = device.id
        no(self.sign(other, "/api/apply", body), "signature isn't right")
        elsewhere = Device("evil.example")
        elsewhere.id, elsewhere.key = device.id, device.key
        no(self.sign(elsewhere, "/api/apply", body), "belongs to another site")
        for proof in ("x", {}, {"client": "!"}, {"client": b64(b"[]")}, {"client": b64(b'{"challenge": 5}')}, {"id": device.id, "client": b64(json.dumps({"challenge": b64(b"x" * 32)}).encode())}):
            self.assertEqual(self.post("/api/apply", dict(body, proof=proof))[0], 403, proof)
        signed = self.sign(device, "/api/apply", body)
        signed["proof"]["signature"] = signed["proof"]["signature"][:-4] + "AAAA"
        no(signed, "signature isn't right")
        self.assertEqual([u["status"] for u in self.changes()["units"]], ["staged"] * 2)
        self.assertEqual(self.post("/api/apply", self.sign(device, "/api/apply", body))[1]["applied"], ["u1", "u2"])

    def test_what_the_agent_changes_meanwhile_isn_t_approved(self):
        self.ok("write_file", path="a.txt", content="a")
        device, _ = self.added()
        signed = self.sign(device, "/api/apply", self.body())
        self.ok("write_file", path="a.txt", content="something else")
        said = self.post("/api/apply", signed)[1]
        self.assertEqual((said["applied"], said["problems"]["units"]["u1"]["type"]), ([], "edited"))

    def test_a_counter_that_goes_back_gives_a_copy_away(self):
        device, _ = self.added()
        for count, code in ((5, 200), (6, 200), (6, 403), (3, 403), (7, 200)):
            device.count = count
            self.assertEqual(self.post("/api/apply", self.sign(device, "/api/apply", {"ids": []}))[0], code, count)

    def test_another_counts_only_once_somebody_allows_it(self):
        self.ok("write_file", path="a.txt", content="a")
        ada, _ = self.added()
        bob, now = self.added("Bob")
        self.assertEqual(([p["person"] for p in now["all"]], [p["person"] for p in now["waiting"]]), (["Ada"], ["Bob"]))
        body = self.body()
        self.assertEqual(self.post("/api/apply", self.sign(bob, "/api/apply", body))[0], 403)
        allow = {"do": "allow", "id": bob.id}
        self.assertEqual(self.post("/api/passkey", allow)[0], 403)
        self.assertEqual(self.post("/api/passkey", self.sign(bob, "/api/passkey", allow))[0], 403)  # not by itself
        code, now = self.post("/api/passkey", self.sign(ada, "/api/passkey", allow))
        self.assertEqual((code, [p["person"] for p in now["all"]]), (200, ["Ada", "Bob"]))
        self.assertEqual(self.post("/api/apply", self.sign(bob, "/api/apply", body))[1]["applied"], ["u1"])
        self.assertEqual(self.post("/api/passkey", {"do": "remove", "id": ada.id})[0], 403)
        remove = {"do": "remove", "id": ada.id}
        self.assertEqual([p["person"] for p in self.post("/api/passkey", self.sign(bob, "/api/passkey", remove))[1]["all"]], ["Bob"])
        self.assertEqual(self.post("/api/undo", self.sign(ada, "/api/undo", {"ids": []}))[0], 403)
        _, now = self.added("Eve")
        now = self.key(do="remove", id=now["waiting"][0]["id"])  # to turn one away takes nothing
        self.assertEqual(now["waiting"], [])
        self.assertEqual(self.post("/api/passkey", {"do": "add", "made": ada.made(self.key(do="new"), "http://localhost:3000"), "name": "x"})[0], 403)
        self.assertEqual(self.post("/api/passkey", {"do": "add", "made": dict(ada.made(self.key(do="new"), self.origin), alg=-8), "name": "x"})[0], 403)

    def test_it_can_t_be_taken_away_behind_ones_back(self):
        self.ok("write_file", path="a.txt", content="a")
        self.added()
        os.unlink(os.path.join(self.home, passkeys.FILE))
        self.assertTrue(self.changes()["passkeys"]["needed"])
        self.assertEqual(self.post("/api/apply", self.body())[0], 403)
        r = subprocess.run([sys.executable, "-m", "rehearse", "passkey", "remove"], env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        self.assertEqual((r.returncode, b"needs a person at the terminal" in r.stdout), (1, True))

    @unittest.skipIf(os.name == "nt", "Windows has no such terminals")
    def test_a_lost_device_is_taken_off_in_a_terminal(self):
        import pty
        self.ok("write_file", path="a.txt", content="a")
        self.added()
        r = subprocess.run([sys.executable, "-m", "rehearse", "passkey"], env=self.env, stdout=subprocess.PIPE, timeout=60)
        self.assertIn(b"Ada, with Chrome on Linux, since", r.stdout)
        for typed, code in ((b"no\n", 1), (b"remove\n", 0)):
            ours, theirs = pty.openpty()
            p = subprocess.Popen([sys.executable, "-m", "rehearse", "passkey", "remove"], env=self.env, stdin=theirs, stdout=theirs, stderr=theirs, close_fds=True)
            os.close(theirs)
            os.write(ours, typed)
            out = b""
            try:
                while True:
                    more = os.read(ours, 4096)
                    if not more:  # the end, as a Mac says it. Linux says it with an error
                        break
                    out += more
            except OSError:
                pass
            os.close(ours)
            self.assertEqual(p.wait(60), code, out)
        now = self.changes()["passkeys"]
        self.assertEqual((now["needed"], now["all"]), (False, []))
        self.assertLess(abs(now["ended"] - time.time()), 60)
        self.assertEqual(self.post("/api/apply", self.body())[1]["applied"], ["u1"])

    def test_the_page_moves_to_where_a_browser_has_them(self):
        self.assertEqual(self.key(do="move")["to"], "http://localhost:%d/?key=%s" % (self.info["port"], self.info["key"]))
        self.added()
        r = subprocess.run([sys.executable, "-m", "rehearse", "status"], env=self.env, stdout=subprocess.PIPE, timeout=60)
        self.assertEqual(r.returncode, 0)


class WithoutAPlan(WithADevice):
    plan = "free"

    def test_it_comes_with_pro(self):
        self.assertEqual(self.changes()["passkeys"]["offer"]["plan"], "Pro")
        code, said = self.post("/api/passkey", {"do": "new", "person": "Ada"})
        self.assertEqual(code, 403)
        self.assertIn("Approving with your fingerprint or your face comes with the Pro plan", said["error"])

    def test_a_plan_that_ends_takes_nothing_away_from_what_protects(self):
        self.ok("write_file", path="a.txt", content="a")
        device = Device()
        with open(os.path.join(self.home, passkeys.FILE), "w", encoding="utf-8") as f:
            json.dump({"passkeys": [{"id": device.id, "name": "x", "person": "Ada", "site": "localhost", "alg": -7, "key": b64(device.public), "count": 0, "added": 1, "since": 1}]}, f)
        self.assertEqual(self.post("/api/apply", self.body())[0], 403)
        self.assertEqual(self.post("/api/apply", self.sign(device, "/api/apply", self.body()))[1]["applied"], ["u1"])


class TwoPeople(WithADevice):
    plan = "team"

    def more_env(self):
        os.makedirs(self.home, exist_ok=True)
        with open(os.path.join(self.home, "rules.json"), "w", encoding="utf-8") as f:
            json.dump({"rules": [{"name": "Two for mail", "on": "email", "do": "ask", "approvals": 2}, {"name": "Money", "on": "web", "do": "ask", "approvers": ["bob"]}]}, f)
        return {}

    def test_two_people_at_one_computer(self):
        self.ok("send_email", to="x@example.com", subject="s", body="b")
        self.assertIn("each with a passkey of their own", self.unit(1)["rules"][0])
        ada, _ = self.added()
        bob, _ = self.added("Bob")
        self.post("/api/passkey", self.sign(ada, "/api/passkey", {"do": "allow", "id": bob.id}))
        said = self.post("/api/apply", self.sign(ada, "/api/apply", self.body()))[1]
        self.assertIn('the rule "Two for mail" asks for 2 approvals, and has 1 (ada)', said["problems"]["rules"])
        self.assertEqual(self.post("/api/apply", self.sign(ada, "/api/apply", self.body()))[1]["applied"], [])  # twice the same one is still one
        self.assertEqual(self.post("/api/apply", self.sign(bob, "/api/apply", self.body()))[1]["applied"], ["u1"])
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "t"})
        body = dict(self.body(), ids=["u2"])
        self.assertEqual(self.post("/api/apply", self.sign(ada, "/api/apply", body))[1]["applied"], [])
        self.assertEqual(self.post("/api/apply", self.sign(bob, "/api/apply", body))[1]["applied"], ["u2"])


@unittest.skipIf(sync_playwright is None, "Playwright isn't installed")
@unittest.skipUnless(BROWSER == "chromium", "only Chromium has a device for tests")
class InABrowser(RehearseCase):
    plan = "team"  # which has undo

    def setUp(self):
        super().setUp()
        self.problems = []
        self.pw = sync_playwright().start()
        self.addCleanup(self.pw.stop)
        try:
            self.browser = self.pw.chromium.launch()
        except Exception as e:  # noqa: BLE001
            if REQUIRED:
                raise
            self.skipTest("Playwright has no Chromium here: %s" % str(e)[:200])
        self.addCleanup(self.browser.close)

    def shot(self, page, name):
        if os.environ.get("REHEARSE_SHOTS"):
            page.screenshot(path=os.path.join(os.environ["REHEARSE_SHOTS"], name + ".png"), full_page=True)

    def test_from_setting_it_up_to_the_first_yes(self):
        self.ok("write_file", path="a.txt", content="a\n")
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "Refund Ada"}, undo="DELETE /tickets/{id}")
        page = self.browser.new_context(viewport={"width": 1000, "height": 800}).new_page()
        page.set_default_timeout(WAIT)
        page.on("pageerror", lambda e: self.problems.append("script error: %s" % e))
        cdp = page.context.new_cdp_session(page)
        cdp.send("WebAuthn.enable")
        device = cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {"protocol": "ctap2", "transport": "internal", "hasResidentKey": True, "hasUserVerification": True,
                                                                           "isUserVerified": True, "automaticPresenceSimulation": True}})["authenticatorId"]
        page.goto("http://127.0.0.1:%d/?key=%s" % (self.info["port"], self.info["key"]))
        page.click("#keysOpen")
        page.wait_for_selector("text=Then nobody can approve in your place")
        self.shot(page, "passkey-1")
        page.click("#keyNew")
        page.wait_for_url("http://localhost:*/**")
        page.wait_for_selector("#keys[open]")
        page.fill("#keyPerson", "Ada")
        page.click("#keyNew")
        page.wait_for_selector("text=Done. From now on, every yes here takes it.")
        self.assertIn("Ada", page.inner_text("#keys .phone"))
        with open(os.path.join(self.home, passkeys.FILE), encoding="utf-8") as f:
            self.assertEqual([p["ways"] for p in json.load(f)["passkeys"]], [["internal"]])  # so the browser needn't ask for a separate key later
        self.shot(page, "passkey-2")
        page.click("#keysClose")
        page.wait_for_selector("text=Nothing has changed since the rehearsal")
        cdp.send("WebAuthn.setUserVerified", {"authenticatorId": device, "isUserVerified": False})
        page.click("#apply")
        page.click("#press .go")  # so quick a no could also be an older Safari, which only asks right after a press
        page.wait_for_selector("#note:has-text('your device didn’t confirm that it’s you. Nothing was approved')")
        self.assertEqual([u["status"] for u in self.changes()["units"]], ["staged"] * 2)
        cdp.send("WebAuthn.setUserVerified", {"authenticatorId": device, "isUserVerified": True})
        page.click("#apply")
        page.wait_for_selector("#note:has-text('Applied 2 changes')")
        page.click("#donesum")
        page.locator("#done [data-more]").first.click()
        page.wait_for_selector("text=Signed by Ada with a passkey.")
        self.shot(page, "passkey-3")
        page.click("[data-undo]")
        page.click("[data-undo]")
        page.wait_for_selector("text=Undone:")
        self.assertEqual(self.api.tickets, {})
        again = page.context.new_page()  # an address from before leads there too
        again.goto("http://127.0.0.1:%d/?key=%s" % (self.info["port"], self.info["key"]))
        again.wait_for_url("http://localhost:*/**")
        self.assertEqual(self.problems, [])


class FromAPhone(test_phone.OnARealPage):
    """The phone has a passkey of its own, which belongs to the website's address. The page around the review page asks for the finger."""

    def setUp(self):
        if BROWSER != "chromium":
            self.skipTest("only Chromium has a device for tests")

        class ByName(test_phone.Website):  # a passkey belongs to a name, and never to a number
            address = property(lambda s: s.__dict__["address"].replace("127.0.0.1", "localhost"), lambda s, v: s.__dict__.update(address=v))
        with mock.patch.object(test_phone, "Website", ByName):
            super().setUp()

    def test_the_finger_on_the_phone(self):
        self.from_setting_it_up_to_the_first_yes()

    def test_an_older_iphone_asks_only_after_a_press(self):
        """Before iOS 17.4: a page may ask once without one, and then not any more."""
        self.from_setting_it_up_to_the_first_yes("""let pressed = false;
            addEventListener("click", (e) => { pressed = e.target.matches("dialog .go"); }, true);
            for (const what of ["create", "get"]) {
                const real = navigator.credentials[what].bind(navigator.credentials);
                navigator.credentials[what] = (o) => { const ok = pressed; pressed = false; return ok ? real(o) : Promise.reject(new DOMException("User gesture is not detected.", "NotAllowedError")); };
            }""")

    def from_setting_it_up_to_the_first_yes(self, older=None):
        self.ok("write_file", path="a.txt", content="a\n")
        desk, page = self.desk(), self.screen()
        page.add_init_script("""window.asked = [];  // how the page asks the phone
            for (const what of ["create", "get"]) {
                const real = navigator.credentials[what].bind(navigator.credentials);
                navigator.credentials[what] = (o) => { asked.push([what, o.publicKey]); return real(o); };
            }""")
        if older:
            page.add_init_script(older)
        cdp = page.context.new_cdp_session(page)
        cdp.send("WebAuthn.enable")
        cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {"protocol": "ctap2", "transport": "internal", "hasResidentKey": True, "hasUserVerification": True, "isUserVerified": True,
                                                                  "automaticPresenceSimulation": True}})
        desk.click('[data-phone="pair"]')
        typed = desk.inner_text(".typed")
        page.goto(self.site + "/phone.html")
        self.by_hand(page)
        page.fill("#code", typed)
        page.click("form .go")
        desk.click('[data-phone="yes"]')
        review = self.review(page)
        review.wait_for_selector("#list .item")
        review.click("#keysOpen")
        review.fill("#keyPerson", "Ada")
        self.shot(page, "passkey-phone-1")
        review.click("#keyNew")
        if older:
            page.wait_for_selector("dialog h1")
            self.shot(page, "passkey-phone-older")
            page.click("dialog .go")
        review.wait_for_selector("text=Done. From now on, every yes here takes it.")
        self.assertEqual([(p["site"], p["person"], p["name"]) for p in self.s.review.passkeys.trusted()], [("localhost", "Ada", "Chrome on Android")])
        review.click("#keysClose")
        review.wait_for_selector("text=Nothing has changed since the rehearsal")
        review.click("#apply")
        if older:
            page.click("dialog .link")
            review.wait_for_selector("#note:has-text('your device didn’t confirm that it’s you. Nothing was approved')")
            review.click("#apply")
            page.click("dialog .go")
        review.wait_for_selector('#note:has-text("Applied 1 change")')
        self.assertEqual(self.unit(1)["signed"], "Ada")
        # an Android phone asks for a separate key, held to its back, unless it hears that the phone itself is meant
        asked = page.evaluate("asked.map(([what, o]) => [what, o.hints, what === 'get' ? o.allowCredentials.map((c) => c.transports) : o.authenticatorSelection.authenticatorAttachment])")
        self.assertEqual([x for x in asked if x[0] == "create"][-1], ["create", ["client-device"], "platform"])
        self.assertEqual([x for x in asked if x[0] == "get"][-1], ["get", ["client-device"], [["internal"]]])
        self.shot(page, "passkey-phone-2")
        self.assertEqual(self.problems, [])

    def shot(self, page, name):
        if os.environ.get("REHEARSE_SHOTS"):
            page.screenshot(path=os.path.join(os.environ["REHEARSE_SHOTS"], name + ".png"))


for name in [n for n in dir(test_phone.OnARealPage) if n.startswith("test_")]:
    setattr(FromAPhone, name, None)  # those run in test_phone

if __name__ == "__main__":
    unittest.main()
