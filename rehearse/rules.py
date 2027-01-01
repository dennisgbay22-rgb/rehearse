"""Rules that look at what a change would really do: its amounts, recipients, tables and rows.

    {"name": "Small refunds", "on": "web", "do": "allow", "most": "20/day", "total": {"args.amount": "50000/day"},
     "when": "host == 'api.stripe.com' and path == '/v1/refunds' and 0 < args.amount <= 5000"}
    {"name": "Large refunds", "on": "web", "do": "ask", "approvers": ["@acme/finance"],
     "when": "path == '/v1/refunds' and args.amount > 50000"}
    {"name": "Nothing is dropped", "on": "sql", "do": "block", "when": "contains(verbs, 'drop')"}

No AI is involved: the same change and the same rules always give the same answer. The strictest rule wins: block, then
ask, then allow, and what no rule mentions waits for a person, as ever. A grant is an allow rule that ends by itself.

What a rule can't tell counts against the change, never for it. There are two ways of not knowing. A value can be a
placeholder, whose real value comes when the change it stands for has happened: a rule that blocks is asked again then,
just before the change is sent. Or it isn't there, or can be read in two ways: that never gets better.
"""
from __future__ import annotations

import ast
import base64
import calendar
import email.utils
import hashlib
import json
import math
import os
import posixpath
import re
import time
import urllib.parse

from . import budgets, engines, hooks as checks, reading
from .conditions import ALLOWED, FUNCTIONS
from .core import TOKEN_RE, bad_address, refs_in, sql_parts

OF_UNIT = {"file": "files", "db": "sql", "web": "web", "email": "email", "tool": "tools"}
LONGEST_GRANT = 30 * 24 * 3600
FIELDS = {"name", "on", "when", "do", "approvals", "approvers", "escalate", "most", "total", "agent", "why"}
GRANT = {"name", "on", "when", "most", "total", "agent", "why", "from", "until", "by"}
READING_GRANT = {"name", "on", "read", "agent", "why", "from", "until", "by"}


class RuleError(ValueError):
    """A rule that can't be used. Nothing is let through on a guess about what was meant."""


class _Unsure:
    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return self.name


LATER = _Unsure("known later")   # a placeholder's real value
CANT = _Unsure("can't be told")  # missing, or it can be read in two ways


def _open(v):
    return isinstance(v, _Unsure)


# the language: that of conditions, over a change's own facts

NAMES = {"files": ("path", "deleted", "new"), "sql": ("verbs", "tables", "rows", "whole_table", "text"),
         "web": ("method", "url", "host", "path", "args", "fields", "headers"),
         "email": ("recipients", "domains", "subject", "body"), "tools": ("server", "tool", "args", "fields")}
EVERYWHERE = ("kind", "agent", "carries", "outside")
CONSTANTS = {"true": True, "false": False, "null": None, "True": True, "False": False, "None": None}
CALLS = dict({k: v[0] for k, v in FUNCTIONS.items()}, within=2)
NUMBER = re.compile(r"-?[0-9]{1,30}(\.[0-9]{1,30})?\Z")


def parse(text, kinds):
    """A rule's `when`, checked. kinds: the kinds of change it is for."""
    if not isinstance(text, str) or not text.strip() or len(text) > 2000:
        raise RuleError("`when` is a condition of at most 2,000 characters, such as: args.amount > 500")
    try:
        tree = ast.parse(text.strip(), mode="eval")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        raise RuleError("this condition can't be read: %s" % text)
    called = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = node.func.id if isinstance(node.func, ast.Name) else None
            if name not in CALLS or node.keywords or len(node.args) != CALLS[name]:
                raise RuleError("the functions are %s; within(list, [...])" % "; ".join(
                    f[2] for f in FUNCTIONS.values()).replace("rh-x.", "args."))
            called.add(id(node.func))
    known = {n for k in kinds for n in NAMES[k]} | set(EVERYWHERE)
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript):
            if not (isinstance(node.slice, ast.Constant) and type(node.slice.value) in (str, int)):
                raise RuleError("in brackets goes a field's name in quotes, or a number")
        elif not isinstance(node, ALLOWED + (ast.Attribute,)):
            raise RuleError("%s can't be used in a condition" % type(node).__name__)
        if isinstance(node, ast.Name) and id(node) not in called and node.id not in CONSTANTS and node.id not in known:
            raise RuleError("there is no %s here. For %s there are: %s. Text goes in quotes" % (
                node.id, ", ".join(sorted(kinds)), ", ".join(sorted(known))))
        if isinstance(node, (ast.Attribute, ast.Subscript)):
            at = node
            while isinstance(at, (ast.Attribute, ast.Subscript)):
                at = at.value
            if not isinstance(at, ast.Name) or at.id != "args":
                raise RuleError("only args has fields of its own, such as args.amount")
        if isinstance(node, ast.Constant) and not isinstance(node.value, (str, int, float, bool, type(None))):
            raise RuleError("a condition holds text, numbers, true, false and null")
    return tree.body


