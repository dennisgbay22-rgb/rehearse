"""What every part of Rehearse shares: references, substitution, change states, hashing and the session store.

A reference stands for a result that does not exist yet. A staged action that will produce something (a web request
that creates a ticket, another tool's action) gets one base reference, rh- followed by eight characters. The agent
writes `rh-k3j9xq2a` for the result's main value, or `rh-k3j9xq2a.url` for one field, anywhere in later steps. When the
action is applied, its real result fills in every reference to it before anything that uses one is sent.

The references are also the dependency map: a change depends on another exactly when its content contains one of the
other's references, which a plain text search finds.
"""
from __future__ import annotations

import base64
import contextlib
import errno
import hashlib
import http.client
import json
import os
import re
import secrets
import socketserver
import time
import sqlite3
import ssl
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import weakref
from http.server import ThreadingHTTPServer

from . import __version__

TOKEN_RE = re.compile(r"rh-[a-z2-7]{8}(?:\.[A-Za-z0-9_\-]+)*")
_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"
# what a bare reference stands for: the first of these fields that the real result has
PRIMARY_KEYS = ("id", "number", "key", "uuid", "name", "url", "html_url", "link", "self")
URL_ALIASES = ("html_url", "web_url", "link", "href", "permalink", "self")

STAGED, APPLYING, APPLIED, FAILED, CONFLICT, DISCARDED, UNKNOWN, SKIPPED = (
    "staged", "applying", "applied", "failed", "conflict", "discarded", "unknown", "skipped")
PENDING = (STAGED, FAILED, CONFLICT, UNKNOWN)
SECRET_RE = re.compile(r"\$\{secret:([A-Za-z_][A-Za-z0-9_]{0,63})\}")
KINDS = {"file": "files", "db": "sql", "web": "web", "email": "email", "tool": "tools"}
SECRET_HEADERS = ("authorization", "proxy-authorization", "x-api-key", "api-key", "cookie", "x-auth-token")
MASK = "••••••"
# how a person does these things here: an agent app that brings Rehearse along has words of its own for them
WORDS = {"review": "run `rehearse review`", "key": "run `rehearse key` with the key you get",
         "mail": "Give Rehearse REHEARSE_SMTP_HOST, REHEARSE_SMTP_USER, REHEARSE_SMTP_PASSWORD and REHEARSE_SMTP_FROM (or "
                 "REHEARSE_EMAIL_DIR to save emails as files instead), then apply again",
         "sender": "set REHEARSE_SMTP_FROM"}

MB = 1024 * 1024
MAX_BODY = MB
TEXT = 5 * MB  # texts up to this size are shown and compared line by line; larger ones are handled like binary files
ROWS_KEEP = 1000     # rows kept to compare when applying
ROWS_HASH = 100000   # rows hashed


def new_token() -> str:
    return "rh-" + "".join(secrets.choice(_ALPHABET) for _ in range(8))


def split_ref(ref: str):
    """'rh-k3j9xq2a.data.url' -> ('rh-k3j9xq2a', ['data', 'url'])."""
    base, _, rest = ref.partition(".")
    return base, [p for p in rest.split(".") if p]


def refs_in(value) -> list:
    """Every reference in a JSON-like value, in order."""
    found = []

    def walk(v):
        if isinstance(v, str):
            found.extend(TOKEN_RE.findall(v))
        elif isinstance(v, dict):
            for k, x in v.items():
                walk(k)
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)

    walk(value)
    return found


def bases_in(value) -> set:
    return {split_ref(r)[0] for r in refs_in(value)}


def look_alikes(text, known) -> list:
    """What looks like a reference in this text, though nothing here is called that, such as Red Hat's rh-python36. Only a piece of a
    longer name, as in rh-postgresql96, doesn't look like one to anybody."""
    return [b for b in sorted(bases_in(text) - set(known)) if re.search(r"(?<![\w-])%s(?![\w-])" % b, text)]


def sha(data):
    if data is None:
        return None
    if isinstance(data, str):
        data = data.encode("utf-8", "surrogatepass")
    return hashlib.sha256(data).hexdigest()


def file_hash(path):
    """A file's SHA-256, read in pieces, or None if there is no such file."""
    if not os.path.isfile(path):
        return None
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for piece in iter(lambda: f.read(MB), b""):
            digest.update(piece)
    return digest.hexdigest()


def text_in(path):
    """A file's text, or None if it isn't UTF-8 text small enough to be handled as one."""
    if os.path.getsize(path) > TEXT:
        return None
    with open(path, "rb") as f:
        data = f.read()
    try:
        return data.decode("utf-8") if b"\0" not in data else None
    except UnicodeDecodeError:
        return None


class NoAnswer(Exception):
    """The database's answer to COMMIT never came, so it may have happened."""


class ToolError(Exception):
    """Said to the agent."""


def file_title(p):
    """What a file change does, in a few words."""
    if p["base"] is None:
        return "Create %s%s" % (p["path"], ", a copy of %s" % p["from"] if p.get("from") else "")
    if not p.get("final_blob"):
        return "Delete %s%s" % (p["path"], ", moved to %s" % p["to"] if p.get("to") else "")
    return "%s %s" % ("Replace" if p.get("raw") and not p.get("hunks") else "Edit", p["path"])


