"""A small Postgres client in pure Python.

The version 3 wire protocol with TLS, and sign-in with SCRAM-SHA-256 (Postgres's default, tied to the TLS connection
where the server offers that), MD5 or a password. Enough for Rehearse to read, rehearse and apply changes, with
nothing to install. Results look like a DB-API cursor (description, rowcount, iteration), so the rest of Rehearse
treats them as it treats SQLite's.
"""
from __future__ import annotations

import base64
import datetime
import getpass
import hashlib
import hmac
import json
import os
import secrets
import socket
import ssl
import stringprep
import struct
import time
import unicodedata
import urllib.parse

from .core import tls_context

INT_TYPES = {20, 21, 23, 26, 28, 29}
FLOAT_TYPES = {700, 701}
JSON_TYPES = {114, 3802}
BROKEN = "08006"
MOST_ROWS, MOST_BYTES = 100_000, 64 * 1024 * 1024  # more than this from one query is never what an agent needs
SIGNED_WITH = {  # how a certificate says what it was signed with, and the hash that then stands for it (RFC 5929)
    "2a864886f70d010104": "sha256", "2a864886f70d010105": "sha256", "2a864886f70d01010e": "sha224",  # RSA: MD5, SHA-1, ...
    "2a864886f70d01010b": "sha256", "2a864886f70d01010c": "sha384", "2a864886f70d01010d": "sha512",
    "2a8648ce3d0401": "sha256", "2a8648ce3d040301": "sha224", "2a8648ce3d040302": "sha256",  # ECDSA
    "2a8648ce3d040303": "sha384", "2a8648ce3d040304": "sha512"}
PSS, SHA2 = "2a864886f70d01010a", {"608648016503040201": "sha256", "608648016503040202": "sha384", "608648016503040203": "sha512"}


class PgError(Exception):
    def __init__(self, fields):
        self.fields = fields
        self.code = fields.get("C", "")
        self.over = self.code.startswith("08") or fields.get("V") in ("FATAL", "PANIC")  # it took the connection with it
        self.message = fields.get("M", "error")
        text = self.message
        if fields.get("D"):
            text += " (%s)" % fields["D"]
        if fields.get("H"):
            text += " Hint: %s" % fields["H"]
        super().__init__(text)


class Result:
    def __init__(self, columns, types, rows, tag, sources=None):
        self.columns, self.types, self.rows, self.tag = columns, types, rows, tag
        self.sources = sources or [(0, 0)] * len(columns)  # (table oid, column number) each column comes from
        self.description = [(c,) for c in columns] if columns else None
        words = (tag or "").split()
        self.rowcount = int(words[-1]) if words and words[-1].isdigit() else -1

    def __iter__(self):
        return iter(self.rows)

    def dicts(self):
        return [dict(zip(self.columns, r)) for r in self.rows]


def parse_url(url):
    """Connection settings from a postgres:// URL, with the usual environment variables as defaults."""
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("postgres", "postgresql"):
        raise ValueError("a Postgres URL starts with postgres://")
    q = {k: v[-1] for k, v in urllib.parse.parse_qs(u.query.replace("+", "%2B")).items()}
    hostpart = u.netloc.rsplit("@", 1)[1] if "@" in u.netloc else u.netloc
    if hostpart.lower().startswith("%2f"):  # a socket folder, such as %2Fvar%2Frun%2Fpostgresql
        host = urllib.parse.unquote(hostpart.split(":", 1)[0])
    else:
        host = u.hostname or ""
    host = q.get("host") or host or os.environ.get("PGHOST") or "localhost"
    try:
        port = int(q.get("port") or u.port or os.environ.get("PGPORT") or 5432)
        if "," in host + hostpart:
            raise ValueError
    except ValueError:
        raise ValueError("a Postgres URL names one server, and its port is a number, such as postgres://user@db.example.com:5432/shop") from None
    user = urllib.parse.unquote(u.username or "") or q.get("user") or os.environ.get("PGUSER") or getpass.getuser()
    password = urllib.parse.unquote(u.password) if u.password is not None else (
        q.get("password") or os.environ.get("PGPASSWORD"))
    database = urllib.parse.unquote(u.path.lstrip("/")) or q.get("dbname") or os.environ.get("PGDATABASE") or user
    root = q.get("sslrootcert") or os.environ.get("PGSSLROOTCERT")
    return {"host": host, "port": port, "user": user, "password": password, "database": database,
            "sslmode": q.get("sslmode") or os.environ.get("PGSSLMODE") or ("verify-full" if root == "system" else "prefer"),
            "sslrootcert": None if root == "system" else root,
            "channel_binding": q.get("channel_binding") or os.environ.get("PGCHANNELBINDING") or "prefer",
            "connect_timeout": float(q.get("connect_timeout") or 10),
            "application_name": q.get("application_name") or "rehearse", "options": q.get("options") or os.environ.get("PGOPTIONS")}