class Fixed(str):
    """Text that holds no placeholder, whatever it looks like: a file's path, such as docs/rh-python36.md, and what a rule itself says."""


def _known(v):
    """The value, or LATER where a placeholder is somewhere in it."""
    return v if _open(v) or isinstance(v, Fixed) else LATER if refs_in(v) else v


def _number(v):
    if _open(v):
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v if math.isfinite(v) else CANT
    if isinstance(v, str) and NUMBER.match(v):
        return float(v) if "." in v else int(v)
    return CANT  # "$900", "9e2", "1_000", full-width digits: a service may well read a number in it


def _unsure(*values):
    """LATER or CANT if one of these is, else None."""
    return LATER if any(v is LATER for v in values) else CANT if any(v is CANT for v in values) else None


def _settle(answers, otherwise):
    return _unsure(*answers) or otherwise


def _plain(k):
    return re.sub(r"[\s_\-\[\]]", "", str(k)).lower()


def _field(value, part):
    """One step into args. Names that differ only in how they're written could be the same one to the service."""
    if _open(value):
        return value
    if isinstance(value, dict):
        if any(refs_in(str(k)) for k in value):
            return LATER
        return value[part] if part in value and sum(_plain(k) == _plain(part) for k in value) == 1 else CANT
    if isinstance(value, list) and type(part) is int and 0 <= part < len(value):
        return value[part]
    return LATER if isinstance(value, str) and refs_in(value) else CANT


def _compare(op, a, b):
    if isinstance(op, (ast.In, ast.NotIn)):
        found = _has(b, a)
        return found if _open(found) else found == isinstance(op, ast.In)
    a, b = _known(a), _known(b)
    if _unsure(a, b):
        return _unsure(a, b)
    if isinstance(op, (ast.Eq, ast.NotEq)):
        if a is not None and b is not None:
            if any(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (a, b)):
                a, b = _number(a), _number(b)
                if _unsure(a, b):
                    return CANT
            elif isinstance(a, str) is not isinstance(b, str) or not isinstance(a, str) and type(a) is not type(b):
                return CANT  # "true" and true
        return (a == b) == isinstance(op, ast.Eq)
    a, b = _number(a), _number(b)
    if _unsure(a, b):
        return CANT
    return {ast.Lt: a < b, ast.LtE: a <= b, ast.Gt: a > b, ast.GtE: a >= b}[type(op)]


def _has(whole, part):
    part = _known(part)
    if _unsure(whole, part):
        return _unsure(whole, part)
    if isinstance(whole, (list, tuple)):
        answers = [_compare(ast.Eq(), x, part) for x in whole]
        return True if any(x is True for x in answers) else _settle(answers, False)
    if isinstance(whole, dict):
        return part in whole
    if isinstance(whole, str) and isinstance(part, str):
        return True if part in whole else LATER if _known(whole) is LATER else False
    return CANT


def _call(name, args):
    if name == "contains":
        return _has(*args)
    if name == "within":  # every one of them is in the list, and there is at least one
        whole, allowed = args
        if _unsure(whole, allowed):
            return _unsure(whole, allowed)
        items = whole if isinstance(whole, list) else [whole]
        answers = [_has(allowed, x) for x in items]
        return False if not items or any(x is False for x in answers) else _settle(answers, True)
    if name == "exists":
        return False if args[0] is CANT else True if args[0] is LATER else args[0] is not None
    args = [_known(a) for a in args]
    if _unsure(*args):
        return _unsure(*args)
    if name in ("starts", "ends", "matches", "lower") and not isinstance(args[0], str):
        return CANT
    try:
        out = FUNCTIONS[name][1](*args)
        return Fixed(out) if name == "lower" and isinstance(args[0], Fixed) else out
    except (TypeError, ValueError, OverflowError):
        return CANT


def _truth(v):
    v = _known(v)
    return v if _open(v) else bool(v)


def evaluate(node, facts):
    """True, False, LATER or CANT."""
    return _truth(_value(node, facts))