# looking a reference up in a real result

def _scalar(v):
    return isinstance(v, (str, int, float, bool)) and not (isinstance(v, str) and (len(v) > 500 or "\n" in v.strip()))


def _primary(result):
    if _scalar(result):
        return True, result
    if isinstance(result, dict):
        for k in PRIMARY_KEYS:
            if k in result and _scalar(result[k]):
                return True, result[k]
        wrapped = [v for v in result.values() if isinstance(v, dict)]
        if len(wrapped) == 1:  # {"data": {"id": 5, ...}}
            for k in PRIMARY_KEYS:
                if k in wrapped[0] and _scalar(wrapped[0][k]):
                    return True, wrapped[0][k]
    return False, None


def _find(cur, part):
    if part in cur:
        return True, cur[part]
    folded = {str(k).lower(): k for k in cur}
    if part.lower() in folded:
        return True, cur[folded[part.lower()]]
    return False, None


def _step(cur, part):
    if isinstance(cur, dict):
        names = [part] + (list(URL_ALIASES) if part.lower() == "url" else [])
        for name in names:
            ok, v = _find(cur, name)
            if ok:
                return True, v
            wrapped = [w for w in cur.values() if isinstance(w, dict) and _find(w, name)[0]]
            if len(wrapped) == 1:  # one wrapper level, such as {"data": {...}}, is common in APIs
                return _find(wrapped[0], name)
        return False, None
    if isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
        return True, cur[int(part)]
    return False, None


def lookup(result, path):
    """Resolve a reference's field path against a real result: (found, value)."""
    if not path:
        return _primary(result)
    cur = result
    for part in path:
        ok, cur = _step(cur, part)
        if not ok:
            return False, None
    return True, cur


# filling references in

def as_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if value is None:
        return ""
    return str(value)


def sql_escape(text):     # a reference inside an SQL string literal
    return text.replace("'", "''")


HIDDEN_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\xad\u180e\u200b\u2028-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb"
                       "\U000e0000-\U000e007f\ud800-\udfff]")


def visible(text):
    """Text for a person to read, with nothing hidden in it: characters that show nothing, or that turn the text around
    them the other way, are written out, such as [U+202E]."""
    return HIDDEN_RE.sub(lambda m: "[U+%04X]" % ord(m.group(0)), text)


def url_escape(text):     # inside a URL
    return urllib.parse.quote(text, safe=":/@,")


def form_escape(text):    # inside an application/x-www-form-urlencoded body
    return urllib.parse.quote_plus(text)


def json_escape(text):    # inside a JSON text the agent wrote by hand
    return json.dumps(text, ensure_ascii=False)[1:-1]


def header_escape(text):  # inside a header or an email subject or address
    return " ".join(text.splitlines())


