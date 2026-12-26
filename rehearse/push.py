"""An alert that a phone shows by itself, also while its browser is closed (Web Push: RFC 8030, 8188, 8291 and 8292).

The computer sends it straight to the push service of the phone's browser, such as Google's or Apple's, at an address that the phone gave when the
person switched alerts on. That service passes it on and can't read it. Python has nothing for this, so the little of the P-256 curve and of
AES-GCM that it takes stands here. What the alert says is sealed once more with the key of the paired phone (phone.py).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
import urllib.error
import urllib.parse

from .core import LOCAL_HOSTS, fetch

SERVICES = ("fcm.googleapis.com", "push.services.mozilla.com", "push.apple.com", "notify.windows.com")
MOST = 3800  # bytes of what an alert says: a push service takes 4096 in all

# the curve

P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296, 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)


def _add(a, b):
    if a is None or b is None:
        return a or b
    if a[0] == b[0]:
        if (a[1] + b[1]) % P == 0:
            return None
        s = (3 * a[0] * a[0] - 3) * pow(2 * a[1], -1, P)
    else:
        s = (b[1] - a[1]) * pow(b[0] - a[0], -1, P)
    x = (s * s - a[0] - b[0]) % P
    return x, (s * (a[0] - x) - a[1]) % P


def _times(k, point):
    out = None
    while k:
        if k & 1:
            out = _add(out, point)
        point, k = _add(point, point), k >> 1
    return out


def new_key():
    return (secrets.randbelow(N - 1) + 1).to_bytes(32, "big")


def _bytes(point):
    return b"\4" + point[0].to_bytes(32, "big") + point[1].to_bytes(32, "big")


def _point(data):
    x, y = int.from_bytes(data[1:33], "big"), int.from_bytes(data[33:], "big")
    if len(data) != 65 or data[0] != 4 or x >= P or y >= P or (y * y - x * x * x + 3 * x - B) % P:
        raise ValueError("that isn't a point on the curve")
    return x, y


def public(key):
    return _bytes(_times(int.from_bytes(key, "big"), G))


def _shared(key, other):
    return _times(int.from_bytes(key, "big"), _point(other))[0].to_bytes(32, "big")


def signed(key, data):
    """ECDSA with SHA-256."""
    d, e = int.from_bytes(key, "big"), int.from_bytes(hashlib.sha256(data).digest(), "big")
    while True:
        k = secrets.randbelow(N - 1) + 1
        r = _times(k, G)[0] % N
        s = pow(k, -1, N) * (e + r * d) % N
        if r and s:
            return r.to_bytes(32, "big") + s.to_bytes(32, "big")


# AES-128-GCM

def _box():
    p = q = 1
    box = [0] * 256
    while True:
        p ^= (p << 1) ^ (0x11B if p & 0x80 else 0)
        for shift in (1, 2, 4):
            q ^= q << shift
        q &= 0xFF
        q ^= 0x09 if q & 0x80 else 0
        x = q ^ (q << 1 | q >> 7) ^ (q << 2 | q >> 6) ^ (q << 3 | q >> 5) ^ (q << 4 | q >> 4)
        box[p & 0xFF] = (x ^ 0x63) & 0xFF
        p &= 0xFF
        if p == 1:
            box[0] = 0x63
            return box


_BOX = _box()
_TWICE = [(x << 1 ^ (0x1B if x & 0x80 else 0)) & 0xFF for x in range(256)]


def _round_keys(key):
    words, r = [list(key[i:i + 4]) for i in range(0, 16, 4)], 1
    for i in range(4, 44):
        w = words[i - 1]
        if i % 4 == 0:
            w = [_BOX[w[1]] ^ r, _BOX[w[2]], _BOX[w[3]], _BOX[w[0]]]
            r = _TWICE[r]
        words.append([a ^ b for a, b in zip(words[i - 4], w)])
    return [sum(words[i:i + 4], []) for i in range(0, 44, 4)]


def _block(keys, data):
    s = [a ^ b for a, b in zip(data, keys[0])]
    for n in range(1, 11):
        s = [_BOX[s[(i + 4 * (i % 4)) % 16]] for i in range(16)]
        if n < 10:
            out = []
            for c in range(0, 16, 4):
                a = s[c:c + 4]
                every = a[0] ^ a[1] ^ a[2] ^ a[3]
                out += [a[i] ^ every ^ _TWICE[a[i] ^ a[(i + 1) % 4]] for i in range(4)]
            s = out
        s = [a ^ b for a, b in zip(s, keys[n])]
    return bytes(s)


def _ghash(h, data):
    y, h = 0, int.from_bytes(h, "big")
    for i in range(0, len(data), 16):
        y ^= int.from_bytes(data[i:i + 16].ljust(16, b"\0"), "big")
        z, v = 0, h
        for bit in range(127, -1, -1):
            if y >> bit & 1:
                z ^= v
            v = v >> 1 ^ (0xE1 << 120 if v & 1 else 0)
        y = z
    return y.to_bytes(16, "big")


def sealed(key, nonce, data):
    keys = _round_keys(key)
    stream = b"".join(_block(keys, nonce + struct.pack(">I", i + 2)) for i in range(-(-len(data) // 16)))
    text = bytes(a ^ b for a, b in zip(data, stream))
    tag = _ghash(_block(keys, bytes(16)), text + bytes(-len(text) % 16) + struct.pack(">QQ", 0, 8 * len(text)))
    return text + bytes(a ^ b for a, b in zip(tag, _block(keys, nonce + b"\0\0\0\1")))


# the message

def _mac(key, data):
    return hmac.new(key, data, hashlib.sha256).digest()


def body(data, theirs, auth, key=None, salt=None):
    """What a push service gets: the alert, for nobody but that browser."""
    key, salt = key or new_key(), salt or secrets.token_bytes(16)
    mine = public(key)
    first = _mac(_mac(auth, _shared(key, theirs)), b"WebPush: info\0" + theirs + mine + b"\1")
    made = _mac(salt, first)
    text = sealed(_mac(made, b"Content-Encoding: aes128gcm\0\1")[:16], _mac(made, b"Content-Encoding: nonce\0\1")[:12], data + b"\2")
    return salt + struct.pack(">IB", 4096, 65) + mine + text


def _un64(text):
    return base64.urlsafe_b64decode(str(text) + "=" * (-len(str(text)) % 4))


def _b64(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def checked(to):
    """A browser's push address as we keep it, or ValueError. Only the services that browsers use are ever asked."""
    if not isinstance(to, dict) or not isinstance(to.get("keys"), dict):
        raise ValueError("that isn't a push address")
    url = urllib.parse.urlsplit(str(to.get("endpoint") or ""))
    host = url.hostname or ""
    known = url.scheme == "https" and any(host == s or host.endswith("." + s) for s in SERVICES)
    if not known and not (os.environ.get("REHEARSE_TEST_PUSH") and host in LOCAL_HOSTS):
        raise ValueError("%s isn't a push service that Rehearse knows" % (host or "that"))
    theirs, auth = _un64(to["keys"].get("p256dh")), _un64(to["keys"].get("auth"))
    _point(theirs)
    if len(auth) != 16:
        raise ValueError("that isn't a push address")
    return {"endpoint": url.geturl(), "keys": {"p256dh": _b64(theirs), "auth": _b64(auth)}}


def send(to, data, key, soon=False):
    """Send an alert. True when that browser doesn't take any more, so that its address can be thrown away."""
    from .phone import SITE
    to = checked(to)
    url = urllib.parse.urlsplit(to["endpoint"])
    said = ".".join(_b64(json.dumps(x, separators=(",", ":")).encode("utf-8")) for x in (
        {"typ": "JWT", "alg": "ES256"}, {"aud": "%s://%s" % (url.scheme, url.netloc), "exp": int(time.time()) + 12 * 3600, "sub": SITE}))
    signature = "%s.%s" % (said, _b64(signed(key, said.encode("ascii"))))
    status = fetch("POST", to["endpoint"], {
        "Authorization": "vapid t=%s, k=%s" % (signature, _b64(public(key))), "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
        "TTL": "43200", "Urgency": "high" if soon else "normal", "Topic": "rehearse"}, body(data[:MOST], _un64(to["keys"]["p256dh"]), _un64(to["keys"]["auth"])),
        timeout=15, stay=True)[0]
    return status in (404, 410)