def _value(node, facts):
    if isinstance(node, ast.Constant):
        return Fixed(node.value) if isinstance(node.value, str) else node.value
    if isinstance(node, ast.Name):
        return CONSTANTS[node.id] if node.id in CONSTANTS else facts.get(node.id, CANT)
    if isinstance(node, ast.Attribute):
        return _field(_value(node.value, facts), node.attr)
    if isinstance(node, ast.Subscript):
        return _field(_value(node.value, facts), node.slice.value)
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_value(e, facts) for e in node.elts]
    if isinstance(node, ast.Call):
        return _call(node.func.id, [_value(a, facts) for a in node.args])
    if isinstance(node, ast.BoolOp):
        settled = isinstance(node.op, ast.Or)  # one yes settles an "or", and one no an "and", whatever isn't known
        answers = [_truth(_value(v, facts)) for v in node.values]
        return settled if any(a is settled for a in answers) else _settle(answers, not settled)
    if isinstance(node, ast.UnaryOp):
        v = _value(node.operand, facts)
        if isinstance(node.op, ast.Not):
            v = _truth(v)
            return v if _open(v) else not v
        v = _number(_known(v))
        return v if _open(v) else -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.BinOp):
        a, b = (_number(_known(_value(x, facts))) for x in (node.left, node.right))
        if _unsure(a, b):
            return _unsure(a, b)
        try:
            return {ast.Add: lambda: a + b, ast.Sub: lambda: a - b, ast.Mult: lambda: a * b, ast.Div: lambda: a / b,
                    ast.Mod: lambda: a % b}[type(node.op)]()
        except (ZeroDivisionError, OverflowError):
            return CANT
    if isinstance(node, ast.Compare):
        left, answers = _value(node.left, facts), []
        for op, right in zip(node.ops, node.comparators):
            right = _value(right, facts)
            answers.append(_compare(op, left, right))
            left = right
        return False if any(a is False for a in answers) else _settle(answers, True)
    return CANT


# what a change would really do

def _labels(marks, name):
    """What a change carries, or what was read from outside, as Rehearse noted it (reading.py): "sql:customers", and "sql" for anything
    from the database."""
    if not isinstance(marks, dict) or not isinstance(marks.get(name), list):
        return CANT
    out = []
    for x in marks[name]:
        out += [Fixed(x.partition(":")[0]), CANT if x in ("?", "sql:?") else Fixed(x)]
    return list(dict.fromkeys(out)) + ([Fixed("keys")] if name == "carries" and marks.get("keys") else [])


def facts_of(kind, payload, agent=None, marks=None):
    """The facts a rule can ask about: one set for each part of a change. A database change has a part for each statement
    that writes. The secrets in it are still ${secret:NAME}. marks: what it carries of what the agent has read."""
    base = {"kind": OF_UNIT[kind], "agent": agent or CANT, "carries": _labels(marks, "carries"), "outside": _labels(marks, "outside")}
    if kind == "file":
        moved = [payload[k] for k in ("from", "to") if isinstance(payload.get(k), str)]
        return [dict(base, path=Fixed(p), deleted=payload.get("final_blob") is None, new=payload.get("base") is None)
                for p in dict.fromkeys([payload["path"]] + moved)]
    if kind == "db":
        return [dict(base, **_sql(s, payload)) for s in payload["statements"] if s["kind"] == "write"]
    if kind == "email":
        given = [payload.get(k) or [] for k in ("to", "cc", "bcc")]
        people = [a for _, a in email.utils.getaddresses([str(x) for xs in given for x in xs])]
        unknown = LATER if refs_in(given) else None if people and all(a.count("@") == 1 for a in people) else CANT
        return [dict(base, subject=payload["subject"], body=payload["body"],
                     recipients=unknown or [a.lower() for a in people],
                     domains=unknown or [a.rpartition("@")[2].lower().rstrip(".") for a in people])]
    if kind == "tool":
        args = payload["args"] if isinstance(payload.get("args"), dict) else CANT
        return [dict(base, server=payload["server"], tool=payload["tool"], args=args, fields=_names(args))]
    return [dict(base, **_web(payload))]


def _names(args):
    return args if _open(args) else [str(k) for k in args]


def _once(pairs):
    out = {}
    for k, v in pairs:
        out[k] = CANT if k in out else v  # sent twice: services differ in which one they take
    return out


def _pairs(text):
    return _once(urllib.parse.parse_qsl(text, keep_blank_values=True, max_num_fields=1000))


def _body(body, ctype):
    if body is None or body == "":
        return {}
    if isinstance(body, dict):
        return body if "json" in ctype or not ctype else CANT
    if not isinstance(body, str):
        return CANT
    try:
        if "json" in ctype:
            found = json.loads(body, object_pairs_hook=_once)
            return found if isinstance(found, dict) else CANT
        if (not ctype or "x-www-form-urlencoded" in ctype) and body.lstrip()[:1] not in ("{", "[", '"'):
            return _pairs(body)
    except (ValueError, RecursionError):
        pass
    return CANT


def _web(p):
    try:
        if bad_address(p["url"]):
            raise ValueError("it can't be told where this goes")
        url = urllib.parse.urlsplit(p["url"])
        host = (url.hostname or "").rstrip(".")
        host = LATER if refs_in(url.netloc) else host if host.isascii() else host.encode("idna").decode("ascii")
        query = _pairs(url.query)
    except ValueError:  # also what can't be a host name
        return {"method": p["method"], "url": CANT, "host": CANT, "path": CANT, "args": CANT, "fields": CANT, "headers": CANT}
    path = urllib.parse.unquote(url.path) or "/"
    if re.search(r"[%\\;\x00-\x20]|//", path) or posixpath.normpath(path) != (path.rstrip("/") or "/"):
        path = CANT  # /v1/x/../refunds, //v1/refunds, /v1/%2572efunds: a service may read it as another place
    else:
        path = path.rstrip("/") or "/"
    headers = {str(k).lower(): str(v) for k, v in (p.get("headers") or {}).items()}
    args = _body(p.get("body"), headers.get("content-type", "").lower())
    if not _open(args):
        args = dict(query, **{k: CANT if k in query and query[k] != v else v for k, v in args.items()})
    method = p["method"]
    if any("method" in k and "override" in k for k in headers) or not _open(args) and any(str(k).lower() == "_method" for k in args):
        method = CANT
    if "host" in headers or "x-forwarded-host" in headers:
        host = CANT
    return {"method": method, "url": p["url"], "host": host, "path": path, "args": args, "fields": _names(args),
            "headers": sorted(set(headers) - USUAL)}