def substitute(value, resolve, escape=None):
    """Fill in every reference that resolve(ref) -> (found, value) knows. Returns (new_value, unresolved_refs).

    A string that is exactly one reference takes the real value's type (a number stays a number); a reference inside
    longer text is replaced by the value's text, escaped for where it sits.
    """
    missing = []

    def sub(s):
        refs = TOKEN_RE.findall(s)
        if not refs:
            return s
        if len(refs) == 1 and refs[0] == s.strip():
            ok, val = resolve(refs[0])
            if not ok:
                missing.append(refs[0])
                return s
            return val

        def rep(m):
            ok, val = resolve(m.group(0))
            if not ok:
                missing.append(m.group(0))
                return m.group(0)
            t = as_text(val)
            return escape(t) if escape else t

        return TOKEN_RE.sub(rep, s)

    def walk(v):
        if isinstance(v, str):
            return sub(v)
        if isinstance(v, dict):
            return {(as_text(walk(k)) if isinstance(k, str) else k): walk(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [walk(x) for x in v]
        return v

    out = walk(value)
    return out, sorted(set(missing))


def fill_request(req, resolve):
    """Fill references into a web request, escaped for each place they sit in."""
    headers = req.get("headers") or {}
    ctype = next((str(v) for k, v in headers.items() if k.lower() == "content-type"), "").lower()
    url, m1 = substitute(req["url"], resolve, url_escape)
    headers, m2 = substitute(headers, resolve, header_escape)
    body = req.get("body")
    if isinstance(body, str):
        esc = form_escape if "x-www-form-urlencoded" in ctype else json_escape if "json" in ctype else None
        body, m3 = substitute(body, resolve, esc)
    else:
        body, m3 = substitute(body, resolve)
    return dict(req, url=as_text(url), headers={k: as_text(v) for k, v in headers.items()}, body=body), \
        sorted(set(m1 + m2 + m3))


def fill_email(msg, resolve):
    out, missing = {}, []
    for k, v in msg.items():
        val, m = substitute(v, resolve, None if k == "body" else header_escape)
        if k != "body":
            val = [header_escape(as_text(x)) for x in val] if isinstance(val, list) else header_escape(as_text(val))
        out[k] = val
        missing += m
    return out, sorted(set(missing))


SQL_QUOTED = {  # by whether it's Postgres: texts, names, comments, and what a value can't be written into
    False: re.compile(r"""(?P<text>'(?:[^']|'')*')|(?P<name>"(?:[^"]|"")*"|`(?:[^`]|``)*`)|(?P<comment>--[^\n]*|/\*.*?(?:\*/|\Z))|"""
                      r"""(?P<closed>\[[^\]]*\])""", re.S),
    True: re.compile(r"""(?P<escaped>(?:[eE]|[uU]&)'(?:[^'\\]|\\.|'')*')|(?P<text>'(?:[^']|'')*')|(?P<name>"(?:[^"]|"")*")|"""
                     r"""(?P<comment>--[^\n\r]*)|(?P<closed>\$(?P<tag>\w*)\$.*?\$(?P=tag)\$)""", re.S)}


def comment_end(sql, at):
    """Where a /* comment */ that starts here ends in Postgres, where they nest."""
    deep = 0
    while at < len(sql):
        deep, step = (deep + 1, 2) if sql.startswith("/*", at) else (deep - 1, 2) if sql.startswith("*/", at) else (deep, 1)
        at += step
        if not deep:
            break
    return at


def sql_parts(sql, postgres=False):
    """A statement in pieces, as the database reads it: [(what it is, the piece)], with "code" for what isn't quoted."""
    out, at, start = [], 0, 0
    while at < len(sql):
        if postgres and sql.startswith("/*", at):
            kind, end = "comment", comment_end(sql, at)
        else:
            m = SQL_QUOTED[postgres].match(sql, at)
            if not m:
                at += 1
                continue
            kind, end = next(k for k in ("escaped", "text", "name", "comment", "closed") if m.groupdict().get(k)), m.end()
        if start < at:
            out.append(("code", sql[start:at]))
        out.append((kind, sql[at:end]))
        at = start = end
    return out + ([("code", sql[start:])] if start < len(sql) else [])


def _written(value, kind, postgres):
    """A real value, written so that it stays one value where its placeholder stands in a statement."""
    text = as_text(value)
    if kind == "code":
        if value is None:
            return "NULL"
        if isinstance(value, bool):
            return text.upper() if postgres else str(int(value))
        if not isinstance(value, str) and re.fullmatch(r"-?\d+(\.\d+)?([eE][-+]?\d+)?", text):
            return "(%s)" % text if text.startswith("-") else text
        return "'%s'" % sql_escape(text)
    if kind == "comment":
        return re.sub(r"[\r\n]|\*/|/\*", " ", text)
    if kind == "name":
        return text.replace('"', '""').replace("`", "``" if not postgres else "`")
    return sql_escape(text.replace("\\", "\\\\") if kind == "escaped" else text)


def fill_sql_text(sql, resolve, postgres=False):
    """Fill in the references in a statement's text. In a quoted text the value is escaped for it; on its own it becomes a
    number, NULL or a quoted text, so that no value can turn into a piece of the statement."""
    if not TOKEN_RE.search(sql):
        return sql, []
    missing, out = [], []
    for kind, piece in sql_parts(sql, postgres):
        if TOKEN_RE.search(piece) and (kind == "closed" or kind == "code" and re.search(r"['\"]|\$\w*\$" if postgres else r"['\"`\[]", piece)):
            raise ValueError("a placeholder can't be filled in there; give it in params")

        def fill(m):
            found, value = resolve(m.group(0))
            if not found:
                missing.append(m.group(0))
                return m.group(0)
            return _written(value, kind, postgres)
        out.append(TOKEN_RE.sub(fill, piece))
    return "".join(out), sorted(set(missing))


def fill_sql(statement, resolve, postgres=False):
    sql, m1 = fill_sql_text(statement["sql"], resolve, postgres)
    params, m2 = substitute(statement.get("params") or [], resolve)
    return sql, params, sorted(set(m1 + m2))


# secrets: the agent writes ${secret:NAME}; the value is put in only when the request is sent, and only to the
# hosts that secret is bound to. It is never stored, shown on the review page, or shown to the agent.

class SecretError(ValueError):
    pass


def parse_secrets(specs):
    """'NAME@host[,host...]' items, also separated by ; or new lines -> {NAME: [hosts]}."""
    out = {}
    for spec in specs or ():
        for part in re.split(r"[;\n]", spec or ""):
            part = part.strip()
            if not part:
                continue
            name, sep, hosts = part.partition("@")
            name = name.strip()
            if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name) or not hosts.strip():
                raise ValueError("a secret is NAME@host, for example STRIPE_KEY@api.stripe.com (got %r)" % part)
            out[name] = [h.strip().lower() for h in hosts.split(",") if h.strip()]
    return out


def _host_ok(host, allowed):
    host = (host or "").lower().rstrip(".")
    for h in allowed:
        h = h[2:] if h.startswith("*.") else h
        if host == h or host.endswith("." + h):
            return True
    return False


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def secrets_in(value):
    return sorted({m.group(1) for s in _strings(value) for m in SECRET_RE.finditer(s)})


def _replace(value, regex, getter, escape=None):
    if isinstance(value, str):
        return regex.sub(lambda m: (escape or (lambda t: t))(getter(m)), value)
    if isinstance(value, dict):
        return {_replace(k, regex, getter) if isinstance(k, str) else k: _replace(v, regex, getter, escape)
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_replace(v, regex, getter, escape) for v in value]
    return value


secret_sources = []  # fn(name, environ) -> value or None: a plugin's own places for secrets
_given = {}          # name -> the values that came from one, so that they are hidden in answers too


def secret_value(name, environ):
    """A secret's value, from the environment or from a plugin. It is asked for when the secret is about to be sent."""
    if environ.get(name) is not None:
        return environ[name]
    for source in secret_sources:
        value = source(name, environ)
        if value:
            _given.setdefault(name, set()).add(value)
            return value
    return None


def fill_secrets(req, secrets, environ=None):
    """The request as it is sent, with secret values in. Raises SecretError if a secret isn't allowed here."""
    names = secrets_in(req)
    if not names:
        return req
    environ = os.environ if environ is None else environ
    p = urllib.parse.urlsplit(req["url"])
    host, values = (p.hostname or "").lower(), {}
    for name in names:
        if name not in secrets:
            have = ", ".join("%s (for %s)" % (n, ", ".join(h)) for n, h in sorted(secrets.items())) or "none"
            raise SecretError("${secret:%s} is not a secret Rehearse can send. Secrets it can send: %s. The user names one and its host "
                              "when Rehearse is started, with --secret" % (name, have))
        if not _host_ok(host, secrets[name]):
            raise SecretError("${secret:%s} can only be sent to %s, not to %s" % (
                name, ", ".join(secrets[name]), host or "that address"))
        if p.scheme != "https" and host not in LOCAL_HOSTS:
            raise SecretError("secrets are only sent over https; this request uses %s" % p.scheme)
        values[name] = secret_value(name, environ)
        if values[name] is None:
            raise SecretError("the secret %s is not set in Rehearse's environment" % name)

    def value(m):
        return values[m.group(1)]

    headers = req.get("headers") or {}
    ctype = next((str(v) for k, v in headers.items() if k.lower() == "content-type"), "").lower()
    body = req.get("body")
    if isinstance(body, str):
        esc = form_escape if "x-www-form-urlencoded" in ctype else json_escape if "json" in ctype else None
        body = _replace(body, SECRET_RE, value, esc)
    else:
        body = _replace(body, SECRET_RE, value)
    return dict(req, url=_replace(req["url"], SECRET_RE, value, url_escape),
                headers=_replace(headers, SECRET_RE, value, header_escape), body=body, stay=True)


def _forms(value):
    """The ways a secret can come back: as it is, in a URL, in JSON, or in base64 (alone or as the first half of a pair)."""
    raw = value.encode("utf-8")
    whole = base64.b64encode(raw[:len(raw) // 3 * 3]).decode("ascii")
    return sorted({value, urllib.parse.quote(value), urllib.parse.quote(value, safe=""), urllib.parse.quote_plus(value),
                   json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1], whole,
                   whole.replace("+", "-").replace("/", "_")}, key=len, reverse=True)


def mask_secrets(text, secrets, environ=None):
    """Hide secret values that come back in an answer."""
    if not secrets or not isinstance(text, str):
        return text
    environ = os.environ if environ is None else environ
    for name in sorted(secrets):
        for v in {environ.get(name)} | _given.get(name, set()):
            for form in _forms(v) if v and len(v) >= 6 else ():
                if len(form) >= 6:
                    text = text.replace(form, "${secret:%s}" % name)
    return text


class Unresolved(Exception):
    def __init__(self, refs):
        super().__init__(", ".join(refs))
        self.refs = refs


# the database

def sqlite_authorizer(action, *_):
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


SQL_SECONDS = 30


def in_time(conn, seconds=SQL_SECONDS):
    """From now on, a statement on this connection may take so long. One that never ends would keep everybody waiting, the person who wants to stop it too."""
    end = time.monotonic() + seconds
    conn.set_progress_handler(lambda: time.monotonic() > end, 20000)
    return conn


def sql_problem(e, seconds=SQL_SECONDS):
    """SQLite's error in words."""
    return "it took longer than %d seconds, so it was stopped" % seconds if str(e) == "interrupted" else str(e)


def sqlite_ro(path):
    """A connection that cannot change the database."""
    conn = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(os.path.abspath(path).replace(os.sep, "/")),
                           uri=True, timeout=10)
    try:
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1")
    except sqlite3.OperationalError:
        # a WAL database whose -shm file is missing can't be opened read-only; refuse writes another way
        conn.close()
        conn = sqlite3.connect(path, timeout=10)
        conn.execute("PRAGMA query_only = 1")
    conn.set_authorizer(sqlite_authorizer)
    return in_time(conn)


def norm_row(row):
    return [("x'%s'" % bytes(v).hex()) if isinstance(v, (bytes, memoryview)) else v for v in row]


def read_rows(cur):
    """(columns, first ROWS_KEEP rows, hash of up to ROWS_HASH rows, row count) of a cursor's result."""
    cols = [d[0] for d in cur.description] if cur.description else []
    rows, h, n = [], hashlib.sha256(), 0
    if cols:
        for row in cur:
            row = norm_row(row)
            n += 1
            if n <= ROWS_KEEP:
                rows.append(row)
            h.update(json.dumps(row, default=str, ensure_ascii=False).encode("utf-8"))
            if n >= ROWS_HASH:
                break
    return cols, rows, h.hexdigest(), n


_BEFORE = re.compile(r"\s+|--[^\n]*|/\*.*?\*/", re.S)


def rows_changed(conn, cur, sql, before):
    """How many rows a statement changed in SQLite, or -1 for one that isn't about rows, such as CREATE TABLE. before: conn.total_changes before it.

    Python's sqlite3 leaves that open for a statement that begins with WITH, and in older versions for one that begins with a comment."""
    if cur.rowcount >= 0:
        return cur.rowcount
    if conn.total_changes > before:
        return conn.execute("SELECT changes()").fetchone()[0]
    at, skip = 0, _BEFORE.match(sql)
    while skip:
        at = skip.end()
        skip = _BEFORE.match(sql, at)
    return 0 if re.match(r"(with|insert|replace|update|delete)\b", sql[at:at + 8], re.I) else -1


def rows_hash(rows):
    h = hashlib.sha256()
    for row in rows:
        h.update(json.dumps(row, default=str, ensure_ascii=False).encode("utf-8"))
    return h.hexdigest()


# the web

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
KEPT_ON_THE_WAY = ("accept", "accept-encoding", "accept-language", "range", "user-agent")


def bad_address(url):
    """Why no request can go to this address as it is written, or None. It can still hold placeholders. The reason never quotes the
    address: by the time it is sent, a secret can be in it."""
    if re.search(r"[\x00-\x20\x7f]", url):
        return "there is a space or a line break in it. Inside an address, a space is written as %20"
    try:
        p = urllib.parse.urlsplit(url)
        if "@" in p.netloc:
            return "there is an @ before or in the server's name. A name and a password go in an Authorization header"
        open_ends = SECRET_RE.search(p.netloc) or refs_in(p.netloc)  # it is looked at again with the real values
        if not open_ends:
            host = p.hostname or ""
            if not host:
                return "it names no server"
            if ":" not in host and not re.fullmatch(r"[A-Za-z0-9_.-]+", host.rstrip(".").encode("idna").decode("ascii")):
                return "the server's name has a character that a name can't have"
            p.port  # noqa: B018 - it raises ValueError when this isn't a port
    except ValueError:
        return "the server's name or its port can't be read"
    if not (p.path + p.query).isascii():
        return "a letter such as \u00e9 is written as %C3%A9 after the server's name"
    return None


def _server(url):
    p = urllib.parse.urlsplit(url)
    return p.scheme.lower(), (p.hostname or "").lower(), p.port or {"http": 80, "https": 443}.get(p.scheme.lower())


def same_server(old, new):
    """Whether a redirect stays on the same server (or only moves it from http to https)."""
    try:
        a, b = _server(old), _server(new)
    except ValueError:
        return False
    return a == b or (a[1] == b[1] and (a[0], a[2], b[0], b[2]) == ("http", 80, "https", 443))


ELSEWHERE = (301, 307, 308)  # "not here, send it there": whoever asks for a change gets this instead of it


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Redirects are followed, but another site never gets what was meant for the first one. It gets none of the request's
    own headers, which can hold a password or a key; and a request that carries a ${secret:...} isn't followed there at
    all, because the address itself can hold it. The redirect is then the answer. So it is for a change that is asked to go
    somewhere else: Python would look at the new address instead, and take what it sees there for the change."""

    def __init__(self, stay=False, follow=True):
        self.stay, self.follow = stay, follow

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not self.follow or code in ELSEWHERE and req.get_method() not in ("GET", "HEAD"):
            return None
        if same_server(req.full_url, newurl):
            return super().redirect_request(req, fp, code, msg, headers, newurl)
        if self.stay or not newurl.lower().startswith(("http://", "https://")):
            return None
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            new.headers = {k: v for k, v in new.headers.items() if k.lower() in KEPT_ON_THE_WAY}
        return new


_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Redirects())


# Where systems keep their own list of trusted certificates, for a Python that starts without one.
CA_FILES = ("/etc/ssl/cert.pem",  # macOS (kept up to date by the system), Alpine, some others
            "/etc/ssl/certs/ca-certificates.crt",  # Debian, Ubuntu
            "/etc/pki/tls/certs/ca-bundle.crt")  # Fedora, RHEL


def tls_context():
    """TLS that trusts the system's certificates, plus a company's own CA from REHEARSE_CA_BUNDLE when set.

    A fresh context each call: callers may add to it. Certificates are always checked. Python installed from
    python.org on a Mac trusts no certificate at all until its "Install Certificates" step is run, which would make
    every encrypted request fail; when the default setup trusts nothing, the system's own list is used.
    """
    ctx = ssl.create_default_context()
    if not ctx.cert_store_stats().get("x509_ca"):
        _trust_system_list(ctx)
    bundle = os.environ.get("REHEARSE_CA_BUNDLE")
    if bundle:
        ctx.load_verify_locations(cafile=bundle)
    return ctx


def _trust_system_list(ctx):
    try:
        import certifi  # optional: often installed alongside other tools
        ctx.load_verify_locations(cafile=certifi.where())
        return
    except Exception:  # noqa: BLE001 - not installed, or unusable: try the system's files
        pass
    for path in CA_FILES:
        if os.path.isfile(path):
            try:
                ctx.load_verify_locations(cafile=path)
                return
            except (OSError, ssl.SSLError):
                continue


def _opener(url, stay=False, follow=True):
    """Local addresses are reached directly; everything else goes the way the system is set up (HTTPS_PROXY,
    NO_PROXY), with tls_context's trust: the system's certificates, and REHEARSE_CA_BUNDLE as well when set."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host in LOCAL_HOSTS:
        return urllib.request.build_opener(urllib.request.ProxyHandler({}), _Redirects(stay, follow))
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=tls_context()), _Redirects(stay, follow))


