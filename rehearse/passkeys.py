"""Approve with your fingerprint or your face (passkeys: WebAuthn, FIDO2).

Without this, whoever has the review page open can approve. With a passkey, every yes takes the person: a finger, a face, or the code that unlocks the computer
or the phone. The browser asks for it, and the device signs with a key that Rehearse never gets: it stays there, or where the system keeps somebody's
passkeys (iCloud Keychain, for example). Rehearse only keeps the public half (passkeys.json).

What is signed is exactly what the person decides about. The browser gets a number made of a random one and of the decision itself: which changes, each
as it was on the screen, and what to do with them. So a signature is good for that decision, once, and for nothing else. It is kept with the changeset
(approvals.jsonl), where anybody can check it later: see `holds`.

A passkey belongs to an address. On the computer that is http://localhost (browsers give none to a number such as 127.0.0.1), and on a phone it is
Rehearse's website, whose page asks for the finger and sends the signature to the computer (phone.py). A new one counts only when somebody who
has one already says so.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.parse

from . import events, plans
from .core import atomic_write, patiently, visible
from .push import G, N, _add, _b64, _point, _times, _un64

FILE, RECORD = "passkeys.json", "approvals.jsonl"
TIME = 300  # seconds to answer a question in
ES256, RS256 = -7, -257
DECIDES = ("/api/apply", "/api/hurry", "/api/undo", "/api/end", "/api/settings")  # what takes a passkey, once there is one


class NotSigned(Exception):
    """Nobody has shown that they are who they have to be. The text is for the person."""


# the arithmetic

def _inside(data, tag, at=0):
    """(what the next piece of DER holds, where the one after it begins)"""
    if data[at] != tag:
        raise ValueError("not the DER that was expected")
    size, at = data[at + 1], at + 2
    if size & 0x80:
        more = size & 0x7F
        size, at = int.from_bytes(data[at:at + more], "big"), at + more
    if at + size > len(data):
        raise ValueError("it ends too early")
    return data[at:at + size], at + size


def _es256(key, data, signature):
    both = _inside(signature, 0x30)[0]
    r, at = _inside(both, 2)
    r, s = int.from_bytes(r, "big"), int.from_bytes(_inside(both, 2, at)[0], "big")
    if not (0 < r < N and 0 < s < N):
        return False
    e, w = int.from_bytes(hashlib.sha256(data).digest(), "big"), pow(s, -1, N)
    found = _add(_times(e * w % N, G), _times(r * w % N, _point(key[-65:])))
    return found is not None and found[0] % N == r


def _rsa(key):
    """(how many bytes, the modulus, the exponent)"""
    parts = _inside(key, 0x30)[0]
    both = _inside(_inside(parts, 3, _inside(parts, 0x30)[1])[0][1:], 0x30)[0]
    n, at = _inside(both, 2)
    return len(n.lstrip(b"\0")), int.from_bytes(n, "big"), int.from_bytes(_inside(both, 2, at)[0], "big")


def _rs256(key, data, signature):
    size, n, e = _rsa(key)
    if size < 256 or len(signature) != size:
        return False
    wanted = b"\0\1" + b"\xff" * (size - 54) + b"\0" + bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(data).digest()
    return hmac.compare_digest(pow(int.from_bytes(signature, "big"), e, n).to_bytes(size, "big"), wanted)


def _usable(alg, key):
    """Whether this is a public key that we can check signatures with."""
    try:
        if alg == ES256:
            return len(key) == 91 and key[:26] == bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200") and _point(key[26:]) is not None
        return alg == RS256 and 256 <= _rsa(key)[0] <= 1024 and _rsa(key)[2] % 2 == 1 and _rsa(key)[2] > 2
    except (ValueError, IndexError, OverflowError):
        return False


def holds(alg, key, data, signature):
    try:
        return (_es256 if alg == ES256 else _rs256)(key, data, signature)
    except (ValueError, IndexError, OverflowError, ZeroDivisionError):
        return False


# what is signed

def decision(path, body):
    """A decision as one text: the same decision always gives the same one."""
    return json.dumps([path, {k: v for k, v in body.items() if k not in ("proof", "patient")}], sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def question(nonce, text):
    """The number that the browser has signed for a decision."""
    return hashlib.sha256(b"rehearse passkey 1\0" + nonce + text.encode("utf-8")).digest()


def _said(proof, kind, asked, origins):
    """What the browser says that it has signed, once it is about this question and comes from our own page: (its bytes, what the device says)"""
    client, device = _un64(proof.get("client")), _un64(proof.get("device"))
    try:
        about = json.loads(client.decode("utf-8"))
    except ValueError:
        about = None
    if not isinstance(about, dict) or about.get("type") != kind or about.get("crossOrigin") is True:
        raise NotSigned("That isn't an answer from a passkey.")
    if not hmac.compare_digest(_un64(about.get("challenge")), asked):
        raise NotSigned("That was for something else. Try again.")
    home = origins.get(about.get("origin"))
    if home is None:
        raise NotSigned("That came from another page (%s)." % visible(str(about.get("origin")))[:80])
    if len(device) < 37 or not hmac.compare_digest(device[:32], hashlib.sha256(home.encode("utf-8")).digest()):
        raise NotSigned("That passkey belongs to another site.")
    if device[32] & 5 != 5:  # somebody was there, and it knew who
        raise NotSigned("Your device didn't ask for your finger, your face or the code that unlocks it, so this doesn't count.")
    return client, device


# those that there are

class Passkeys:
    """The passkeys of this computer, and the questions that are open right now."""

    def __init__(self, session):
        self.s, self.path, self._lock = session, os.path.join(session.home, FILE), threading.RLock()
        self._open, self._known = {}, self._read()

    def _read(self):
        try:
            with patiently(open, self.path, "rb") as f:
                found = json.loads(f.read().decode("utf-8"))
            return found if isinstance(found, dict) and isinstance(found.get("passkeys"), list) else {"passkeys": []}
        except FileNotFoundError:
            return {"passkeys": []}
        except (OSError, ValueError):
            return {"passkeys": [], "broken": True}

    def _all(self):
        """What the file says now. One that vanishes while this rehearsal is open counts on here, unless the person took it away."""
        found = self._read()
        with self._lock:
            there, ended = {p["id"] for p in found["passkeys"]}, float(found.get("ended") or 0)
            lost = [p for p in self._known["passkeys"] if p["id"] not in there and p["id"] not in (found.get("gone") or ()) and p.get("since") and p["added"] > ended]
            self._known = dict(found, passkeys=found["passkeys"] + lost)
            return self._known

    def _write(self, found):
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        atomic_write(self.path, json.dumps({k: v for k, v in found.items() if k != "broken"}, indent=1, ensure_ascii=False).encode("utf-8"))

    def trusted(self):
        return [p for p in self._all()["passkeys"] if p.get("since")]

    def needed(self):
        """Whether a yes takes a passkey here."""
        return bool(self.trusted())

    # where a page can be

    def places(self):
        """{the address that a page of ours has: the site that its passkeys belong to}"""
        from . import phone
        site = urllib.parse.urlsplit(os.environ.get("REHEARSE_PHONE_SITE") or phone.SITE)
        return {"http://localhost:%d" % self.s.review.port: "localhost", "%s://%s" % (site.scheme, site.netloc): site.hostname}

    def site(self, on_phone):
        return list(self.places().values())[1 if on_phone else 0]

    # asking and answering

    def _ask(self, text, **more):
        nonce, now = secrets.token_bytes(32), time.time()
        asked = question(nonce, text)
        with self._lock:
            self._open = {k: v for k, v in self._open.items() if v["until"] > now}
            if len(self._open) > 200:
                raise NotSigned("Too many questions are open. Wait a few minutes.")
            self._open[_b64(asked)] = dict(more, nonce=nonce, text=text, until=now + TIME)
        return _b64(asked)

    def _take(self, proof):
        """The question that this answers. Each takes one answer."""
        try:
            asked = json.loads(_un64(proof.get("client")).decode("utf-8"))["challenge"].rstrip("=")
        except (ValueError, KeyError, TypeError, AttributeError):
            raise NotSigned("That isn't an answer from a passkey.")
        with self._lock:
            it = self._open.pop(asked, None)
        if it is None or it["until"] < time.time():
            raise NotSigned("That took too long, or it was used already. Try again.")
        return _un64(asked), it

    def ask(self, path, body, on_phone=False):
        """What a browser needs to ask for the finger, for this decision."""
        site = self.site(on_phone)
        here = [p for p in self.trusted() if p["site"] == site]
        if not here:
            raise NotSigned("This %s has no passkey yet." % ("phone" if on_phone else "computer"))
        return {"challenge": self._ask(decision(path, body), what="sign"), "site": site, "passkeys": self._named(here), "seconds": TIME}

    @staticmethod
    def _named(passkeys):
        """For the browser: which ones, and how each can be reached. Without that, it may ask for a separate key where the finger is meant."""
        return [{"id": p["id"], "ways": p.get("ways") or []} for p in passkeys]

    def check(self, path, body):
        """Who has signed this decision, as the actor of what follows. NotSigned if nobody has."""
        proof = body.get("proof")
        if not isinstance(proof, dict):
            raise NotSigned("This takes your finger, your face or the code that unlocks your device.")
        asked, it = self._take(proof)
        if it.get("what") != "sign" or it["text"] != decision(path, body):
            raise NotSigned("That was for something else. Try again.")
        client, device = _said(proof, "webauthn.get", asked, self.places())
        p = next((p for p in self.trusted() if p["id"] == proof.get("id")), None)
        if p is None or device[:32] != hashlib.sha256(p["site"].encode("utf-8")).digest():
            raise NotSigned("Rehearse doesn't know that passkey.")
        signature = _un64(proof.get("signature"))
        if not holds(p["alg"], _un64(p["key"]), device + hashlib.sha256(client).digest(), signature):
            raise NotSigned("That signature isn't right.")
        count = int.from_bytes(device[33:37], "big")
        if count and count <= p.get("count", 0):
            raise NotSigned("There seem to be two of this passkey, so it doesn't count any more. Remove it, and make a new one.")
        self._change(p["id"], count=count, used=time.time())
        self._record({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "by": p["person"], "passkey": p["id"], "name": p["name"], "site": p["site"], "alg": p["alg"], "key": p["key"],
                      "decision": it["text"], "nonce": _b64(it["nonce"]), "client": _b64(client), "device": _b64(device), "signature": _b64(signature)})
        return events.person(p["person"], via="passkey", passkey=p["name"])

    def _record(self, signed):
        """Keep the signature with what it was for."""
        with open(os.path.join(self.s.dir, RECORD), "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(signed, ensure_ascii=False) + "\n")

    # making one

    def new(self, person, on_phone=False):
        """What a browser needs to make a passkey."""
        person, site = visible(" ".join(str(person or "").split()))[:60] or events.person()["name"], self.site(on_phone)
        return {"challenge": self._ask("new", what="new", person=person, phone=on_phone), "site": site, "user": _b64(secrets.token_bytes(16)), "person": person, "algorithms": [ES256, RS256],
                "passkeys": self._named(p for p in self._all()["passkeys"] if p["site"] == site), "seconds": TIME}

    def add(self, made, name, on_phone=False):
        """Keep a passkey that a browser has made. The first one counts at once. Any other waits until somebody who has one allows it."""
        asked, it = self._take(made)
        if it.get("what") != "new" or it["phone"] != on_phone:
            raise NotSigned("That was for something else. Try again.")
        _said(made, "webauthn.create", asked, self.places())
        alg, key, id_, ways = made.get("alg"), _un64(made.get("key")), str(made.get("id") or ""), made.get("ways")
        if not _usable(alg, key) or not 16 <= len(_un64(id_)) <= 1023:
            raise NotSigned("Rehearse can't use that kind of passkey.")
        with self._lock:
            found = self._all()
            if found.get("broken"):
                raise NotSigned("%s can't be read. Look at it, or delete it, and try again." % self.path)
            if any(p["id"] == id_ for p in found["passkeys"]):
                raise NotSigned("This one is there already.")
            first = not any(p.get("since") for p in found["passkeys"])
            p = {"id": id_, "name": visible(" ".join(str(name or "").split()))[:60] or ("A phone" if on_phone else "This computer"), "person": it["person"], "site": self.site(on_phone),
                 "alg": alg, "key": _b64(key), "ways": [w for w in ways if re.fullmatch(r"[a-z-]{1,20}", str(w))][:8] if isinstance(ways, list) else [],
                 "count": 0, "added": time.time(), "since": time.time() if first else None}
            found["passkeys"].append(p)
            self._write(found)
            self._known = found
        events.emit("passkey.added", session=self.s.state["session"], passkey=p["name"], person=p["person"], counts=first)
        return p

    def allow(self, id_, actor=None):
        p = self._change(id_, since=time.time())
        if p:
            events.emit("passkey.allowed", session=self.s.state["session"], passkey=p["name"], person=p["person"], actor=actor)
        return p

    def remove(self, id_, actor=None):
        with self._lock:
            found = self._all()
            gone = [p for p in found["passkeys"] if p["id"] == id_]
            found["passkeys"] = [p for p in found["passkeys"] if p["id"] != id_]
            found["gone"] = ((found.get("gone") or []) + [p["id"] for p in gone])[-50:]
            self._write(found)
            self._known = found
        for p in gone:
            events.emit("passkey.removed", session=self.s.state["session"], passkey=p["name"], person=p["person"], actor=actor)
        return bool(gone)

    def _change(self, id_, **new):
        with self._lock:
            found = self._all()
            for p in found["passkeys"]:
                if p["id"] == id_:
                    p.update(new)
                    self._write(found)
                    return p
        return None

    # what the page asks

    def shown(self, on_phone=False):
        """For the review page: whether a yes takes one, whether there is one for where the page is, and which ones there are."""
        found = self._all()
        ended = float(found.get("ended") or 0)
        return {"offer": None if plans.includes(self.s.tier(wait=False), "passkeys") else plans.offer("passkeys"), "needed": any(p.get("since") for p in found["passkeys"]), "here": any(p.get("since") and p["site"] == self.site(on_phone) for p in found["passkeys"]),
                "all": [{k: p.get(k) for k in ("id", "name", "person", "added", "used")} for p in found["passkeys"] if p.get("since")],
                "waiting": [{k: p.get(k) for k in ("id", "name", "person", "added")} for p in found["passkeys"] if not p.get("since")],
                "ended": ended if time.time() - ended < 7 * 86400 else None}

    def do(self, body, on_phone=False, actor=None):
        """The page's own questions about passkeys. What makes one count, or takes one away, takes a passkey itself."""
        what = body.get("do")
        if what in ("new", "add"):
            plans.require(self.s.tier(), "passkeys")
        if what == "move":  # a page at 127.0.0.1 can have no passkey, so it goes on at localhost
            return {"to": self.s.review.address(name="localhost")}
        if what == "ask" and isinstance(body.get("body"), dict):
            return self.ask(str(body.get("path")), body["body"], on_phone)
        if what == "new":
            return self.new(body.get("person"), on_phone)
        if what == "add" and isinstance(body.get("made"), dict):
            self.add(body["made"], body.get("name"), on_phone)
        elif what in ("allow", "remove"):
            waits = not any(p["id"] == body.get("id") for p in self.trusted())
            if self.needed() and not (what == "remove" and waits):  # to turn away one that doesn't count yet takes nothing
                actor = self.check("/api/passkey", body)
            (self.allow if what == "allow" else self.remove)(str(body.get("id")), actor)
        else:
            raise NotSigned("There is nothing to do.")
        return self.shown(on_phone)


def end_all(home):
    """From the terminal, when a device is lost: a yes takes no passkey any more. The review page says for a week that this was done."""
    path = os.path.join(home, FILE)
    try:
        with open(path, "rb") as f:
            had = len([p for p in json.loads(f.read().decode("utf-8"))["passkeys"] if p.get("since")])
    except (OSError, ValueError, KeyError, TypeError):
        had = 0
    if os.path.exists(path):
        atomic_write(path, json.dumps({"passkeys": [], "ended": time.time()}).encode("utf-8"))
    return had