USUAL = {"accept", "accept-language", "authorization", "content-type", "content-length", "idempotency-key", "user-agent", "x-api-key"}
VERBS = re.compile(r"\b(insert|update|delete|replace|merge|drop|alter|create|truncate|grant|revoke|call|do|execute|copy|reindex|"
                   r"analyze|pragma|refresh|comment|import|lock|set|reset|cluster|security|reassign)\b(?!\s*\()", re.I)
OPAQUE = {"call", "do", "execute", "copy", "import"}  # what these touch can't be seen in the statement
WORD = re.compile(r"\x01\d+\x01|[^\W\d][\w$]*|\S")
STOPS = {"where", "group", "order", "having", "limit", "set", "union", "except", "intersect", "returning", "values", "select",
         "window", "offset", "fetch", "for", "when", "default"}  # not ON: in "a JOIN b ON x, c" there is one more after it
TABLE_AFTER = {"from", "join", "into", "update", "table", "truncate", "view", "index", "trigger", "merge", "references", "using"}
BEFORE_NAME = {"only", "if", "not", "exists", "lateral", "or", "table", "into", "replace", "rollback", "abort", "fail", "ignore",
               "concurrently", "("}


def _sql(s, payload):
    words, names, verbs = _statement(s["sql"], "://" in str(payload.get("database") or ""))
    tables = _tables(words, names)
    if OPAQUE & set(verbs) or not verbs or not tables:
        tables = CANT
    rows = s.get("rowcount")
    return {"verbs": verbs or CANT, "tables": tables, "rows": rows if type(rows) is int and rows >= 0 else LATER if rows is None else CANT,
            "whole_table": bool({"update", "delete", "truncate"} & set(verbs)) and "where" not in [w.lower() for w in words],
            "text": s["sql"]}


def tables_in(sql, postgres=False):
    """Every table that a statement names."""
    words, names, _ = _statement(sql, postgres)
    return _tables(words, names)


def named_with(sql, postgres=False):
    """The names that a statement gives to parts of itself: WITH name AS (...)."""
    words, names, _ = _statement(sql, postgres)
    out, depth, opened = set(), 0, {}
    for k, w in enumerate(words):
        if w == "(":
            opened[depth], depth = k, depth + 1
        elif w == ")":
            depth -= 1
        elif w.lower() == "as" and k:
            after = [x.lower() for x in words[k + 1:k + 4]]
            if "(" in after and set(after[:after.index("(")]) <= {"not", "materialized"}:
                at = k - 1 if words[k - 1] != ")" else opened.get(depth, 0) - 1
                if at >= 0:
                    out.add(names[int(words[at][1:-1])] if words[at][0] == "\x01" else words[at].lower())
    return out


def _statement(sql, postgres):
    """(its words, the names in quotes that stand between them as numbers, its verbs)"""
    names, text = [], ""
    for what, part in sql_parts(sql, postgres):
        if what == "code":
            text += TOKEN_RE.sub("0", part)  # a placeholder stands for one value there, and never for a table
        elif what == "name" or what == "closed" and not postgres:
            names.append(part[1:-1].replace('""', '"').replace("``", "`").lower())
            text += " \x01%d\x01 " % (len(names) - 1)
        else:
            text += " " if what == "comment" else " '' "
    words = WORD.findall(text)
    verbs = list(dict.fromkeys(v.lower() for v in VERBS.findall(text)))
    if {"update", "alter"} & set(verbs):  # UPDATE ... SET isn't a SET of its own
        verbs = [v for v in verbs if v != "set"]
    return words, names, verbs


def _tables(words, names):
    """Every table a statement names, as "orders" and, where it's written so, "shop.orders" too. A name that WITH gives
    counts as well: the list can be longer than the truth, which only makes a rule stricter."""
    out, at, lists, depth = [], 0, set(), 0
    while at < len(words):
        w = words[at].lower()
        if w == "(":
            depth += 1
        elif w == ")":
            lists.discard(depth)
            depth -= 1
        elif w in STOPS:
            lists.discard(depth)
        on = w == "on" and any(x.lower() in ("index", "trigger", "grant", "revoke", "policy", "rule") for x in words[:at])
        if not (w in TABLE_AFTER or on or w == "," and depth in lists):
            at += 1
            continue
        if w != ",":
            lists.add(depth)
        at += 1
        while at < len(words) and words[at].lower() in BEFORE_NAME:
            if words[at] == "(":
                depth += 1
                lists.add(depth)
            at += 1
        parts = []
        while at < len(words) and (words[at][0] == "\x01" or re.match(r"[^\W\d]", words[at]) and (parts or words[at].lower() not in STOPS | {"on"})):
            parts.append(names[int(words[at][1:-1])] if words[at][0] == "\x01" else words[at].lower())
            at += 1
            if at + 1 < len(words) and words[at] == ".":
                at += 1
            else:
                break
        out += [".".join(parts), parts[-1]] if len(parts) > 1 else parts
    return list(dict.fromkeys(out))