def strip_password(url):
    """A database URL as it may be shown and stored: without its password. ValueError when it isn't clear where that ends."""
    try:
        p = urllib.parse.urlsplit(url)
    except ValueError:
        p = None
    # past the server, an @ belongs to a password with a / or the like in it, or to a user's name in the query
    if p is None or "@" in p.path + p.fragment or any(
            "@" in x and x.split("=", 1)[0].lower() not in ("user", "username", "role") for x in p.query.split("&")):
        raise ValueError("this database URL can't be read. If its password has any of / ? # [ ] in it, write them as "
                         "%2F %3F %23 %5B %5D.")
    netloc = p.netloc
    if "@" in netloc:
        userinfo, host = netloc.rsplit("@", 1)
        user = userinfo.split(":", 1)[0]
        netloc = (user + "@" if user else "") + host
    query = p.query
    if query:
        query = urllib.parse.urlencode([(k, v) for k, v in urllib.parse.parse_qsl(query, keep_blank_values=True)
                                        if k.lower() not in ("password", "pass", "pwd", "sslpassword")])
    return urllib.parse.urlunsplit((p.scheme, netloc, p.path, query, p.fragment))


class NoLookupHTTPServer(ThreadingHTTPServer):
    """A threading HTTP server that doesn't ask the network for this computer's name when it starts.

    http.server looks the name up (socket.getfqdn) only to fill a field nothing here reads, and on
    some Macs that lookup waits about half a minute before it gives up, which made Rehearse slow to
    start there."""

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def ping_review(session_dir, timeout=1.0):
    """The review server's details if a Rehearse is serving this session right now, else None."""
    try:
        with open(os.path.join(session_dir, "server.json"), "rb") as f:
            info = json.loads(f.read().decode("utf-8"))
        base = info.get("ping") or "http://127.0.0.1:%d" % int(info["port"])
        req = urllib.request.Request(base + "/api/ping", headers={"X-Rehearse-Key": info["key"]})
        opener = _DIRECT
        if base.startswith("https:"):  # this computer's own review server, maybe with a company certificate
            ctx = ssl.create_default_context()
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                 urllib.request.HTTPSHandler(context=ctx))
        with opener.open(req, timeout=timeout) as r:
            if json.loads(r.read().decode("utf-8")).get("session") == info.get("session"):
                return info
    except Exception:
        pass
    return None