class Connection:
    def __init__(self, url=None, **settings):
        self.settings = parse_url(url) if url else {}
        self.settings.update(settings)
        self.sock, self.status, self.server = None, "I", {}
        self.bound = False  # whether the sign-in was tied to this TLS connection
        self._buf = bytearray()

    # connecting

    def connect(self):
        try:
            return self._connect()
        except BaseException:
            self.close()
            raise

    def _connect(self):
        s = self.settings
        timeout = s.get("connect_timeout", 10)
        if s["host"].startswith("/"):
            sock = self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            sock.connect(os.path.join(s["host"], ".s.PGSQL.%d" % s["port"]))
            tls_ok = False
        else:
            sock = self.sock = socket.create_connection((s["host"], s["port"]), timeout=timeout)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # or each query can wait 40 ms for nothing
            tls_ok = True
        mode = s.get("sslmode", "prefer")
        if tls_ok and mode != "disable":
            sock.sendall(struct.pack("!ii", 8, 80877103))
            answer = sock.recv(1)
            if answer == b"S":
                root = s.get("sslrootcert")
                if mode in ("verify-ca", "verify-full") or mode == "require" and root:  # as libpq does
                    if root:  # only what this authority signed counts then, however plain its certificates are
                        ctx = ssl.create_default_context(cafile=root)
                        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
                    else:
                        ctx = tls_context()
                    ctx.check_hostname = mode == "verify-full" or not root  # a public authority signs for everyone
                else:  # require and prefer encrypt without checking the certificate, as libpq does
                    ctx = ssl.create_default_context()
                    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
                sock = ctx.wrap_socket(sock, server_hostname=s["host"])
            elif mode in ("require", "verify-ca", "verify-full"):
                raise PgError({"M": "the server doesn't offer TLS, and sslmode=%s needs it" % mode})
            self.sock = sock
        sock.settimeout(s.get("timeout", 120))
        params = {"user": s["user"], "database": s["database"], "application_name": s.get("application_name"),
                  "client_encoding": "UTF8", "DateStyle": "ISO", "options": s.get("options")}
        body = struct.pack("!i", 196608) + b"".join(
            k.encode() + b"\0" + str(v).encode("utf-8") + b"\0" for k, v in params.items() if v) + b"\0"
        self.sock.sendall(struct.pack("!i", len(body) + 4) + body)
        self._authenticate()
        while True:
            kind, data = self._read()
            if kind == b"S":
                k, v = data.rstrip(b"\0").split(b"\0", 1) if b"\0" in data.rstrip(b"\0") else (data, b"")
                self.server[k.decode()] = v.decode(errors="replace")
            elif kind == b"Z":
                self.status = data[:1].decode()
                return self
            elif kind == b"E":
                raise PgError(_fields(data))

    def _authenticate(self):
        s = self.settings
        while True:
            kind, data = self._read()
            if kind == b"E":
                raise PgError(_fields(data))
            if kind != b"R":
                raise PgError({"M": "unexpected message during sign-in"})
            code = struct.unpack("!i", data[:4])[0]
            if s.get("channel_binding") == "require" and code != 10 and not (code == 0 and self.bound):
                raise PgError({"M": "channel_binding=require, but the server signs in without it"})
            if code == 0:
                return
            if code in (3, 5, 10) and not s.get("password"):
                raise PgError({"M": "the server asks for a password: put it in the URL or PGPASSWORD"})
            if code == 3:
                if not isinstance(self.sock, ssl.SSLSocket) and s.get("sslmode") != "disable" and not self._here():
                    raise PgError({"M": "the server asks for the password itself and offers no encryption, so it wasn't sent. If that is how "
                                        "it should be, add sslmode=disable to the URL"})
                self._send(b"p", s["password"].encode("utf-8") + b"\0")
            elif code == 5:
                inner = hashlib.md5((s["password"] + s["user"]).encode("utf-8")).hexdigest()
                outer = hashlib.md5(inner.encode("ascii") + data[4:8]).hexdigest()
                self._send(b"p", b"md5" + outer.encode("ascii") + b"\0")
            elif code == 10:
                mechanisms = [m for m in data[4:].split(b"\0") if m]
                bound = self._certificate_hash() if s.get("channel_binding") != "disable" else None
                plus = bound is not None and b"SCRAM-SHA-256-PLUS" in mechanisms
                if not plus and s.get("channel_binding") == "require":
                    raise PgError({"M": "channel_binding=require needs a server that offers it, over TLS"})
                if not plus and b"SCRAM-SHA-256" not in mechanisms:
                    raise PgError({"M": "the server's sign-in methods aren't supported: %s" % mechanisms})
                self._scram(s["password"], bound, plus)
            else:
                raise PgError({"M": "the server asks for a sign-in method that isn't supported (%d)" % code})

    def _here(self):
        """Whether the server is on this computer, so that nothing goes over a network."""
        if self.sock.family not in (socket.AF_INET, socket.AF_INET6):
            return True
        address = self.sock.getpeername()[0]
        return address == "::1" or address.startswith(("127.", "::ffff:127."))

    def _certificate_hash(self):
        """What stands for the server's certificate when a sign-in is tied to the TLS connection, or None without TLS."""
        if not isinstance(self.sock, ssl.SSLSocket):
            return None
        certificate = self.sock.getpeercert(binary_form=True)
        name = signature_hash(certificate) if certificate else None
        return hashlib.new(name, certificate).digest() if name else None

    def _scram(self, password, bound=None, plus=False):
        """Sign in without sending the password. With `plus` it is tied to this TLS connection, so that nobody in between can
        pass it on. "y" tells a server that this client could have, so that nobody can hide that the server offers it."""
        header = "p=tls-server-end-point,," if plus else "y,," if bound is not None else "n,,"
        nonce = base64.b64encode(secrets.token_bytes(18)).decode("ascii")
        first_bare = "n=,r=" + nonce
        first = (header + first_bare).encode("utf-8")
        self._send(b"p", (b"SCRAM-SHA-256-PLUS\0" if plus else b"SCRAM-SHA-256\0") + struct.pack("!i", len(first)) + first)
        kind, data = self._read()
        if kind == b"E":
            raise PgError(_fields(data))
        server_first = data[4:].decode("utf-8")
        attrs = dict(x.split("=", 1) for x in server_first.split(","))
        if not attrs.get("r", "").startswith(nonce):
            raise PgError({"M": "the server's sign-in answer doesn't match"})
        salted = hashlib.pbkdf2_hmac("sha256", prepared(password).encode("utf-8"), base64.b64decode(attrs["s"]),
                                     int(attrs["i"]))
        client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
        stored = hashlib.sha256(client_key).digest()
        final_bare = "c=%s,r=%s" % (base64.b64encode(header.encode("ascii") + (bound if plus else b"")).decode("ascii"), attrs["r"])
        message = ",".join([first_bare, server_first, final_bare]).encode("utf-8")
        proof = bytes(a ^ b for a, b in zip(client_key, hmac.new(stored, message, hashlib.sha256).digest()))
        self._send(b"p", (final_bare + ",p=" + base64.b64encode(proof).decode("ascii")).encode("utf-8"))
        kind, data = self._read()
        if kind == b"E":
            raise PgError(_fields(data))
        server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
        expected = base64.b64encode(hmac.new(server_key, message, hashlib.sha256).digest()).decode("ascii")
        if data[4:].decode("utf-8").strip() != "v=" + expected:
            raise PgError({"M": "the server couldn't prove it knows the password"})
        self.bound = plus

    # talking

    def _send(self, kind, payload=b""):
        self._send_together((kind, payload))

    def _send_together(self, *messages):
        """Send messages, each (kind, payload), in one piece: one trip to the database however many there are."""
        if self.sock is None:
            raise PgError({"C": BROKEN, "M": "the connection to the database is closed"})
        try:
            self.sock.sendall(b"".join(k + struct.pack("!i", len(p) + 4) + p for k, p in messages))
        except OSError as e:
            self._broke(e)

    def _broke(self, why):
        self.close()
        raise PgError({"C": BROKEN, "M": "the connection to the database broke (%s)" % why}) from None

    def _recv(self, n):
        while len(self._buf) < n:
            try:
                chunk = self.sock.recv(max(65536, n - len(self._buf)))
            except OSError as e:
                self._broke(e)
            if not chunk:
                self._broke("it was closed")
            self._buf += chunk
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _read(self):
        head = self._recv(5)
        kind, length = head[:1], struct.unpack("!i", head[1:])[0]
        return kind, self._recv(length - 4)

    def end(self):
        """Take back the open transaction, if the connection is still there to have one."""
        if self.sock is not None:
            self.simple("ROLLBACK")

    def simple(self, sql):
        """Run statements without parameters (transaction control)."""
        self._send(b"Q", sql.encode("utf-8") + b"\0")
        error, tag = None, None
        while True:
            kind, data = self._read()
            if kind == b"E":
                error = _fields(data)
            elif kind == b"C":
                tag = data.rstrip(b"\0").decode()
            elif kind == b"Z":
                self.status = data[:1].decode()
                if error:
                    raise PgError(error)
                return tag

    def _arrays(self, sql):
        """Which of $1, $2 ... (from 0) Postgres takes to be arrays. For anything else, a list is written as JSON."""
        self._send_together((b"P", b"\0" + sql.encode("utf-8") + b"\0" + struct.pack("!h", 0)), (b"D", b"S\0"), (b"S", b""))
        kinds, error = [], None
        while True:
            kind, data = self._read()
            if kind == b"t":
                kinds = struct.unpack("!%dI" % (len(data) // 4), data[2:])
            elif kind == b"E":
                error = _fields(data)
            elif kind == b"Z":
                self.status = data[:1].decode()
                if error:
                    raise PgError(error)
                found = self.query("SELECT oid::bigint FROM pg_catalog.pg_type WHERE typcategory = 'A' AND oid = ANY($1::text::oid[])",
                                   ["{%s}" % ",".join(map(str, kinds))])
                return {i for i, kind in enumerate(kinds) if [kind] in found.rows}

    def query(self, sql, params=()):
        """One statement, with $1, $2 ... parameters, through the extended protocol (which refuses several
        statements at once)."""
        params = params or []
        arrays = self._arrays(sql) if any(isinstance(v, list) for v in params) else ()
        values = [_array(v).encode("utf-8") if i in arrays and isinstance(v, list) else _to_text(v) for i, v in enumerate(params)]
        bind = b"\0\0" + struct.pack("!hh", 0, len(values))
        for v in values:
            bind += struct.pack("!i", -1) if v is None else struct.pack("!i", len(v)) + v
        bind += struct.pack("!h", 0)
        self._send_together((b"P", b"\0" + sql.encode("utf-8") + b"\0" + struct.pack("!h", 0)), (b"B", bind),
                            (b"D", b"P\0"), (b"E", b"\0" + struct.pack("!i", 0)), (b"S", b""))
        columns, types, sources, rows, tag, error, size = [], [], [], [], None, None, 0
        while True:
            kind, data = self._read()
            if kind == b"T":
                columns, types, sources = _describe(data)
            elif kind == b"D":
                rows.append(_row(data, types))
                size += len(data)
                if len(rows) > MOST_ROWS or size > MOST_BYTES:
                    self.close()  # the rest isn't worth waiting for, and a closed connection takes everything back
                    raise PgError({"M": "it returns more than %s: narrow it down, or count and add up in the query itself" % (
                        "{:,} rows".format(MOST_ROWS) if len(rows) > MOST_ROWS else "%d MB" % (MOST_BYTES // 1048576))})
            elif kind == b"C":
                tag = data.rstrip(b"\0").decode()
            elif kind == b"E":
                error = _fields(data)
            elif kind == b"Z":
                self.status = data[:1].decode()
                if error:
                    raise PgError(error)
                return Result(columns, types, rows, tag, sources)

    def close(self):
        sock, self.sock = self.sock, None
        if sock is not None:
            try:
                sock.sendall(b"X" + struct.pack("!i", 4))
            except OSError:
                pass
            sock.close()


def prepared(password):
    """The password as the server keeps it. The same letter can be written in more than one way (SASLprep, RFC 4013); what that
    doesn't allow, such as an emoji, stays as it is, as in Postgres itself."""
    if password.isascii():
        return password
    out = unicodedata.normalize("NFKC", "".join(" " if stringprep.in_table_c12(c) else c for c in password if not stringprep.in_table_b1(c)))
    never = (stringprep.in_table_a1, stringprep.in_table_c12, stringprep.in_table_c21_c22, stringprep.in_table_c3, stringprep.in_table_c4,
             stringprep.in_table_c5, stringprep.in_table_c6, stringprep.in_table_c7, stringprep.in_table_c8, stringprep.in_table_c9)
    if not out or any(test(c) for c in out for test in never):
        return password
    if any(map(stringprep.in_table_d1, out)) and (any(map(stringprep.in_table_d2, out)) or not (
            stringprep.in_table_d1(out[0]) and stringprep.in_table_d1(out[-1]))):  # from right to left, and not all of it
        return password
    return out


def signature_hash(certificate):
    """The name of the hash that a certificate (DER) was signed with, as RFC 5929 wants it, or None when it has none."""
    def part(at):
        """Where the content of the DER value at this position starts and ends."""
        size, at = certificate[at + 1], at + 2
        if size & 0x80:
            n = size & 0x7F
            size, at = int.from_bytes(certificate[at:at + n], "big"), at + n
        return at, at + size
    try:
        inside = part(part(part(0)[0])[1])  # past what was signed: how it was signed
        kind = part(inside[0])
        oid, rest = certificate[kind[0]:kind[1]].hex(), certificate[kind[1]:inside[1]].hex()
    except IndexError:
        return None
    if oid == PSS:  # its hash is among its settings, and SHA-1 when it isn't
        return next((name for x, name in SHA2.items() if x in rest), "sha256")
    return SIGNED_WITH.get(oid)


def connect(url, **settings):
    """A connection, signed in. One that breaks before that has done nothing yet, so it is tried again: a hosted database may be
    moving to another machine."""
    for wait in (0.3, 1.5, None):
        try:
            return Connection(url, **settings).connect()
        except (PgError, ConnectionResetError, ConnectionAbortedError, ssl.SSLEOFError) as e:
            if wait is None or isinstance(e, PgError) and e.code != BROKEN:
                raise
        time.sleep(wait)


def _fields(data):
    out = {}
    for part in data.split(b"\0"):
        if part:
            out[chr(part[0])] = part[1:].decode("utf-8", "replace")
    return out


def _describe(data):
    n = struct.unpack("!h", data[:2])[0]
    pos, columns, types, sources = 2, [], [], []
    for _ in range(n):
        end = data.index(b"\0", pos)
        columns.append(data[pos:end].decode("utf-8"))
        pos = end + 1
        table, attnum, oid, _, _, _ = struct.unpack("!ihihih", data[pos:pos + 18])
        types.append(oid)
        sources.append((table, attnum))
        pos += 18
    return columns, types, sources


def _row(data, types):
    n = struct.unpack("!h", data[:2])[0]
    pos, out = 2, []
    for i in range(n):
        size = struct.unpack("!i", data[pos:pos + 4])[0]
        pos += 4
        if size < 0:
            out.append(None)
            continue
        raw = data[pos:pos + size]
        pos += size
        out.append(_from_text(raw, types[i] if i < len(types) else 25))
    return out


def _from_text(raw, oid):
    text = raw.decode("utf-8", "replace")
    try:
        if oid in INT_TYPES:
            return int(text)
        if oid in FLOAT_TYPES:
            return float(text)
        if oid == 1700:  # 40.50 stays as it is written, so that nothing is rounded
            return int(text) if text.lstrip("-").isdigit() else text
        if oid == 16:
            return text == "t"
        if oid in JSON_TYPES:
            return json.loads(text)
    except ValueError:
        return text
    return text


def _array(value):
    """A list as Postgres writes an array: {"1","two",NULL}."""
    return "{%s}" % ",".join("NULL" if v is None else _array(v) if isinstance(v, list) else
                             '"%s"' % _to_text(v).decode("utf-8").replace("\\", "\\\\").replace('"', '\\"') for v in value)


def _to_text(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return b"true" if value else b"false"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return b"\\x" + bytes(value).hex().encode("ascii")
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False).encode("utf-8")
    if isinstance(value, (datetime.date, datetime.datetime, datetime.time)):
        return value.isoformat().encode("ascii")
    return str(value).encode("utf-8")