# the rules themselves

def duration(text):
    m = re.fullmatch(r"\s*(\d{1,4})\s*(m|min|minutes?|h|hours?|d|days?)\s*", str(text), re.I)
    seconds = int(m.group(1)) * {"m": 60, "h": 3600, "d": 86400}[m.group(2)[0].lower()] if m else 0
    if not seconds:
        raise RuleError("%s isn't a time such as 30m, 4h or 2d" % text)
    return seconds


def waiting(text, where):
    """Time to change one's mind (grace.py): 30s, 10m or 1h, at most a day."""
    m = re.fullmatch(r"\s*(\d{1,5})\s*(s|sec|seconds?)\s*", str(text), re.I)
    try:
        seconds = int(m.group(1)) if m else duration(text)
    except RuleError:
        seconds = 0
    if not 0 < seconds <= 86400:
        raise RuleError("%s is a time such as 30s, 10m or 1h, and at most a day" % where)
    return seconds


def moment(text):
    """Seconds since 1970 from 2026-12-24T15:00Z. It says which time zone it means, or it isn't taken."""
    m = re.fullmatch(r"(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d)(?::\d\d)?(Z|[+-]\d\d:?\d\d)", str(text).strip())
    try:
        at = calendar.timegm(time.strptime("%s %s" % (m.group(1), m.group(2)), "%Y-%m-%d %H:%M"))
    except (AttributeError, ValueError):
        raise RuleError("%s isn't a moment such as 2026-12-24T15:00Z or 2026-12-24T17:00+02:00" % text)
    if m.group(3) != "Z":
        zone = m.group(3).replace(":", "")
        at -= (1 if zone[0] == "+" else -1) * (int(zone[1:3]) * 3600 + int(zone[3:5]) * 60)
    return at


def _people(value, what):
    if not isinstance(value, list) or not value or not all(isinstance(a, str) and a.strip("@ ") for a in value):
        raise RuleError("%s is a list of names, such as [\"alice\", \"@acme/finance\"]" % what)
    return [a.strip() if "/" in a else a.strip("@ ").lower() for a in value]


def steps(value):
    """[(seconds, [people])], in order, from [{"after": "4h", "to": ["bob"]}]."""
    if not isinstance(value, list) or not all(isinstance(x, dict) and set(x) == {"after", "to"} for x in value):
        raise RuleError('`escalate` is a list such as [{"after": "4h", "to": ["bob"]}]')
    return sorted((duration(x["after"]), _people(x["to"], "`to`")) for x in value)