class CutOff(ConnectionError):
    """An answer that broke off in the middle. status: what it had said by then."""

    def __init__(self, status):
        super().__init__("the answer broke off in the middle")
        self.status = status


def _all_of(answer, status):
    """What an answer says. Its first half alone isn't taken for the whole."""
    try:
        raw = answer.read(MAX_BODY + 1)
    except http.client.IncompleteRead:
        raise CutOff(status) from None
    left = getattr(answer, "length", None)
    if left and len(raw) <= MAX_BODY:
        raise CutOff(status)
    return raw


def fetch(method, url, headers=None, body=None, timeout=30, stay=False, follow=True, longest=None):
    """One real HTTP request: (status, headers, text, parsed JSON or None). With stay=True (it carries a secret), a
    redirect to another site is the answer rather than followed; with follow=False every one is. timeout: how long there may be silence.
    longest: how long it may take altogether, twice that if nothing is said. A server that sends a letter every now and then would keep everybody waiting."""
    box, longest = [], longest or 2 * timeout

    def go():
        try:
            box.append((_fetch(method, url, headers, body, timeout, stay, follow), None))
        except BaseException as e:  # noqa: BLE001 - it is raised where it was asked for
            box.append((None, e))
    thread = threading.Thread(target=go, daemon=True, name="rehearse-request")
    try:
        thread.start()
    except RuntimeError:  # no threads in a web page (the live demo)
        go()
    else:
        thread.join(longest)
    if not box:
        raise TimeoutError("not within %d seconds" % longest)
    answer, error = box[0]
    if error is not None:
        raise error
    return answer


