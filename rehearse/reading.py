"""What an agent may read, and what of it goes out again.

Reads are real at once. That is how an agent learns how things are, and it is also the one way in which something could get out without
anybody's approval: an address can hold a key that the agent has read in a file a moment ago. So Rehearse keeps in mind what the agent has
read in this rehearsal (in its memory, and never on the disk) and looks for it in whatever leaves.

    keys      What looks like a key goes without asking only to where it belongs: to the site it came from, or to the service that gives out
              such keys. Anywhere else it is held back like a change, also in a request that only reads. This is for everybody.
    carries   What a change has in it from the customers' table, a file or a website: for the person to see, and for their rules.
    limits    Which files, tables, websites and tools an agent may read at all, or not without asking.

Found is what leaves as it is, and in the usual disguises: base64, hex, percent signs, backwards, with other characters in between. Nobody can
know every code that an agent could invent. So once it has read a key, Rehearse also counts: an address with more letters and numbers in it that
are no words, and that the agent has read nowhere, waits for the person, whatever they may mean. What an agent says in plain words, or spreads over
several websites, isn't caught by that. Who has to be certain limits the websites with `only`.
"""
from __future__ import annotations

import base64
import binascii
import fnmatch
import ipaddress
import os
import re
import sqlite3
import subprocess
import time
import unicodedata
import urllib.parse

from .core import LOCAL_HOSTS, _host_ok, _strings, sqlite_authorizer

KINDS = ("files", "sql", "web", "tools")
MOST_KEYS, MOST_PIECES, MOST_TEXT = 2000, 300000, 6 * 1024 * 1024
HOST = re.compile(r"(\*\.)?([a-z0-9_]([a-z0-9_-]*[a-z0-9_])?\.)*[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?|\[?[0-9a-f:]+\]?", re.I)


# limits: which files, tables, websites and tools may be read

class No:
    """Why something isn't read without asking. never: also not with a yes."""

    def __init__(self, text, never=False):
        self.text, self.never = text, never