class Rule:
    engine = False  # whether this is what OPA or Cedar has said

    def __init__(self, found, grant=False):
        if not isinstance(found, dict):
            raise RuleError("it isn't an object")
        found = {k: v for k, v in found.items() if k[:1] not in ("$", "_", "/")}
        self.grant, self.source = grant, found
        self.name = " ".join(str(found.get("name") or "").split())
        if not self.name or len(self.name) > 80:
            raise RuleError("it needs a `name` of at most 80 characters")
        wrong = sorted(set(found) - (GRANT if grant else FIELDS))
        if wrong:
            raise RuleError("`%s` isn't a setting here" % wrong[0][:40])
        self.do = "allow" if grant else found.get("do")
        if self.do not in ("allow", "ask", "block"):
            raise RuleError("`do` is allow, ask or block")
        on = found.get("on")
        try:
            self.on = set(NAMES) if on == "everything" else {budgets.kind_of(k) for k in (on if isinstance(on, list) and on else [on])}
        except ValueError:
            raise RuleError("`on` is files, sql, web, email or tools, a list of those, or everything")
        self.when = parse(found["when"], self.on) if "when" in found else None
        agents = found.get("agent")
        self.agents = _people(agents if isinstance(agents, list) else [agents], "`agent`") if "agent" in found else None
        self.why, self.by = " ".join(str(found.get("why") or "").split()), str(found.get("by") or "")
        self.approvals = found.get("approvals", 1)
        if type(self.approvals) is not int or not 1 <= self.approvals <= 20:
            raise RuleError("`approvals` is a whole number from 1 to 20")
        self.approvers = _people(found["approvers"], "`approvers`") if "approvers" in found else []
        self.escalate = steps(found["escalate"]) if "escalate" in found else None
        if self.do != "ask" and {"approvals", "approvers", "escalate"} & set(found):
            raise RuleError("`approvals`, `approvers` and `escalate` belong to a rule that asks")
        self.most, self.total, self.start, self.until = None, {}, 0, None
        if self.do == "allow":
            self._limits(found)
        elif {"most", "total"} & set(found):
            raise RuleError("`most` and `total` belong to a rule that allows")
        if grant:
            self.start, self.until = span(found)

    def _limits(self, found):
        if "most" not in found:
            raise RuleError("a rule that allows says how often, with `most`, such as \"20/day\". After that, people are asked again")
        total = found.get("total", {})
        try:
            self.most = budgets.limit("most", found["most"])
            for what, value in total.items():
                self.total[what] = (parse(what, self.on),) + budgets.limit(what, value)
        except RuleError:
            raise
        except (ValueError, AttributeError):
            raise RuleError("`most` is such as \"20/day\", and `total` such as {\"args.amount\": \"50000/day\"}")

    def live(self, now):
        """A grant counts in its own time, and never for more than 30 days from now, whatever it says."""
        return self.until is None or self.start <= now < self.until <= now + LONGEST_GRANT

    def fits(self, facts):
        """Whether this rule is about this part of a change."""
        if facts["kind"] not in self.on:
            return False
        if self.do == "allow" and facts.get("headers") and "headers" not in str(self.source.get("when")):
            return False  # such as Stripe-Account, which moves the same refund to somebody else's account
        if self.agents is not None:
            if facts["agent"] is CANT:
                return CANT
            if facts["agent"].lower() not in self.agents:
                return False
        return True if self.when is None else evaluate(self.when, facts)

    def uses(self, parts):
        """What a change takes of this rule's limits: {"most": 1, "args.amount": 4000}, or None where that can't be told."""
        out = {"most": len(parts)}
        for what, (tree, _, _) in self.total.items():
            values = [_number(_known(_value(tree, f))) for f in parts]
            if any(_open(v) or v < 0 for v in values):
                return None
            out[what] = sum(values)
        return out

    def key(self, what):
        return "%s\n%s" % (self.name, what)

    def limits(self):
        return [(self.key("most"),) + self.most] + [(self.key(k), top, period) for k, (_, top, period) in self.total.items()]

    def advice(self):
        """What the person who wrote this rule may not have meant."""
        if self.do != "allow":
            return []
        if self.when is None:
            return ["it allows every change of its kind"]
        out, text = [], self.source["when"]
        if re.search(r"args[.\[][^<>=]*[<>]|[<>]=?\s*args[.\[]", text) and not self.total:
            out.append("a large amount can be split into small ones, so limit the sum too, with `total`")
        for m in re.finditer(r"(args(?:\.\w+)+)\s*<=?\s*[\d.]+", text):
            what = re.escape(m.group(1))
            if not re.search(r"\d\s*<=?\s*%s|%s\s*>" % (what, what), text):
                out.append("%s can be negative as well: write 0 < %s" % (m.group(1), m.group(0)))
        if "args" in text and "fields" not in text:
            out.append("it doesn't look at other fields that may be sent along: name all that it may have, with within(fields, ['amount', ...])")
        if "web" in self.on and "host" not in text:
            out.append("it doesn't say which `host`, so it allows this to any site")
        return out


def span(found):
    """(when a grant starts, when it ends)"""
    until, start = moment(found.get("until")), moment(found["from"]) if "from" in found else 0
    if start and not 0 < until - start <= LONGEST_GRANT:
        raise RuleError("a grant ends after it starts, and lasts 30 days at most")
    return start, until


def _grant(found):
    """A grant: a rule that allows, or, with `read`, something that may be read for a while."""
    if not isinstance(found, dict) or "read" not in found:
        return Rule(found, True)
    found = {k: v for k, v in found.items() if k[:1] not in ("$", "_", "/")}
    wrong = sorted(set(found) - READING_GRANT)
    if wrong:
        raise RuleError("`%s` isn't a setting for a grant to read" % wrong[0][:40])
    found["name"] = " ".join(str(found.get("name") or "").split())
    if not found["name"] or len(found["name"]) > 80 or not found.get("on"):
        raise RuleError("it needs a `name` of at most 80 characters, and `on`")
    return reading.Grant(found, *span(found))


def read(found, grants=False):
    """[Rule], or RuleError naming the one that can't be used."""
    what = "grant" if grants else "rule"
    if not isinstance(found, list):
        raise RuleError("`%ss` is a list" % what)
    out = []
    for k, one in enumerate(found, 1):
        try:
            rule = _grant(one) if grants else Rule(one)
            if any(r.name == rule.name for r in out):
                raise RuleError("another has the same name, and limits are counted by name")
            out.append(rule)
        except ValueError as e:
            name = one.get("name") if isinstance(one, dict) else None
            raise RuleError("%s %s: %s" % (what, '"%s"' % name if name else k, e))
    return out