def _fetch(method, url, headers, body, timeout, stay, follow):
    why = bad_address(url)
    if why:  # before anything is sent, so it certainly did not happen
        raise ValueError("The address can't be used: %s." % why)
    headers = {str(k): as_text(v) for k, v in (headers or {}).items()}
    if not any(k.lower() == "user-agent" for k in headers):
        headers["User-Agent"] = "rehearse/" + __version__
    data = None
    if isinstance(body, bytes):
        data = body
    elif body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode("utf-8")
            if not any(k.lower() == "content-type" for k in headers):
                headers["Content-Type"] = "application/json"
        else:
            data = as_text(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        try:
            resp = _opener(url, stay, follow).open(req, timeout=timeout)
            status, rh = resp.status, dict(resp.headers)
        except urllib.error.HTTPError as e:
            resp, status, rh = e, e.code, dict(e.headers or {})
        with resp:
            raw = _all_of(resp, status)
    except http.client.InvalidURL as e:
        raise ValueError("The address can't be used: %s" % e) from None
    except http.client.HTTPException as e:
        if isinstance(e, OSError):
            raise
        raise ConnectionError("what came back isn't an answer that can be read (%s)" % type(e).__name__) from None
    text = raw[:MAX_BODY].decode("utf-8", "replace")
    try:
        parsed = json.loads(text) if text.strip() else None
    except ValueError:
        parsed = None
    return status, rh, text, parsed


# disk

WINDOWS = os.name == "nt"


def patiently(do, *args, seconds=3):
    """do(*args). Windows refuses to open or replace a file as long as somebody else has it in hand: a virus scanner, or another part of Rehearse that
    reads it. That is over in a moment, so there it is tried again before it counts."""
    end = time.monotonic() + seconds
    while True:
        try:
            return do(*args)
        except PermissionError:
            if not WINDOWS or time.monotonic() > end:
                raise
            time.sleep(0.01)


def _on_the_disk(path):
    """Wait until the disk knows a file by its new name too, and not only what is in it. Otherwise a power cut in the next seconds can bring back the file
    that was there before."""
    try:
        if WINDOWS:
            with open(path, "r+b") as f:
                os.fsync(f.fileno())
            return
        fd = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        if sys.platform == "darwin":  # a Mac's disk keeps what it was told in a memory of its own, until it is asked like this
            import fcntl
            with open(path, "rb") as f:
                fcntl.fcntl(f.fileno(), fcntl.F_FULLFSYNC)
    except (OSError, AttributeError):  # not every disk can say so
        pass


TEMPORARY = ".rehearse-tmp-"


def atomic_write(path, data, mode=0o600, name=None, sure=False):
    """Write a file so that a crash leaves either the old content or the new, never a mix. data is bytes, or a file to
    copy; with name(sha256) given, that says where it goes, None for nowhere. Returns the content's SHA-256. sure: it is there even if the power
    fails the moment after."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=TEMPORARY)
    digest = hashlib.sha256()
    try:
        with os.fdopen(fd, "wb") as f:
            for piece in [data] if isinstance(data, bytes) else iter(lambda: data.read(MB), b""):
                digest.update(piece)
                f.write(piece)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        to = name(digest.hexdigest()) if name else path
        patiently(os.replace, tmp, to) if to else os.unlink(tmp)
        if sure and to:
            _on_the_disk(to)
        return digest.hexdigest()
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def sweep(folder):
    """Take away what was left of a file that was being written there when Rehearse was killed."""
    try:
        for e in list(os.scandir(folder)):
            if e.name.startswith(TEMPORARY) and e.is_file(follow_symlinks=False) and time.time() - e.stat(follow_symlinks=False).st_mtime > 2:
                os.unlink(e.path)
    except OSError:
        pass


def within(path, root):
    """Whether a file's folder is really inside root, links followed."""
    folder, root = (os.path.normcase(os.path.realpath(p)) for p in (os.path.dirname(path), root))
    return folder == root or folder.startswith(root.rstrip(os.sep) + os.sep)


def spelled(path):
    """A full path without links, with the names that the disk itself has for it. A Mac finds a file under a name with other capitals too, and so does a disk
    of Windows' that Linux uses. Whatever decides by names has to look at the name that is there. (On Windows, realpath does this.)"""
    if os.name == "nt":
        return path
    done, parts = os.sep, [p for p in path.split(os.sep) if p]
    for i, part in enumerate(parts):
        at, other = os.path.join(done, part), part.swapcase()
        try:
            here = os.lstat(at)
        except OSError:  # from here on nothing is there yet
            return os.path.join(done, *parts[i:])
        try:
            if not part.isascii() or other != part and os.path.samestat(os.lstat(os.path.join(done, other)), here):
                names = os.listdir(done)
                if part not in names:
                    at = os.path.join(done, next((n for n in names if _same(os.path.join(done, n), here)), part))
        except OSError:  # the usual case: there is no such name
            pass
        done = at
    return done


def _same(path, st):
    try:
        return os.path.samestat(os.lstat(path), st)
    except OSError:
        return False


class Busy(Exception):
    """Another program has this rehearsal open."""


_held = {}  # the rehearsals that this program has open: {folder: [the file that says so, how often]}


def let_go(folder):
    """This program has it open no longer. (Windows deletes no folder in which a file is open.)"""
    folder = os.path.realpath(folder)
    mine = _held.get(folder)
    if mine:
        mine[1] -= 1
        if not mine[1]:
            del _held[folder]
            mine[0].close()


def hold(folder, patience=0, by=None):
    """Take a rehearsal for this program alone, for as long as `by` lives in it. If two had it open, each would know only of its own approvals, and the same
    change could happen twice. The system lets go of it when the program ends, however it ends. Raises Busy after `patience` seconds."""
    folder, end = os.path.realpath(folder), time.monotonic() + patience
    if folder in _held:
        _held[folder][1] += 1
        if by is not None:
            weakref.finalize(by, let_go, folder)
        return
    try:
        f = open(os.path.join(folder, "open"), "a+b")
    except OSError:  # nothing can be written there, so nothing can be approved there either
        return
    while True:
        try:
            if WINDOWS:
                import msvcrt
                f.seek(1 << 30)  # Windows lets nobody read what is locked. There is nothing at this place, so a backup program isn't in the way
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _held[folder] = [f, 1]
            if by is not None:
                weakref.finalize(by, let_go, folder)
            return
        except ImportError:  # no such thing here (the live demo in a web page)
            return
        except OSError as e:
            if e.errno not in (errno.EAGAIN, errno.EACCES, errno.EDEADLK, errno.EWOULDBLOCK):
                return  # a disk that knows no locks, such as some of those in a network
            if time.monotonic() > end:
                f.close()
                raise Busy("another Rehearse has this rehearsal open") from None
            time.sleep(0.1)


@contextlib.contextmanager
def alone(home, folder, what="round", patience=15):
    """Two rehearsals of the same folder can be approved at the same moment. Then one after the other looks whether something has changed, and writes: so the
    second one sees what the first has done, and neither loses its work in silence. If the first takes longer than `patience` seconds, because it waits for a
    website perhaps, the second goes on. Each file is still compared and written in one turn of its own."""
    f, end = None, time.monotonic() + patience
    try:
        os.makedirs(os.path.join(home, "locks"), mode=0o700, exist_ok=True)
        f = open(os.path.join(home, "locks", hashlib.sha256((what + ":" + os.path.normcase(os.path.realpath(folder))).encode("utf-8", "surrogatepass")).hexdigest()[:32]), "a+b")
        while True:
            try:
                if WINDOWS:
                    import msvcrt
                    f.seek(1 << 30)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as e:
                if e.errno not in (errno.EAGAIN, errno.EACCES, errno.EDEADLK, errno.EWOULDBLOCK) or time.monotonic() > end:
                    break
                time.sleep(0.01)
    except (ImportError, OSError):  # no such thing here, or nothing can be written there
        pass
    try:
        yield
    finally:
        if f is not None:
            f.close()  # and the lock goes with it


def is_open(folder):
    """Whether another program has this rehearsal open."""
    if ping_review(folder):
        return True
    if os.path.realpath(folder) in _held:
        return False
    try:
        hold(folder)
    except Busy:
        return True
    let_go(folder)
    return False


class Turns:
    """A rehearsal's lock. Whoever sits at the review page, and the clock, go before the agent, however many calls it makes at once."""

    def __init__(self):
        self._lock, self._waiting, self._count = threading.RLock(), 0, threading.Lock()

    def __enter__(self):
        if not self._lock.acquire(blocking=False):
            with self._count:
                self._waiting += 1
            try:
                self._lock.acquire()
            finally:
                with self._count:
                    self._waiting -= 1
        return self

    def __exit__(self, *_):
        self._lock.release()

    def let_others_first(self, seconds=30):
        end = time.monotonic() + seconds
        while self._waiting and time.monotonic() < end:
            time.sleep(0.002)


class Store:
    """One session on disk: state.json, written atomically after every change, and content-addressed blobs."""

    def __init__(self, root):
        self.root = root
        os.makedirs(os.path.join(root, "blobs"), mode=0o700, exist_ok=True)

    @property
    def state_path(self):
        return os.path.join(self.root, "state.json")

    def put_blob(self, text: str) -> str:
        h = sha(text)
        path = self.path(h)
        if not os.path.exists(path):
            atomic_write(path, text.encode("utf-8", "surrogatepass"))
        return h

    def blob(self, h: str) -> str:
        with open(self.path(h), "rb") as f:
            data = f.read()
        if sha(data) != h:
            raise ValueError("the stored content %s has been changed" % h[:12])
        return data.decode("utf-8", "surrogatepass")

    def path(self, h):
        if h != "new" and not re.fullmatch(r"[0-9a-f]{64}", str(h)):  # a changeset can come from a repository
            raise ValueError("%r is not the name of a stored content" % str(h)[:80])
        return os.path.join(self.root, "blobs", h)

    def _unless_there(self, h):
        return None if os.path.exists(self.path(h)) else self.path(h)

    def put_bytes(self, data):
        return atomic_write(self.path("new"), data, name=self._unless_there)

    def put_file(self, path):
        """Copy a file aside, of any size. Returns the SHA-256 it is kept under."""
        with open(path, "rb") as f:
            return atomic_write(self.path("new"), f, name=self._unless_there)

    def keep(self, path, h):
        """Keep a file that is about to be replaced or deleted. A link costs nothing; where links don't work, it is copied."""
        if not os.path.exists(self.path(h)):
            try:
                os.link(path, self.path(h))
            except (OSError, NotImplementedError, AttributeError):
                self.put_file(path)
        return h

    def take(self, h, path, mode):
        """Put a kept content in place, byte for byte."""
        def intact(digest):
            if digest != h:
                raise OSError("the stored content for %s was damaged, so it was not put in place" % path)
            return path
        with open(self.path(h), "rb") as f:
            atomic_write(path, f, mode, name=intact)

    def save(self, state, sure=False):
        atomic_write(self.state_path, json.dumps(state, indent=1, ensure_ascii=False).encode("utf-8"), sure=sure)

    def load(self):
        with patiently(open, self.state_path, "rb") as f:
            return json.loads(f.read().decode("utf-8"))