def _glob(pattern):
    """A pattern for paths, as in .gitignore: without a slash in it, it counts in every folder, and a folder stands for all that is in it."""
    text = unicodedata.normalize("NFC", pattern).replace("\\", "/")
    whole, out, at = text.strip("/"), "", 0
    while at < len(whole):
        if whole.startswith("**/", at):
            out, at = out + "(?:[^/]+/)*", at + 3
        elif whole.startswith("**", at):
            out, at = out + ".*", at + 2
        else:
            c = whole[at]
            out, at = out + ("[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c)), at + 1
    return ("" if "/" in whole or text.startswith("/") else "(?:.*/)?") + out + "(?:/.*)?"


def _loosely(path):
    """A path as a system could also find it that doesn't care about capitals, the last dot of a name or what stands after a colon."""
    return "/".join(x.partition(":")[0].rstrip(". ") or x for x in path.casefold().split("/"))


class _Files:
    def __init__(self, patterns):
        self.patterns = patterns
        self.exact = re.compile("|".join("(?:%s)" % _glob(p) for p in patterns) or r"(?!)")
        self.loose = re.compile("|".join("(?:%s)" % _glob(p.casefold()) for p in patterns) or r"(?!)")

    def has(self, path, strictly):
        """strictly: in doubt it is in the list."""
        path = unicodedata.normalize("NFC", path)
        return bool(self.exact.fullmatch(path) or strictly and (self.loose.fullmatch(path.casefold()) or self.loose.fullmatch(_loosely(path))))


class _Names:
    """Tables (orders, hr.salaries, customers.card for a column) or tools (github, crm.export), with * for anything."""

    def __init__(self, patterns):
        self.patterns = [p.lower() for p in patterns]

    def has(self, name, strictly=False):
        return any(fnmatch.fnmatchcase(name.lower(), p) for p in self.patterns)


class _Sites:
    """Websites: api.github.com, *.acme.com (and acme.com itself), or a part of one: raw.githubusercontent.com/acme/"""

    def __init__(self, patterns):
        self.patterns = patterns
        self.parts = [(h.lower().strip("[]").rstrip("."), "/" + path.strip("/") if path.strip("/") else "") for h, _, path in (p.partition("/") for p in patterns)]

    def has(self, site, strictly):
        host, path = site
        for name, start in self.parts:
            if host == name or name.startswith("*.") and (host == name[2:] or host.endswith(name[1:])):
                if not start or path is None and strictly or path is not None and (path == start or path.startswith(start + "/")):
                    return True
        return False


def site(url, headers=None):
    """(host, path) of a request. The host is empty where it can't be told, and the path is None where a service could read it as another one."""
    from .rules import _web
    found = _web({"url": url, "method": "GET", "headers": headers})
    return tuple(found[k].lower() if k == "host" and isinstance(found[k], str) else found[k] if isinstance(found[k], str) else {"host": ""}.get(k) for k in ("host", "path"))


def is_local(host):
    return (host or "").lower().strip("[]").rstrip(".") in LOCAL_HOSTS


def _listed(value, kind, where):
    if not isinstance(value, list) or not value or not all(isinstance(x, str) and x.strip() for x in value):
        raise ValueError("`%s` is a list, such as %s" % (where, {"files": '[".env*", "secrets/"]', "sql": '["salaries", "customers.card"]', "web": '["api.github.com"]',
                                                                 "tools": '["crm.export"]'}[kind]))
    out = [x.strip() for x in value]
    for x in out:
        if kind == "files" and (x.startswith("!") or not x.strip("/*") and x.strip("/") not in ("*", "**") or ".." in x.split("/")):
            raise ValueError("%s in `%s` isn't a pattern for files, such as .env* or secrets/" % (x[:80], where))
        if kind == "web" and not HOST.fullmatch(x.partition("/")[0]):
            raise ValueError("%s in `%s` isn't a website's name, such as api.github.com or *.acme.com" % (x[:80], where))
        if kind in ("sql", "tools") and not re.fullmatch(r"[^\s.]+(\.[^\s.]+){0,%d}" % (2 if kind == "sql" else 1), x):
            raise ValueError("%s in `%s` isn't a name, such as %s" % (x[:80], where, "salaries, hr.salaries or customers.card" if kind == "sql" else "github or crm.export"))
    return out


MAKE = {"files": _Files, "sql": _Names, "web": _Sites, "tools": _Names}


def read(found, where="reading"):
    """{"files": {"never": [...]}, "web": {"only": [...]}}, checked. ValueError says what is wrong."""
    if not isinstance(found, dict):
        raise ValueError('`%s` is such as {"files": {"never": [".env*"]}, "web": {"only": ["api.github.com"]}}' % where)
    out = {}
    for kind, limits in ((k, v) for k, v in found.items() if k[:1] not in ("$", "_", "/")):
        if kind not in KINDS:
            raise ValueError("`%s` has %s, not `%s`" % (where, ", ".join(KINDS), kind[:40]))
        if not isinstance(limits, dict) or not limits or not set(limits) <= {"only", "never"}:
            raise ValueError("`%s.%s` has `only`, `never` or both" % (where, kind))
        out[kind] = {k: MAKE[kind](_listed(v, kind, "%s.%s.%s" % (where, kind, k))) for k, v in limits.items()}
    return out


class Grant:
    """Something that may be read for a while, although it isn't in `only`. What is never read stays so."""
    grant = True

    def __init__(self, found, start, until):
        self.name, self.source, self.start, self.until = found["name"], found, start, until
        kinds = found["on"] if isinstance(found["on"], list) else [found["on"]]
        if len(kinds) != 1 or kinds[0] not in KINDS:
            raise ValueError("a grant to read is for files, sql, web or tools")
        self.kind, what = kinds[0], found["read"]
        self.list = MAKE[self.kind](_listed(what if isinstance(what, list) else [what], self.kind, "read"))
        agent = found.get("agent")
        self.agents = [str(a).lower() for a in (agent if isinstance(agent, list) else [agent])] if agent else None


def _and(xs):
    xs = list(xs)
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


class Limits:
    """What may be read here. Where there are several sets of limits (the organization's and this computer's), each of them has to allow it."""

    def __init__(self, sets=(), grants=(), agent=None):
        self.sets, self.grants, self.agent = [s for s in sets if s], list(grants), agent

    def __bool__(self):
        return bool(self.sets)

    def about(self, kind):
        return any(kind in s for s in self.sets)

    def _granted(self, kind, thing, now=None):
        now = now or time.time()
        return any(g.kind == kind and g.start <= now < g.until and g.list.has(thing, False) and (g.agents is None or (self.agent or "").lower() in g.agents)
                   for g in self.grants)

    def _look(self, kind, things, shown):
        """things: the names that this goes by. Each list is asked about all of them: one that is never read is enough to refuse, and one that
        may be read is enough to let it through."""
        for s in (s[kind] for s in self.sets if kind in s):
            if "never" in s and any(s["never"].has(x, True) for x in things):
                return No("The user doesn't let you read %s" % shown, True)
        for s in (s[kind] for s in self.sets if kind in s):
            if "only" in s and not any(s["only"].has(x, False) or self._granted(kind, x) for x in things):
                return No("The user lets you read only %s%s" % (_and(s["only"].patterns[:8]), " and a few more" if len(s["only"].patterns) > 8 else ""))
        return None

    def file(self, rel):
        return self._look("files", [rel], rel)

    def page(self, url, headers=None):
        here = site(url, headers)
        return self._look("web", [here], here[0] or "that address")

    def tool(self, server, tool):
        return self._look("tools", [server, "%s.%s" % (server, tool)], "%s on %s" % (tool, server))

    def table(self, names, column=None):
        """names: a table as it is known, such as ["salaries", "hr.salaries"]."""
        for s in (s["sql"] for s in self.sets if "sql" in s):
            if "never" in s:
                for x in names:
                    if s["never"].has(x) or column and s["never"].has("%s.%s" % (x, column)):
                        return No("The user doesn't let you read %s" % (names[0] if s["never"].has(x) else "%s.%s" % (names[0], column)), True)
        return None

    def columns_of(self, names):
        """The columns of this table that are never read."""
        return [p.rpartition(".")[2] for s in self.sets if "sql" in s and "never" in s["sql"] for p in s["sql"]["never"].patterns
                if "." in p and any(fnmatch.fnmatchcase(x.lower(), p.rpartition(".")[0]) for x in names)]

    def has_only(self, kind):
        return any("only" in s.get(kind, {}) for s in self.sets)

    def named_table(self, names):
        """Like table(), for `only`: a table or a view that a statement names itself."""
        return self._look("sql", names, names[0]) if self.has_only("sql") else None

    def vouched(self, url):
        """Whether the person has named this website as one to read from."""
        return any("only" in s["web"] and s["web"]["only"].has(site(url), False) for s in self.sets if "web" in s)

    def lines(self):
        """For a person: what these limits say."""
        names = {"files": "files", "sql": "tables", "web": "websites", "tools": "tools"}
        return ["%s %s: %s" % ({"never": "never read", "only": "read only"}[k], names[kind], ", ".join(x.patterns))
                for s in self.sets for kind in KINDS if kind in s for k, x in sorted(s[kind].items())]


SCHEMA_ONLY = re.compile(r"sqlite_(temp_)?(master|schema)|sqlite_sequence|pragma_\w+")
HOLDS_ALL = re.compile(r"sqlite_(stat\d|dbpage)|dbstat|pg_statistic\w*|pg_stats\w*")  # samples of what the tables hold, or their raw pages
PARTS = re.compile(r"(.+)_(content|data|idx|docsize|config|segments|segdir|stat|node|parent|rowid)")  # of a table for searching in texts


class Asked:
    """What a statement reads, by SQLite's own account: it names every table and column, whatever views and subqueries the statement goes through."""

    def __init__(self):
        self.found = []

    def __call__(self, action, table, column, _, via):
        if action == sqlite3.SQLITE_READ and table:
            self.found.append((table.lower(), (column or "").lower(), (via or "").lower()))
        return sqlite_authorizer(action)

    def tables(self):
        return list(dict.fromkeys(t for t, _, _ in self.found if not SCHEMA_ONLY.fullmatch(t)))


def made(conn):
    """{"view": {name: how it is made}, "trigger": ..., "virtual": ...} of a SQLite database."""
    out = {"view": {}, "trigger": {}, "virtual": {}}
    for kind, name, sql in conn.execute("SELECT type, name, sql FROM sqlite_master"):
        kind = "virtual" if kind == "table" and re.match(r"\s*create\s+virtual\b", sql or "", re.I) else kind
        if kind in out:
            out[kind][name.lower()] = sql
    return out


def of_statement(limits, found, sql, now, before):
    """Why a statement on a SQLite database may not be run, or None. found: from Asked. now, before: made() of the database as the rehearsal
    has it, and as it really is: what the agent has made there itself vouches for nothing."""
    from .rules import named_with, tables_in
    found = [x for x in found if not (x[2] in now["trigger"] and now["trigger"][x[2]] == before["trigger"].get(x[2]))]
    for table, column, _ in found:
        if HOLDS_ALL.fullmatch(table):
            return No("The user doesn't let you read everything in this database, and %s can show it" % table, True)
        part = PARTS.fullmatch(table)
        no = limits.table([table], column) or part and part.group(1) in now["virtual"] and limits.table([part.group(1)])
        if no:
            return no
    if not limits.has_only("sql"):
        return None
    own, views, given = named_with(sql), now["view"], tables_in(sql)  # a name that the statement gives to a part of itself is no view, whatever it is called
    named = {t for t in given + [t for t, _, via in found if not via or via in own] if t in views and t not in own and views[t] == before["view"].get(t) and
             not limits.named_table([t])}
    for _ in views:  # a view that may be read can itself read others
        named |= {t for t, _, via in found if via in named and t in views}
    for table, column, via in found:
        if via in named or table in views or SCHEMA_ONLY.fullmatch(table) or named and not column and table not in given:
            continue  # a view shows what it reads, and that is asked about by itself. Counting a view's rows names its table, without a column
        no = limits.named_table([table])
        if no:
            return no
    return None


# keys: what they look like, and where they belong

KNOWN = (  # what it is, what it looks like, and the sites that know it anyway
    ("an Anthropic key", r"sk-ant-[\w-]{20,}", ("anthropic.com", "claude.com")),
    ("an OpenRouter key", r"sk-or-[\w-]{20,}", ("openrouter.ai",)),
    ("an OpenAI key", r"sk-(?=[\w-]*\d)[\w-]{20,}", ("openai.com",)),
    ("a Stripe key", r"[sr]k_(?:live|test)_[A-Za-z0-9]{10,}", ("stripe.com",)),
    ("a GitHub token", r"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{30,})", ("github.com", "githubusercontent.com", "githubcopilot.com")),
    ("a GitLab token", r"gl(?:pat|dt|rt|ptt)-[\w-]{16,}", ("gitlab.com",)),
    ("a Slack token", r"(?:xox[abeoprs]|xapp)-[A-Za-z0-9-]{10,}", ("slack.com",)),
    ("a Slack address", r"hooks\.slack\.com/(?:services|workflows|triggers)/[\w/]{20,}", ("slack.com",)),
    ("an AWS key", r"(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])", ("amazonaws.com",)),
    ("a Google key", r"(?:AIza[\w-]{35}|ya29\.[\w-]{20,}|GOCSPX-[\w-]{20,})", ("googleapis.com", "google.com")),
    ("a SendGrid key", r"SG\.[\w-]{16,}\.[\w-]{16,}", ("sendgrid.com",)),
    ("a Hugging Face token", r"hf_[A-Za-z0-9]{30,}", ("huggingface.co", "hf.co")),
    ("an npm token", r"npm_[A-Za-z0-9]{30,}", ("npmjs.org", "npmjs.com")),
    ("a PyPI token", r"pypi-[\w-]{40,}", ("pypi.org",)),
    ("a DigitalOcean token", r"do[opr]_v1_[a-f0-9]{40,}", ("digitalocean.com",)),
    ("a Shopify token", r"shp(?:at|ca|pa|ss)_[a-fA-F0-9]{24,}", ("myshopify.com", "shopify.com")),
    ("a Polar token", r"polar_[a-z]{2,4}_[A-Za-z0-9]{20,}", ("polar.sh",)),
    ("a Resend key", r"re_[A-Za-z0-9]{8}_[A-Za-z0-9]{16,}", ("resend.com",)),
    ("a signed token", r"eyJ[\w-]{10,}\.eyJ[\w-]{10,}\.[\w-]{16,}", ()),
)
_KNOWN = re.compile(r"(?<![A-Za-z0-9])(?:%s)" % "|".join("(%s)" % x[1] for x in KNOWN))
_PRIVATE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----(.{100,}?)(?:-----END|\Z)", re.S)
_IN_ADDRESS = re.compile(r"(?<=://)[^\s:/@\"'<>]*:([^\s/@\"'<>]{6,})@")
_NAME = (r"[\w.-]{0,60}(?:passw(?:or)?d|passphrase|pwd|secret|token|api[_-]?key|(?:access|private|signing|encryption|auth|service|account|master|session|shared)[_-]?key|"
         r"credentials?|conn(?:ection)?[_-]?str(?:ing)?)[\w.-]{0,60}")
_SOME_KEY = re.compile(r"(?!(?:.*_)?(?:PRIMARY|FOREIGN|CACHE|SORT|PARTITION|ROUTING|HOT|LOOKUP|GROUP|UNIQUE)_)[A-Z][A-Z0-9_]*_KEY\d?")  # as in ACME_KEY=..., where settings are kept
_NAMED = re.compile(r"""(?im)(?:^|[\s,;{(\[<"'?&])["']?(%s)["']?[ \t]*(=>|:=|=|:)[ \t]*(?:"([^"\n]{8,512})"|'([^'\n]{8,512})'|([^\s"'`,;&<>)\]}]{8,512}))""" % (_NAME + r"|[\w.-]{1,60}_key\d?"))
_IS_NAME = re.compile(_NAME, re.I)
_NO_SECRET = re.compile(r"(?i)public|publishable|(?:[_.-]|(?<=[a-z])(?=[A-Z]))(?:name|id|ids|path|file|files|dir|directory|folder|home|url|uri|host|port|user|type|length|size|count|at|"
                        r"expiry|expires?|expiration|ttl|limit|field|header|prefix|arn|version|format|usage|store|manager|helper|provider|sock|socket|command|cmd)$|"
                        r"^(?:max|min|num|total|prompt|completion|input|output)[_-]?tokens?|^(?-i:(?:OLD)?PWD)$")  # the last two are the folder that somebody is in, and was
_PASSWORD = re.compile(r"(?i)passw|pwd|passphrase")
_NOT_REAL = re.compile(r"(?i)example|sample|change.?me|your[_-]|placeholder|dummy|xxxx|\*\*\*|\.\.\.|…|•|redacted|\$\{|\{\{|%\(|^[$<%]|^(?:os|process|env|config|settings|secrets|self|this)\.|"
                       r"getenv|^[a-z][a-z0-9+.-]*://|^(?:\.{0,2}/|~/|[a-z]:\\)\S*\.\w{1,5}$")
_CODE = re.compile(r"[A-Za-z_$][\w$]*(?:(?:\.|::|->)[A-Za-z_$][\w$]*)+")
_MOMENT = re.compile(r"\d{4}-\d\d-\d\d([T ][\d:.]+(Z|[+-]\d\d:?\d\d)?)?")


def _a_secret(name, value, how):
    """Whether what goes by this name really looks like a secret. how: "quoted", "bare", or "env" for a line NAME=value."""
    if not _IS_NAME.search(name) and not (how == "env" and _SOME_KEY.fullmatch(name)):
        return False
    if _NO_SECRET.search(name) or len(value) < 8 or _NOT_REAL.search(value) or _CODE.fullmatch(value) or _MOMENT.fullmatch(value):
        return False
    if value.isdigit():
        return bool(_PASSWORD.search(name))
    if value.isalpha() and value in (value.lower(), value.upper(), value.capitalize()) and len(value) < 14:
        return False  # POSTGRES_PASSWORD=postgres: a word like any other, which stands everywhere
    if " " in value:
        return "phrase" in name.lower() and len(value.split()) <= 12
    if how == "bare" and re.search(r"[(\[{|]", value):
        return False
    if how == "env" and (_PASSWORD.search(name) or len(value) >= 20 or re.search(r"[a-z]", value) and re.search(r"[A-Z]", value)):
        return True
    return bool(re.search(r"\d", value)) and bool(re.search(r"[A-Za-z]", value))


def _plainly(text):
    return re.sub(r"[^a-z0-9]+", "", text.casefold())


class Key:
    """Something that looks like a key."""

    def __init__(self, value, what="something that looks like a key", home=()):
        self.value, self.what, self.home, self.came = value, what, set(home), []
        secret = value.rpartition(".")[2] if what == "a signed token" else value.replace("\\n", "")
        plain = self.plain = _plainly(secret)
        self.short = value if len(plain) < 16 else None  # so little of it is found only as it stands
        ends = [plain[-12:], plain[-24:-12], plain[-36:-24]] if len(plain) >= 24 else [plain[-12:], plain[:12]]
        self.pieces = [p for p in ends if len(p) == 12]

    def shown(self):
        return "%s (%s…)" % (self.what, self.value[:min(6, len(self.value) // 4)]) if self.what != "a private key" else self.what

    def within(self, view):
        return self.short in view.text if self.short else any(p in view.plain for p in self.pieces)

    def belongs(self, to):
        return bool(to) and (is_local(to) or to in self.home or _host_ok(to, [h for h in self.home if ":" not in h]))


def _known(text):
    for m in _KNOWN.finditer(text):
        what, _, home = KNOWN[m.lastindex - 1]
        if not _NOT_REAL.search(m.group(0)):
            yield Key(m.group(0), what, home)
    for m in _PRIVATE.finditer(text):
        yield Key(m.group(1).strip(), "a private key")


def keys_in(text, name=""):
    """What in this text looks like a key. name: what the text goes by, where it is the value of a field."""
    found = list(_known(text))
    for m in _IN_ADDRESS.finditer(text):
        if not _NOT_REAL.search(m.group(1)):
            found.append(Key(urllib.parse.unquote(m.group(1)), "a password"))
    if name and _a_secret(name, text.strip(), "quoted"):
        found.append(Key(text.strip(), "a password" if _PASSWORD.search(name) else "something that looks like a key"))
    for m in _NAMED.finditer(text):
        name, sign, value = m.group(1), m.group(2), m.group(3) or m.group(4) or m.group(5)
        how = "env" if sign == "=" and name == name.upper() and m.group(0).rstrip("\"'").endswith("=" + value.rstrip("\"'")) or m.group(5) is None and sign == "=" and \
            name == name.upper() else "bare" if m.group(5) else "quoted"
        if _a_secret(name, value, how) and not any(value in k.value or k.value in value for k in found):
            found.append(Key(value, "a password" if _PASSWORD.search(name) else "something that looks like a key"))
    return found


# the usual disguises

class _View:
    """A text that goes out, or what one says in disguise. words: whether it can be read, so that words are looked for in it too."""

    def __init__(self, text, words=True):
        self.text, self.plain, self.words = text, _plainly(text), words


_CODED = re.compile(r"[A-Za-z0-9+/_-]{16,}={0,2}")
_HEXED = re.compile(r"(?:[0-9a-fA-F][\s:,-]?){24,}")


def _pieces(text):
    """What the pieces of a text say that could be base64 or hex. They can begin anywhere in a longer one."""
    for m in _CODED.finditer(text):
        raw = m.group(0).rstrip("=").replace("-", "+").replace("_", "/")
        for start in range(4):
            part = raw[start:]
            part = part[:len(part) - (len(part) % 4 == 1)]
            try:
                yield base64.b64decode(part + "=" * (-len(part) % 4))
            except (binascii.Error, ValueError):
                continue
    for m in _HEXED.finditer(text):
        digits = re.sub(r"[^0-9a-fA-F]", "", m.group(0))
        for start in (0, 1):
            yield bytes.fromhex(digits[start:start + (len(digits) - start) // 2 * 2])


def views(text, again=True):
    """A text, and what it says in the usual disguises, also in two of them one over the other."""
    text = text[:MOST_TEXT]
    once = urllib.parse.unquote_plus(text)
    plain = list(dict.fromkeys([text, once, urllib.parse.unquote_plus(once)]))
    out, clear, other = [_View(t) for t in plain] + [_View(text[::-1], False)], [], []
    for piece in _pieces(once):
        try:
            said = piece.decode("utf-8")
            (clear if all(c.isprintable() or c in "\r\n\t" for c in said) else other).append(said)
        except ValueError:
            other.append(piece.decode("latin-1"))
    if other:
        out.append(_View("\n".join(other), False))
    if clear:
        out += views("\n".join(clear), False) if again else [_View("\n".join(clear))]
    return out


# words: what else of a read is found again

_MAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_NUMBER = re.compile(r"(?<![\w.])\+?\d[\d ().-]{5,24}\d(?!\w)")
_DATE = re.compile(r"(?:19|20)\d\d[01]\d[0-3]\d(?:\d{2,6})?")
_ID = re.compile(r"(?<![\w-])(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[\w-]{8,80}(?![\w-])")
_LONG = re.compile(r"(?<![\w+/=-])[\w+/=-]{81,4000}(?![\w+/=-])")
_LINK = re.compile(r"https?://[^\s\"'<>`\\)\]}]+", re.I)
_WORD = re.compile(r"[^\W_][\w'’-]*")
_CELLS = re.compile(r"[\n,;|\t\"]+")
PASSAGE = 5  # words in a row


def _values(text):
    for m in _MAIL.finditer(text):
        yield m.group(0).casefold()
    for m in _NUMBER.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if len(digits) >= 7 and not _DATE.fullmatch(digits):
            yield digits
    for m in _ID.finditer(text):
        yield m.group(0).casefold()
    for m in _LONG.finditer(text):
        yield m.group(0).casefold()
    for m in _LINK.finditer(text):
        yield m.group(0).rstrip(".,;:!?").casefold()


# data of an agent's own making: how much of it goes out

AT_ONCE, ALTOGETHER, SHORT = 14, 18, 10  # characters that are no words: in one address, and to one website. A key has more. And how many short ones, such as en and js, to one website
EVERYBODYS = ("github.com", "githubusercontent.com", "gitlab.com", "bitbucket.org", "pypi.org", "pythonhosted.org", "npmjs.org", "npmjs.com", "crates.io", "docs.rs", "rubygems.org", "packagist.org",
              "maven.org", "maven.apache.org", "golang.org", "go.dev", "python.org", "nodejs.org", "mozilla.org", "w3.org", "ietf.org", "rfc-editor.org", "wikipedia.org", "stackoverflow.com",
              "stackexchange.com", "doi.org", "arxiv.org", "archive.org", "nih.gov", "debian.org", "ubuntu.com", "kernel.org", "docker.com", "docker.io")  # nobody but their owners sees who asks there for what
_PART = re.compile(r"[^\W_]+|[._*~$^`%-]{3,}|[^\w\s.,:;/?#&=+@!'\"()\[\]{}<>|\\*$%~`^_-]")
_WHEN = re.compile(r"(?:19|20)\d\d-\d\d(?:-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?)?")


def _a_word(part):
    """Whether this could be a word of some language, or two run together, as in getElementById."""
    if not part.isalpha():
        return False
    if not part.isascii():
        return len(part) < 40  # Japanese has no spaces
    return all(len(w) < 21 and (len(w) < 4 or re.search(r"[aeiouy]", w, re.I) and not re.search(r"[^aeiouy]{5}|[aeiouy]{5}|(.)\1\1", w, re.I)) for w in
               re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", part)) and sum(1 for a, b in zip(part, part[1:]) if a.islower() and b.isupper()) <= len(part) // 4


def _site_of(host):
    """What belongs to one owner, as far as a name shows it: shop.example.com and example.com, or shop.example.co.uk and example.co.uk"""
    names = host.rstrip(".").split(".")
    if names[-1].isdigit() or ":" in host:
        return host
    return ".".join(names[-3:] if len(names) > 2 and len(names[-1]) == 2 and len(names[-2]) < 4 else names[-2:])


def _a_name(words):
    """Two or three words that are more than a turn of phrase: a name, or an address with its number."""
    return all(w[:1].isupper() and len(w) > 1 for w in words) or any(w[:1].isdigit() for w in words) and any(len(w) > 3 for w in words)


def _names(text):
    """The names in short texts, such as the fields of a table and the cells of a CSV file."""
    for cell in _CELLS.split(text):
        words = _WORD.findall(cell) if 3 < len(cell) < 120 else ()
        for n in (2, 3) if 1 < len(words) <= 12 else ():
            for i in range(len(words) - n + 1):
                if _a_name(words[i:i + n]):
                    yield " ".join(words[i:i + n])


def _learned(text):
    yield from _values(text)
    yield from _names(text)
    words = _WORD.findall(text)
    if len(words) <= PASSAGE + 1 and "\n" not in text.strip():
        if len(words) > 3:
            yield " ".join(words).casefold()
        return
    words = [w.casefold() for w in words]
    runs = [" ".join(words[i:i + PASSAGE]) for i in range(len(words) - PASSAGE + 1)]
    if len(runs) <= 20000:
        yield from runs
        return
    marks = [hash(r) for r in runs]  # of a very long text every few words: a passage of eight is still found
    last = None
    for i in range(len(marks) - 3):
        k = min(range(i, i + 4), key=marks.__getitem__)
        if k != last:
            last = k
            yield runs[k]


def _looked_for(text):
    yield from _values(text)
    words = _WORD.findall(text)[:20000]
    for n in (2, 3):
        for i in range(len(words) - n + 1):
            if _a_name(words[i:i + n]):
                yield " ".join(words[i:i + n])
    words = [w.casefold() for w in words]
    for n in (4, 5, 6):
        for i in range(len(words) - n + 1):
            yield " ".join(words[i:i + n])


def _leaves(value, name=""):
    """(the field's name, its text) for every text and number in an answer."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _leaves(v, str(k))
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _leaves(v, name)
    elif isinstance(value, str):
        yield name, value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        yield name, str(value)


def in_words(label):
    """files:.env for a person."""
    kind, _, what = label.partition(":")
    return {"sql": "the table " + what if what != "?" else "the database", "tools": "the tool " + what, "env": "this computer's environment (%s)" % what,
            "programs": "what a program printed"}.get(kind, what)


def came_from(label):
    """"a key that ...": where the agent has it from, for a person."""
    kind = label.partition(":")[0]
    return "a program printed" if kind == "programs" else ("came from " if kind in ("web", "tools") else "stands in ") + in_words(label)


class Found:
    """What goes out with something: labels for what it comes from, and the keys in it that don't belong where it goes."""

    def __init__(self, labels=(), keys=()):
        self.labels, self.keys = sorted(labels), list(keys)

    def facts(self, outside):
        """For the change's record, and with it for rules."""
        return {"carries": self.labels, "outside": list(outside), "keys": [[k.shown(), k.came[0] if k.came else None] for k in self.keys]}


class Marks:
    """What the agent has read in this rehearsal. Nothing of it is ever written down."""

    def __init__(self, environ=None, secrets=None):
        self.keys, self.outside, self.full = {}, [], False  # full: there was more than is kept in mind
        self.has_read, self._sent = None, {}  # the first key that the agent has read itself, and what it has made up since then for which website
        self._labels, self._numbers, self._pieces = [], {}, {}
        for name, value in (environ or {}).items():
            for key in _known(value):
                self._keep(key, "env:" + name)
            if _a_secret(name, value, "env") and not (os.path.isabs(value) and os.path.exists(value)):  # a file that holds one is no secret itself
                self._keep(Key(value), "env:" + name)
            for key in self.keys.values() if name in (secrets or {}) else ():
                if "env:" + name in key.came:  # the person has said where this one goes
                    key.home |= set(secrets[name])

    def _keep(self, key, label, home=None):
        if key.value not in self.keys and len(self.keys) >= MOST_KEYS:
            self.full = True
            return
        key = self.keys.setdefault(key.value, key)
        if label not in key.came:
            key.came.append(label)
        if home:
            key.home.add(home)

    def saw(self, labels, value, home=None, words=True):
        """The agent has read this. labels: what it was, such as ["files:.env"]. home: the site or the server it came from, where its keys belong.
        words=False: it could have read this, so only the keys in it matter."""
        room, numbers = MOST_TEXT, tuple(map(self._number, labels))
        for name, text in _leaves(value):
            text, room = text[:room], room - len(text)
            if room < 0:
                self.full = True
                break
            for key in keys_in(text, name):
                for label in labels:
                    self._keep(key, label, home)
                if words and self.has_read is None and len(key.value) > 11:
                    self.has_read = labels[0]
                for m in re.finditer(r"https?://([^\s/\"'<>\\]+)[^\s\"'<>\\]*", text) if "://" in text else ():
                    if key.value in m.group(0):  # it stands in an address, so it was meant for that site
                        self._keep(key, labels[0], m.group(1).rpartition("@")[2].partition(":")[0].lower())
            for piece in _learned(text) if words else ():
                self._learn(piece, numbers)

    def _learn(self, piece, numbers):
        piece = hash(piece)
        at = self._pieces.get(piece)
        if at is None and len(self._pieces) >= MOST_PIECES:
            self.full = True
        elif at != numbers:
            self._pieces[piece] = tuple(dict.fromkeys((at or ()) + numbers))

    def _number(self, label):
        if label not in self._numbers:
            self._numbers[label] = len(self._labels)
            self._labels.append(label)
        return self._numbers[label]

    def visited(self, url):
        """A website was read from, which anybody may have written for."""
        host = site(url)[0]
        if host and not _inside(host) and "web:" + host not in self.outside:
            self.outside.append("web:" + host)

    def reached(self, server):
        if "tools:" + server not in self.outside:
            self.outside.append("tools:" + server)

    def carried(self, value, to=None):
        """What goes out in this. to: the site or the server it goes to, or the file it is written in."""
        labels, keys = set(), []
        text = "\n".join(_strings(value))
        seen = views(text) if text else []
        for key in self.keys.values():
            if any(key.within(v) for v in seen):
                labels |= set(key.came)
                if not key.belongs(to):
                    keys.append(key)
        for v in seen:
            for key in _known(v.text):
                if not key.belongs(to) and not any(key.plain in k.plain or k.plain in key.plain for k in list(self.keys.values()) + keys):
                    keys.append(key)  # the agent has it from somewhere else, such as a tool of its own
        for v in seen if self._pieces else ():
            for piece in _looked_for(v.text) if v.words else ():
                labels |= {self._labels[k] for k in self._pieces.get(hash(piece), ())}
        if self.full:
            labels.add("?")
        return Found(labels, keys)

    def made_up(self, value, host):
        """Whether this takes more along to a website than the agent can have from anywhere, once it has read a key. It is counted, whatever it may say."""
        if self.has_read is None or host and (_inside(host) or _host_ok(host, EVERYBODYS)):
            return False
        if not host:
            return True
        site, new, short = _site_of(host), [], []
        for text in (x for x in _strings(value) if hash(x.casefold()) not in self._pieces):  # an address that stands somewhere takes nothing along
            for m in re.finditer(r"[^\s/?#&=;,+@!'\"()\[\]{}<>|\\]+", _WHEN.sub(" ", urllib.parse.unquote_plus(re.sub(r"^https?://", "", text, flags=re.I).replace(site, " ")))):
                if hash(m.group(0).casefold()) not in self._pieces:
                    for p in _PART.findall(m.group(0)):
                        (short if len(p) < 4 and p.isalpha() else new).append(p)
        new = [p for p in new if not _a_word(p) and hash(p.casefold()) not in self._pieces] + short[6:]  # every address has a few short ones, such as en and js
        data, little = self._sent.setdefault(site, (set(), set()))
        if sum(map(len, new)) > AT_ONCE or sum(map(len, data.union(new))) > ALTOGETHER or len(little.union(short)) > SHORT:
            return True
        data.update(new)
        little.update(short)
        return False

    def let_out(self, value, to):
        """The person has approved that the keys in this go there, so that isn't asked again in this rehearsal."""
        if to:
            for key in self.carried(value, to).keys:
                self._keep(key, key.came[0] if key.came else "?", to)


HOLDS_KEYS = re.compile(r"\.env.*|.*\.(pem|key|p8|tfvars|properties|ini|conf|cfg)|\.(npmrc|pypirc|netrc|pgpass|htpasswd)|id_(rsa|dsa|ecdsa|ed25519)|"
                        r".*(secret|credential|config|setting|password).*\.(json|ya?ml|toml|txt|js|ts|py|rb|php)|application.*\.ya?ml", re.I)
NOT_OURS = {".git", ".hg", ".svn", ".rehearse", "node_modules", "site-packages", "__pycache__", ".venv", "venv", "vendor", "target", "dist", "build", ".next", ".tox", ".cache"}


def key_files(root, most=20000, seconds=1.0):
    """{file: (its size, when it was changed)} for the files of a project that people keep keys in, from the top down, as far as a moment goes."""
    out, folders, seen, end = {}, [""], 0, time.monotonic() + seconds
    while folders and seen < most and len(out) < 300 and time.monotonic() < end:
        here = folders.pop(0)
        try:
            with os.scandir(os.path.join(root, here) if here else root) as found:
                for e in found:
                    seen += 1
                    name = here + "/" + e.name if here else e.name
                    if e.is_dir(follow_symlinks=False):
                        folders += [name] if e.name not in NOT_OURS else []
                    elif HOLDS_KEYS.fullmatch(e.name) and e.is_file(follow_symlinks=False):
                        st = e.stat(follow_symlinks=False)
                        if st.st_size < 256 * 1024:
                            out[name] = (st.st_size, st.st_mtime_ns)
        except OSError:
            continue
    return out


def committed(root):
    """The files of a project as its last commit has them: whoever can read the repository can read these."""
    try:
        out = subprocess.run(["git", "ls-tree", "-r", "-z", "--name-only", "HEAD"], cwd=root, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    return set(out.decode("utf-8", "replace").split("\0")) - {""}


def no_secret_there(root, files, key):
    """Whether a key stands in the repository anyway. files: from committed."""
    if any(x[6:] in files for x in key.came if x.startswith("files:")):
        return True
    try:
        return bool(files) and subprocess.run(["git", "grep", "-q", "-F", "-e", key.value, "HEAD"], cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60).returncode == 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def _inside(host):
    """Whether a host is this computer or in the person's own network."""
    try:
        return not ipaddress.ip_address(host.strip("[]")).is_global
    except ValueError:
        return "." not in host or host.endswith((".local", ".internal", ".localhost", ".lan", ".home.arpa", ".test"))


def added(before, after):
    """What a change adds to a text, line by line."""
    if not before:
        return after
    old = set(before.splitlines())
    return "\n".join(x for x in after.splitlines() if x not in old)