# what decides over the agent is never changed without a person, whatever a rule says
OWN = re.compile(r"(^|/)\.(git|github|claude|cursor|vscode|rehearse|husky)[^/]*(/|$)|(^|/)(\.?mcp\.json|claude(\.local)?\.md|agents\.md|codeowners)$", re.I)


class Verdict:
    """What the rules say about one change."""

    def __init__(self):
        self.blocked, self.sure = None, True  # the rule that forbids it, and whether that is certain
        self.later = []    # rules that may still forbid it, once its real values are known
        self.asks = []     # rules that ask for someone
        self.allowed = []  # rules and grants that let it happen without a person, within their limits
        self.problem = None  # why a policy (engines.py) can't be asked: then nothing happens
        self.notes = []    # what one would have said that is only tried out

    def why(self):
        r = self.blocked
        return r and "The rule \"%s\" doesn't allow this%s%s" % (r.name, ": " + r.why.rstrip(".") if r.why else "", "" if self.sure else
                                                               ". It can't tell whether this is what it is about, so it counts as if it is")


def _hear(out, policy, answers):
    """Take in what OPA or Cedar says about a change, as if a rule of that name had said it. Returns whether it would let all of it happen."""
    if isinstance(answers, engines.PolicyError):
        out.problem = "%s can't be asked, so nothing can happen until it answers: %s" % (policy.name, str(answers).rstrip("."))
        return False
    for do, why, approvers, approvals in dict.fromkeys((a.do, a.why, tuple(a.approvers), a.approvals) for a in answers):
        if do == "block" and not (out.blocked and out.sure):
            out.blocked, out.sure = Rule({"name": policy.name, "on": "everything", "do": "block", "why": why}), True
        elif do == "ask" and (why or approvers or approvals > 1):
            out.asks.append(Rule(dict({"name": policy.name, "on": "everything", "do": "ask", "why": why, "approvals": approvals}, **({"approvers": list(approvers)} if approvers else {}))))
    return all(a.do == "allow" for a in answers)


def _would(policy, answers, known):
    """What a policy would have said that is only tried out."""
    trial = Verdict()
    agreed = _hear(trial, policy, answers)
    if trial.problem:
        return "can't be asked: %s" % str(answers).rstrip(".")
    if trial.blocked:
        return "would forbid this" + (": " + trial.blocked.why.rstrip(".") if trial.blocked.why else "")
    return "would allow this" if agreed and known else "would leave this to a person"


def judge(rules, parts, now=None, heard=()):
    """heard: [(a policy, its answers about these parts or why it gave none, whether everything was known that it asks for)]"""
    now, out, allows = now or time.time(), Verdict(), []
    for rule in rules:
        if not rule.live(now):
            continue
        answers = [rule.fits(f) for f in parts]
        sure = any(a is True for a in answers)
        if rule.do == "allow":
            if answers and all(a is True for a in answers):
                allows.append(rule)
        elif rule.do == "ask":
            if any(a is not False for a in answers):
                out.asks.append(rule)
        elif sure or any(a is CANT for a in answers):
            if not out.blocked or sure and not out.sure:
                out.blocked, out.sure = rule, sure
        elif any(a is LATER for a in answers):
            out.later.append(rule)
    for policy, answers, known in heard:
        if not policy.enforce:
            out.notes.append("%s is only being tried out. It %s" % (policy.name, _would(policy, answers, known)))
        elif not _hear(out, policy, answers) or not known:
            allows = []
        elif policy.limits:
            allows.append(Rule(dict({"name": policy.name, "on": "everything", "do": "allow"}, **policy.limits)))
            allows[-1].engine = True
    own = any(f["kind"] == "files" and OWN.search(f["path"]) for f in parts)
    if not (out.blocked or out.later or out.asks or out.problem or own):
        out.allowed = allows
    return out


def take(ledger, allows, parts, who, now=None):
    """Count a change against the first rule that still has room for it: (the rule, how to give it back), or None."""
    for rule in allows:
        uses = rule.uses(parts)
        if uses is None:
            continue
        shared = budgets.Shared(rule.limits(), ledger)
        try:
            booking = shared.book({rule.key(k): n for k, n in uses.items()}, who, now)
        except budgets.OverBudget:
            continue
        return rule, lambda: shared.settle(booking, {})
    return None


def reached(escalate, since, now=None):
    """The people whose approval counts as well by now, because it has waited too long."""
    waited = (now or time.time()) - since
    return [p for after, people in escalate or () if waited >= after for p in people]


# where they are kept

RULES, GRANTS = "rules.json", "grants.json"
SETTINGS = ("rules", "escalate", "hooks", "judge", "calls", "tests", "wait", "reading", "policy")


class Governance:
    """Everything that decides here: this computer's rules, or a pull request's policy."""

    def __init__(self, rules=(), grants=(), escalate=(), hooks=None, judge=None, calls=None, tests=(), wait=0, reading=(), policies=(), version=None):
        self.rules, self.grants, self.escalate = list(rules), [g for g in grants if isinstance(g, Rule)], list(escalate)
        self.hooks, self.judge, self.calls, self.tests, self.wait = hooks or {}, judge, calls, list(tests), wait
        self.reading, self.to_read = list(reading), [g for g in grants if not isinstance(g, Rule)]  # limits on reading, and what may be read for a while
        self.policies = list(policies)  # what OPA and Cedar are asked (engines.py)
        self.version = version  # which settings these are: it is on the receipt of everything that was approved under them

    def all(self):
        return self.rules + self.grants

    def decides(self):
        """Whether anything here has a say in single changes."""
        return bool(self.rules or self.grants or self.policies)

    def __bool__(self):
        return bool(self.rules or self.grants or self.escalate or self.hooks or self.judge or self.calls or self.tests or self.wait or self.reading or self.to_read or self.policies)


def _bare(found):
    if isinstance(found, dict):
        return {k: _bare(v) for k, v in found.items() if str(k)[:1] not in ("$", "_", "/")}
    return [_bare(v) for v in found] if isinstance(found, list) else found


def version_of(*found):
    """A short name for these settings, such as k3j9-xq2a-7mnp. The same settings always have the same one, whatever the order they are
    written in, and other settings have another: so a receipt leads to the file, in Git for example, that was in force. It doesn't look
    like the number of a commit, which GitHub would make a link of."""
    found = [_bare(x) for x in found if x]
    if not found:
        return None
    text = json.dumps(found, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    name = base64.b32encode(hashlib.sha256(text).digest()).decode("ascii").lower()
    return "-".join(name[i:i + 4] for i in (0, 4, 8))


def _load(path):
    try:
        with open(path, "rb") as f:
            return json.loads(f.read().decode("utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise RuleError("%s can't be read (%s)" % (path, e))


def settings(found, where, base=None):
    """What such a file says, checked: a setting that is misspelt must never pass for none. base: the folder that files in it are named from."""
    if not isinstance(found, dict):
        raise RuleError("%s must hold an object with `rules`" % where)
    found = {k: v for k, v in found.items() if k[:1] not in ("$", "_", "/")}
    wrong = sorted(set(found) - set(SETTINGS))
    try:
        if wrong:
            raise RuleError("`%s` isn't a setting. The settings are %s" % (wrong[0][:40], ", ".join(SETTINGS)))
        try:
            calls = budgets.limit("calls", found["calls"]) if "calls" in found else None
        except ValueError:
            raise RuleError("`calls` is such as \"60/minute\"")
        try:
            hooks, judge_ = checks.checked(found.get("hooks", {})), checks.one(found["judge"], "judge") if "judge" in found else None
            limits = [reading.read(found["reading"])] if "reading" in found else []
            policies = [engines.policy(found["policy"], base)] if "policy" in found else []
            for p in policies:
                if p.limits:
                    Rule(dict({"name": p.name, "on": "everything", "do": "allow"}, **p.limits))
        except ValueError as e:
            raise RuleError(str(e))
        tests = found.get("tests", [])
        if not isinstance(tests, list) or not all(isinstance(t, str) and t.strip() for t in tests):
            raise RuleError("`tests` is a list of commands, such as [\"npm test\"]")
        return {"rules": read(found.get("rules", [])), "escalate": steps(found.get("escalate", [])), "hooks": hooks,
                "judge": judge_, "calls": calls, "tests": tests, "wait": waiting(found["wait"], "`wait`") if "wait" in found else 0, "reading": limits,
                "policies": policies}
    except RuleError as e:
        raise RuleError("%s: %s" % (where, e))


def for_computer(home, environ=None):
    """This computer's rules. An organization can put a file on every computer and name it in REHEARSE_RULES. Then only that file
    may allow anything, and the computer's own rules can only be stricter."""
    whole = ((os.environ if environ is None else environ).get("REHEARSE_RULES") or "").strip()
    path = os.path.join(home, RULES)
    written = _load(path)
    own = settings(written, path, os.path.abspath(home)) if written is not None else {}
    if not whole:
        return Governance(grants=read(_load(os.path.join(home, GRANTS)) or [], True), version=version_of(written), **own)
    given = _load(whole)
    if not isinstance(given, dict):
        raise RuleError("REHEARSE_RULES names %s, which isn't there, or holds no object" % whole)
    version = version_of(given, written)
    try:
        grants = read(given.pop("grants", []), True)
    except RuleError as e:
        raise RuleError("%s: %s" % (whole, e))
    theirs = settings(given, whole, os.path.dirname(os.path.abspath(whole)))
    theirs["rules"] += [r for r in own.get("rules", []) if r.do != "allow"]
    theirs["tests"] += [t for t in own.get("tests", []) if t not in theirs["tests"]]
    theirs["wait"] = max(theirs["wait"], own.get("wait", 0))
    theirs["reading"] += own.get("reading", [])
    theirs["policies"] += [p.only_stricter() for p in own.get("policies", [])]
    return Governance(grants=grants, version=version, **theirs)
