"""Applying a rehearsal to the real world, after the person has reviewed it.

Approval never trusts the rehearsal. Before anything happens, every check runs:
  * each file to be changed must still be the version the agent started from;
  * the database's statements are replayed, in order, inside one real transaction, and every answer (rows read,
    rows changed, new row ids) must match what the agent was told; the transaction stays open and commits at its turn;
  * everything the agent read is read again. Web pages and other tools are read twice, so that whatever differs
    between two fresh reads (timestamps, counters, tokens) is known to change on its own and is not called a change.
Any real difference stops the apply before anything happens and shows what changed.

Then the changes happen in causal order: a change that uses another's result goes after it, and its references are
filled in with the real values first. Each change is marked as underway on disk before its irreversible step, so a
crash leaves a record of exactly which change may or may not have happened, and nothing is ever done twice
silently. Web requests carry an Idempotency-Key and emails a fixed Message-ID, so a retry can be recognised.
"""
from __future__ import annotations

import concurrent.futures
import difflib
import email.utils
import json
import os
import re
import smtplib
import socket
import sqlite3
import ssl
import stat
import time
import urllib.error
from email.message import EmailMessage

from . import budgets, events, services
from .conditions import ConditionError, evaluate as evaluate_condition
from .core import (APPLIED, APPLYING, CONFLICT, DISCARDED, FAILED, MASK, PENDING, SKIPPED, SQL_SECONDS, UNKNOWN, WORDS, CutOff, NoAnswer, alone, as_text,
                   atomic_write, fetch, file_hash, fill_email, fill_request, fill_secrets, fill_sql, in_time, mask_secrets,
                   read_rows, refs_in, rows_changed, SecretError, sha, split_ref, sql_problem, sqlite_authorizer, sqlite_ro, substitute, text_in,
                   tls_context, Unresolved, visible, within)
from .mcpclient import UpstreamError, result_text, result_value
from .rules import RuleError
from .schema import validate
from .undoing import keepable

# Before a difference in a web page or tool answer counts as the world having moved, Rehearse reads it once more
# this long after the first two reads, so values that tick once a second (or on a coarse clock) show as changing
# on their own.
SETTLE_SECONDS = 1.1

MISSING = object()


class Conflict(Exception):
    def __init__(self, problem):
        super().__init__(problem["message"])
        self.problem = problem


class Failed(Exception):
    """It did not happen."""


class Unknown(Exception):
    """It may or may not have happened."""


def _short(v):
    if v is MISSING:
        return "(absent)"
    t = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    return t if len(t) <= 300 else t[:300] + "…"


def seal(value, salt):
    """The same shape with a fingerprint in place of each value. Two of them can be compared field by field, but not read."""
    def mark(v):
        return "~" + sha(salt + json.dumps(v, ensure_ascii=False, default=str))[:24]
    if isinstance(value, dict):
        return {k if re.fullmatch(r"[A-Za-z_$@][\w$-]{0,60}", str(k)) else mark(k): seal(v, salt) for k, v in value.items()}
    if isinstance(value, list):
        return [seal(v, salt) for v in value]
    if isinstance(value, str) and "\n" in value:
        return "\n".join(mark(line) for line in value.splitlines())
    return mark(value)


def _join(path, key):
    return "%s.%s" % (path, key) if path else str(key)


def differences(old, a, *more, path="", out=None, limit=8):
    """Where `old` differs from now, ignoring whatever differs between fresh reads `a`, `more[0]`, ...

    Returns [path, before, now] triples. Whatever changes between reads moments apart (a clock, a request id, a
    view counter, a rotating token) changes on its own, so a difference there is not evidence that the world moved.
    """
    if out is None:
        out = []
    if len(out) >= limit:
        return out
    if isinstance(old, dict) and isinstance(a, dict) and all(isinstance(m, dict) for m in more):
        for k in dict.fromkeys(list(old) + list(a) + [x for m in more for x in m]):
            ka, km = a.get(k, MISSING), [m.get(k, MISSING) for m in more]
            if any((ka is MISSING) != (x is MISSING) for x in km):
                continue  # a field that comes and goes on its own
            if ka is MISSING:
                out.append([_join(path, k), _short(old[k]), "(absent)"])
            else:
                differences(old.get(k, MISSING), ka, *km, path=_join(path, k), out=out, limit=limit)
        return out
    if isinstance(old, list) and isinstance(a, list) and all(isinstance(m, list) for m in more):
        if any(len(m) != len(a) for m in more):
            return out  # a list whose length changes on its own, such as a live feed
        if len(old) != len(a):
            out.append([path or "$", "%d items" % len(old), "%d items" % len(a)])
            return out
        for i, items in enumerate(zip(old, a, *more)):
            differences(*items, path="%s[%d]" % (path, i), out=out, limit=limit)
        return out
    if isinstance(old, str) and isinstance(a, str) and all(isinstance(m, str) for m in more) and (
            "\n" in old or "\n" in a):
        return _text_differences(old, a, more, path, out, limit)
    if any(m != a for m in more):
        return out  # changes on its own
    if old != a:
        out.append([path or "$", _short(old), _short(a)])
    return out


def _text_differences(old, a, more, path, out, limit):
    ol, al = old.splitlines()[:3000], a.splitlines()[:3000]
    unstable = set()  # lines that differ between the fresh reads
    for m in more:
        unstable |= set(al) ^ set(m.splitlines()[:3000])
    sm = difflib.SequenceMatcher(None, ol, al, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        removed, added = ol[i1:i2], al[j1:j2]
        if all(x in unstable for x in added) and (added or all(x in unstable for x in removed)):
            continue  # what replaced it changes on its own anyway
        out.append([(path or "$") + " line %d" % (j1 + 1), _short("\n".join(removed)) or "(nothing)",
                    _short("\n".join(added)) or "(nothing)"])
        if len(out) >= limit:
            break
    return out


def _mail_addresses(items):
    """Each address as (header form, envelope form).

    Names in any language stay in the header, where the email library encodes them; the envelope carries only the
    bare address. A domain in another script (bücher.de) goes out in its ASCII form (xn--bcher-kva.de), so the mail
    server needs no special support for it.
    """
    out = []
    for name, addr in email.utils.getaddresses([str(x) for x in items or ()]):
        if not addr:
            continue
        local, at, domain = addr.rpartition("@")
        if at and not domain.isascii():
            try:
                addr = local + "@" + domain.encode("idna").decode("ascii")
            except UnicodeError:
                pass
        out.append((email.utils.formataddr((name, addr)) if name else addr, addr))
    return out


def gits_own(rel):
    """Whether a path is in a .git folder: its settings and hooks are commands that Git runs."""
    return any(part.rstrip(". ").lower() in (".git", "git~1") for part in rel.replace("\\", "/").split("/"))


def _file_text(path):
    try:
        return text_in(path)
    except OSError:
        return None


def _short_result(result):
    """A result as a notice carries it: the fields that identify what happened, not whole bodies."""
    if not isinstance(result, dict):
        return None
    keep = ("id", "url", "location", "number", "path", "sha256", "deleted", "database", "changes", "committed",
            "status", "message_id", "accepted")
    out = {k: result[k] for k in keep if k in result and not isinstance(result[k], (dict, list))}
    return out or None


def _udiff(a, b, before, after, limit=80):
    lines = list(difflib.unified_diff((a or "").splitlines(True), (b or "").splitlines(True), before, after, n=2))
    text = "".join(x if x.endswith("\n") else x + "\n" for x in lines[:limit])
    return text + ("…\n" if len(lines) > limit else "")


def _default_mode():
    um = os.umask(0o022)
    os.umask(um)
    return 0o666 & ~um


def email_config():
    env = os.environ
    port = int(env.get("REHEARSE_SMTP_PORT") or 587)
    security = (env.get("REHEARSE_SMTP_SECURITY") or ("ssl" if port == 465 else "starttls" if port == 587
                                                      else "none")).lower()
    return {"dir": env.get("REHEARSE_EMAIL_DIR"), "host": env.get("REHEARSE_SMTP_HOST"), "port": port,
            "security": security, "user": env.get("REHEARSE_SMTP_USER"),
            "password": env.get("REHEARSE_SMTP_PASSWORD"),
            "from": env.get("REHEARSE_SMTP_FROM") or env.get("REHEARSE_SMTP_USER")}


def email_problem():
    cfg = email_config()
    if cfg["dir"]:
        return None
    if not cfg["host"]:
        return "Email sending is not set up. %s." % WORDS["mail"]
    if not cfg["from"]:
        return "Email sending needs a sender: %s." % WORDS["sender"]
    if cfg["security"] not in ("starttls", "ssl", "none"):
        return "REHEARSE_SMTP_SECURITY must be starttls, ssl or none."
    return None


class Applying:
    """The apply side of a Session (session.py)."""

    # what goes, in what order

    def _toposort(self, ids):
        remaining = {i: {d for d in self.deps(self.units[i]) if d in ids} for i in ids}
        order = []
        while remaining:
            ready = [i for i, ds in remaining.items() if not ds]
            i = min(ready, key=lambda x: self.units[x]["n"])  # creation order, except where results are needed
            order.append(i)
            del remaining[i]
            for ds in remaining.values():
                ds.discard(i)
        return order

    def plan(self, ids):
        """The chosen changes that can go, in order, and those held back because a change they use is not chosen. What has been approved
        and waits (grace.py) isn't chosen again."""
        waits = self.waiting_to_happen()
        chosen = {i for i in ids if i in self.units and self.units[i]["status"] in PENDING and i not in waits}
        held = {}
        changed = True
        while changed:
            changed = False
            for i in sorted(chosen, key=lambda x: self.units[x]["n"]):
                for d in self.deps(self.units[i]):
                    if self.units[d]["status"] not in (APPLIED, SKIPPED) and d not in chosen:
                        chosen.discard(i)
                        held[i] = d
                        changed = True
                        break
        return self._toposort(chosen), held

    # checks

    def _as_kept(self, value):
        """An answer as it's kept: whole on a person's computer, and as fingerprints in a repository (github.export)."""
        return seal(value, self.state["sealed"]) if self.state.get("sealed") else value

    def _only_reads(self, r):
        """A hook for changesets that come from elsewhere (a pull request): refuse to look again at what isn't a read."""

    def _recheck(self, r):
        """Read again something the agent read; describe any real difference."""
        d = self._look_again(r)
        if d and self.state.get("sealed"):  # what it was isn't known here: say where it changed
            def shown(path, v):
                return v if path == "status" or re.fullmatch(r"\d+ items|\(absent\)", v) else None
            d["diff"], d["diffs"] = "", [[p, shown(p, a), shown(p, b)] for p, a, b in d["diffs"] if p != "rows"]
        return d

    def _look_again(self, r):
        src = r["source"]
        try:
            self._only_reads(r)
            if src == "file":
                path = os.path.join(self.root, r["path"])
                now = file_hash(path)
                if now == r["hash"]:
                    return None
                before = self.store.blob(r["blob"]) if r.get("blob") else None  # not kept for big and binary files
                after = _file_text(path) if before is not None else None
                diff = _udiff(before, after, "when the agent read it", "now") if after is not None else ""
                return {"key": r["key"], "source": "file", "what": r["path"],
                        "message": "%s has changed since the agent read it." % r["path"] if now else
                        "%s has been deleted since the agent read it." % r["path"], "diff": diff, "diffs": []}
            if src == "sql":
                if self.db_backend is not None:
                    return self.db_backend.recheck(r)
                conn = sqlite_ro(self.sqlite)
                try:
                    _, rows, digest, n = read_rows(conn.execute(r["sql"], r["params"]))
                finally:
                    conn.close()
                if n == r["nrows"] and (r.get("volatile") or digest == r["rows_hash"]):
                    return None
                return {"key": r["key"], "source": "sql", "what": r["sql"],
                        "message": "This query gives a different answer now (%d row(s), was %d)." % (n, r["nrows"]),
                        "diffs": [["rows", _short(r.get("rows", [])[:5]), _short(rows[:5])]]}
            if src == "web":
                sent = fill_secrets({"url": r["url"], "headers": r.get("headers"), "body": r.get("body")},
                                    self.secrets)

                def get():
                    status, _, text, parsed = fetch(r["method"], sent["url"], sent["headers"], sent["body"],
                                                    stay=bool(sent.get("stay") or r.get("stay")))
                    text = mask_secrets(text, self.secrets)
                    if parsed is not None:
                        parsed = json.loads(text)
                    return status, self._as_kept(parsed if parsed is not None else text[:100000])
                (sa, a), (sb, b) = get(), get()

                def web_diffs(*more):
                    found = []
                    if all(s == sa for s, _ in more) and sa != r["status"]:
                        found.append(["status", str(r["status"]), str(sa)])
                    return found + differences(self._read_value(r), a, *[v for _, v in more])
                diffs = web_diffs((sb, b))
                if diffs:  # two quick reads can agree on a clock that ticks once a second: look again a moment later
                    time.sleep(SETTLE_SECONDS)
                    diffs = web_diffs((sb, b), get())
                if not diffs:
                    return None
                return {"key": r["key"], "source": "web", "what": "%s %s" % (r["method"], r["url"]),
                        "message": "This page answers differently now.", "diffs": diffs}
            if src == "tool":
                def call():
                    return self._as_kept(self._ask_again(r))
                a, b = call(), call()
                diffs = differences(self._read_value(r), a, b)
                if diffs:  # two quick reads can agree on a clock that ticks once a second: look again a moment later
                    time.sleep(SETTLE_SECONDS)
                    diffs = differences(self._read_value(r), a, b, call())
                if not diffs:
                    return None
                return {"key": r["key"], "source": "tool",
                        "what": "%s %s" % (r["tool"], json.dumps(r["args"], ensure_ascii=False)[:120]),
                        "message": "This tool answers differently now.", "diffs": diffs}
        except Exception as e:  # noqa: BLE001 - any failure to look again is itself worth showing
            what = r.get("path") or r.get("url") or r.get("sql") or r.get("tool")
            return {"key": r["key"], "source": src, "what": what, "message": "This can't be read again now: %s" % e,
                    "diffs": [], "unread": True}
        return None

    def _ask_again(self, r):
        """What a tool that only reads says now."""
        res = self.ask(r["server"], r["tool"], r["args"])
        if res.get("isError"):  # the agent had an answer; this isn't another one
            raise UpstreamError(result_text(res)[:500] or "the tool reported an error")
        return result_value(res)

    def _read_value(self, r):
        if r.get("value_blob"):
            return json.loads(self.store.blob(r["value_blob"]))
        return r.get("value")

    def _keep_value(self, r, value):
        r.pop("value", None)
        r["value_blob"] = self.store.put_blob(json.dumps(self._as_kept(value), ensure_ascii=False, default=str))

    def check_reads(self, skip_units=(), skip_paths=()):
        """Read again everything the agent read, except what a change being applied already checks itself."""
        reads = [r for r in self.state["reads"] if r.get("unit") not in skip_units
                 and not (r["source"] == "file" and r["path"] in skip_paths)]
        if not reads:
            return []
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            found = list(ex.map(self._recheck, reads))
        return [d for d in found if d]

    def _compare_rows(self, i, s, rows, digest, n, loose, resolve):
        if n != s["nrows"]:
            return {"message": "Statement %d returns %d row(s) now; it returned %d in the rehearsal."
                               % (i, n, s["nrows"]), "before": _short((s.get("rows") or [])[:5]),
                    "now": _short(rows[:5])}
        if loose:
            return None
        recorded = s.get("rows")
        if recorded is not None and refs_in(recorded):
            rec = substitute(recorded, resolve)[0]
            same = [[as_text(v) for v in r] for r in rec] == [[as_text(v) for v in r] for r in rows[:len(rec)]]
        else:
            same = digest == s["rows_hash"]
        if same:
            return None
        return {"message": "Statement %d returns different rows now." % i, "before": _short((recorded or [])[:5]),
                "now": _short(rows[:5])}

    def _replay(self, u, resolve, force=False, dry=False):
        """Run the database's statements for real inside one transaction and compare every answer.

        Returns (open connection or None, issues, fatal). The connection holds the transaction open; COMMIT it to
        make the changes real, or ROLLBACK. With dry=True, references whose changes have not happened yet keep
        their placeholder text, exactly as in the rehearsal, so the replay still shows whether the database has
        moved; that transaction is always rolled back.
        """
        if self.db_backend is not None:
            return self.db_backend.replay(u, resolve, force=force, dry=dry)
        p = u["payload"]
        db = p["database"]
        if p.get("base") == "present" and not os.path.exists(db):
            return None, [{"message": "The database file %s no longer exists." % db}], True
        conn = sqlite3.connect(db, isolation_level=None, timeout=15)
        conn.set_authorizer(sqlite_authorizer)

        def close(rollback=True):
            if rollback:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            conn.close()

        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.Error as e:
            conn.close()
            return None, [{"message": "The database is busy (%s). Try again in a moment." % e}], True
        issues, fatal, tainted = [], False, False
        for i, s in enumerate(p["statements"], 1):
            try:
                sql, params, missing = fill_sql(s, resolve)
            except ValueError as e:  # staged by an older version, which let this through
                issues.append({"statement": i, "sql": s["sql"], "message": "Statement %d: %s" % (i, e)})
                fatal = True
                break
            if missing and not dry:
                close()
                raise Unresolved(missing)
            try:
                in_time(conn, 4 * SQL_SECONDS)  # the same took less in the rehearsal
                before = conn.total_changes
                cur = conn.execute(sql, params)
                _, rows, digest, n = read_rows(cur)
                rowcount, lastrowid = rows_changed(conn, cur, sql, before), cur.lastrowid
            except (sqlite3.Error, ValueError, OverflowError) as e:
                issues.append({"statement": i, "sql": s["sql"], "message": "Statement %d fails now: %s" % (i, sql_problem(e, 4 * SQL_SECONDS))})
                fatal = True
                break
            loose = s.get("volatile") or tainted
            if "rows_hash" in s:
                problem = self._compare_rows(i, s, rows, digest, n, loose, resolve)
                if problem:
                    issues.append(dict(problem, statement=i, sql=s["sql"]))
            if s["kind"] == "write":
                if rowcount != s.get("rowcount") and s.get("rowcount") != -1:  # -1 with a count now: staged by an older version, which left it open
                    issues.append({"statement": i, "sql": s["sql"], "message": (
                        "Statement %d changes %d row(s) now; it changed %d in the rehearsal."
                        % (i, rowcount, s.get("rowcount")))})
                elif s.get("lastrowid") is not None and lastrowid != s["lastrowid"]:
                    issues.append({"statement": i, "sql": s["sql"], "message": (
                        "Statement %d would create row id %s now, but the agent was told %s, and may have used it."
                        % (i, lastrowid, s["lastrowid"]))})
                if s.get("volatile"):
                    tainted = True  # later answers may contain the time or random values it wrote
        if dry or fatal or (issues and not force):
            close()
            return None, issues, fatal
        return conn, issues, False

    def _file_conflict(self, u, current):
        p = u["payload"]
        path = os.path.join(self.root, p["path"])
        base = self.store.blob(p["base_blob"]) if p.get("base_blob") else "" if p["base"] is None else None
        if current is None:
            msg = "%s has been deleted since the agent started on it." % p["path"]
        elif p["base"] is None:
            msg = "%s has been created by someone else since the agent started on it." % p["path"]
        else:
            msg = "%s has been changed by someone else since the agent started on it." % p["path"]
        now = _file_text(path) if current is not None else ""
        return {"type": "changed", "message": msg,
                "diff": _udiff(base, now, "what the agent started from", "now") if None not in (base, now) else ""}

    def _preflight(self, order, accept=(), force=(), hold=True):
        """Every check, before anything happens. Returns (problems, open database transactions)."""
        problems = {"drift": [], "units": {}}
        units = [self.units[i] for i in order]
        if any(u["kind"] == "email" for u in units):
            msg = email_problem()
            if msg:
                for u in units:
                    if u["kind"] == "email":
                        problems["units"][u["id"]] = {"type": "setup", "message": msg}
        for u in units:
            undone = ["#%d" % self.units[d]["n"] for d in self.deps(u) if self.units[d].get("undone")]
            if undone:  # its link, id or file no longer exists, whatever the person ticks
                problems["units"][u["id"]] = {"type": "undone", "message": "It uses the result of %s, which was undone. Leave it "
                                              "out, or have the agent do that step again." % " and ".join(undone)}
                continue
            if u["kind"] == "tool":
                try:
                    self.upstream(u["payload"]["server"])
                except UpstreamError as e:
                    problems["units"][u["id"]] = {"type": "setup", "message": str(e)}
            if u["kind"] == "file" and u["id"] not in force:
                current = file_hash(os.path.join(self.root, u["payload"]["path"]))
                if current != u["payload"]["base"]:
                    problems["units"][u["id"]] = self._file_conflict(u, current)
        skip_units = {u["id"] for u in units if u["kind"] == "db"}
        skip_paths = {u["payload"]["path"] for u in units if u["kind"] == "file"}
        for d in self.check_reads(skip_units, skip_paths):
            d["accepted"] = d["key"] in accept
            problems["drift"].append(d)
        conns = {}
        for u in units:
            if u["kind"] != "db" or u["id"] in problems["units"]:
                continue
            # one that uses other changes' results is replayed now with its placeholders, and for real at its turn
            waiting = any(self.units[d]["status"] != APPLIED for d in self.deps(u))
            conn, issues, fatal = self._replay(u, self.resolver(), force=u["id"] in force, dry=waiting)
            if issues and (fatal or u["id"] not in force):
                problems["units"][u["id"]] = {"type": "setup" if issues[0].get("setup") else "db", "message": issues[0]["message"], "issues": issues}
            if conn is not None:
                if hold:
                    conns[u["id"]] = conn
                else:
                    conn.execute("ROLLBACK")
                    conn.close()
        return problems, conns

    def check(self):
        """What would stop the pending changes right now (nothing happens)."""
        with self.lock:
            self._ask_database()
            pending = [u["id"] for u in self.units.values() if u["status"] in PENDING]
            order, _ = self.plan(pending)
            problems = self._preflight(order, hold=False)[0] if order else {"drift": [], "units": {}}
            problems["outside"] = self.outside_changes()
            return problems

    # doing it

    def apply(self, ids, accept=(), force=(), request=None, actor=None, seen=None, tests=(), wait=None):
        """Do these changes. seen: {id: version} as the person saw them (from changes()); if the agent has changed one
        since, nothing happens and they are shown the new one. tests: numbers of runs (running.py) that must pass once more first,
        on exactly these changes. wait: whether what can't be taken back waits a while first (grace.py): True, False, or as it is set."""
        with events.acting(actor or events.current() or events.person()):
            proof, report = self._prove(ids, request, seen, tests)
            return report or self._apply(ids, accept, force, request, seen, tests=tests, proof=proof, wait=wait)

    def _with_request(self, ids, request):
        """The agent asked for these now: apply them, and whatever they need."""
        req = next((r for r in self.state.get("requests", []) if r["id"] == request), None) if request else None
        return list(dict.fromkeys(list(ids) + req["units"])) if req else ids

    def _apply(self, ids, *a, **k):
        with alone(self.home, self.root):  # what another rehearsal of this folder does at this moment is done first
            return self._round(ids, *a, **k)

    def _round(self, ids, accept=(), force=(), request=None, seen=None, by_rule=False, tests=(), proof=None, wait="over"):
        accept, force = set(accept or ()), set(force or ())
        with self.lock:
            ids = self._with_request(ids, request)
            self._ask_database()
            order, held = self.plan(ids)
            report = {"applied": [], "held": [{"id": i, "n": self.units[i]["n"], "needs": d,
                                               "needs_n": self.units[d]["n"]} for i, d in held.items()],
                      "problems": None, "stopped": None, "not_applied": []}
            if not order:
                return report
            sid = self.state["session"]
            events.emit("apply.started", session=sid, changes=[self.units[i]["n"] for i in order],
                        accepted=sorted(accept) or None, forced=sorted(force) or None, request=request)
            edited = [i for i in order if seen is not None and seen.get(i) != self.version(self.units[i])]
            if edited:
                events.emit("apply.stopped", session=sid, reason="the agent changed something after it was looked at",
                            changes=[self.units[i]["n"] for i in edited])
                report["problems"] = {"drift": [], "units": {i: {"type": "edited", "message": "The agent changed this after you "
                                                              "last looked at it. This is how it is now."} for i in edited}}
                report["not_applied"] = list(order)
                return report
            try:
                seconds = self.waiting_time(wait)
                no = self._ruled(order, by_rule) or self._not_proved(order, tests, proof) or self._checks_before(order)
            except RuleError as e:
                no = "Nothing was applied. The rules can't be used: %s." % e
            if no:
                report["problems"] = {"drift": [], "units": {}, "rules": no}
                report["not_applied"] = list(order)
                return report
            over, give_back = self._book(order)
            if over:
                events.emit("apply.stopped", session=sid, reason="over the budget across agents", budget=over)
                report["problems"] = {"drift": [], "units": {}, "budget": over}
                report["not_applied"] = list(order)
                return report
            try:
                problems, conns = self._preflight(order, accept, force)
            except BaseException:
                give_back()
                raise
            if problems["units"] or any(not d["accepted"] for d in problems["drift"]):
                events.emit("apply.stopped", session=sid, reason="something changed since the rehearsal",
                            drift=[d["message"] for d in problems["drift"] if not d["accepted"]][:20] or None,
                            problems={str(self.units[k]["n"]): v["message"] for k, v in problems["units"].items()}
                            or None)
                for c in conns.values():
                    c.execute("ROLLBACK")
                    c.close()
                for uid, p in problems["units"].items():
                    u = self.units[uid]
                    u["conflict"] = p
                    u["error"] = p["message"]
                    if p["type"] in ("changed", "db"):
                        u["status"] = CONFLICT
                self.save()
                give_back()
                report["problems"] = problems
                report["not_applied"] = list(order)
                return report
            self.state.pop("partway", None)
            who = events.current() or {}
            for i in order:
                self.units[i].update(rules=self.rules_version(), policy=self.policy_versions() or None, signed=who["name"] if who.get("via") == "passkey" else None)
            later = self._later(order) if seconds else []
            for i in later:  # no transaction stays open meanwhile: everything is checked once more when the time is up
                conn = conns.pop(i, None)
                if conn is not None:
                    conn.execute("ROLLBACK")
                    conn.close()
            order = [i for i in order if i not in later]
            try:
                for k, uid in enumerate(order):
                    u = self.units[uid]
                    if self._going and uid in self._going["ids"] and self._stopped(uid):  # somebody has just changed their mind about what waited
                        report["not_applied"] = order[k:]
                        for i in order[k:]:
                            self._stopped(i)
                        break
                    if not self._apply_one(u, conns.pop(uid, None), uid in force):
                        report["stopped"] = {"id": uid, "n": u["n"], "status": u["status"], "error": u["error"]}
                        report["not_applied"] = order[k + 1:]
                        happened = [i for i in report["applied"] if self.units[i]["status"] == APPLIED]
                        if happened:  # offer to take back what had already happened
                            self.state["partway"] = {"stopped": uid, "ids": happened}
                        break
                    report["applied"].append(uid)
            finally:
                for c in conns.values():
                    try:
                        c.execute("ROLLBACK")
                    except Exception:  # noqa: BLE001
                        pass
                    c.close()
                give_back()
                self._after_round(bool(report["applied"]))
            report["after"] = self._checks_after([i for i in report["applied"] if self.units[i]["status"] == APPLIED])
            if later and report["stopped"]:
                report["not_applied"] = report["not_applied"] + later
            elif later:
                report["later"] = self._hold_back(later, seconds, accept, force, tests)
            return report

    def _book(self, order):
        """Count this round against the budget every agent shares, before anything happens. Returns why it can't go
        ahead (or None), and what to call afterwards to give back whatever didn't happen."""
        def nothing():
            pass
        try:
            shared = self._budget_across()
            if shared is None:
                return None, nothing
            who = "%s, %s" % ((events.current() or {}).get("name") or "someone", self.state["session"])
            booking = shared.book(self._amounts(order), who)
        except budgets.OverBudget as e:
            return "Nothing was applied. " + budgets.explain(e.over, *self.raise_budget), nothing
        except budgets.BudgetError as e:
            return "Nothing was applied: %s." % e, nothing

        def give_back():
            try:
                shared.settle(booking, self._amounts([i for i in order if self.units[i]["status"] in (
                    APPLIED, UNKNOWN, APPLYING)]))
            except budgets.BudgetError as e:  # it stays counted, which never lets too much happen
                self.log(str(e))
        return None, give_back

    def _missing_text(self, refs):
        parts = []
        for r in refs:
            base, path = split_ref(r)
            uid = self.state["tokens"].get(base)
            u = self.units.get(uid) if uid else None
            if u is None:
                parts.append("%s is not a reference from this rehearsal" % r)
            elif u["status"] != APPLIED:
                parts.append("%s needs change #%d, which has not happened" % (r, u["n"]))
            else:
                parts.append("%s: change #%d happened, but its result has no field %s. Its result: %s" % (
                    r, u["n"], ".".join(path) or "that can stand for it",
                    json.dumps(u["result"], ensure_ascii=False, default=str)[:400]))
        return "; ".join(parts)

    def _apply_one(self, u, conn, force):
        resolve = self.resolver()
        u["error"], u["conflict"] = None, None
        skipped = [d for d in self.deps(u) if self.units[d]["status"] == SKIPPED]
        if skipped:
            if conn is not None:
                conn.execute("ROLLBACK")
                conn.close()
            u["status"] = SKIPPED
            u["error"] = "Skipped because it uses the result of %s, which was skipped." % ", ".join(
                "#%d" % self.units[d]["n"] for d in skipped)
            self.save()
            self._receipt(u)
            return True
        when = u["payload"].get("when") if isinstance(u["payload"], dict) else None
        if when:
            try:
                holds, used = evaluate_condition(when, resolve)
            except ConditionError as e:
                u["status"], u["error"] = FAILED, "Not sent: " + str(e)
                self.save()
                self._receipt(u)
                return False
            u["condition"] = {"when": when, "values": used, "held": holds}
            if not holds:
                u["status"] = SKIPPED
                u["error"] = "Skipped: its condition (%s) did not hold. %s" % (when, ", ".join(
                    "%s was %s" % (k, json.dumps(v, default=str)) for k, v in used.items()))
                self.save()
                self._receipt(u)
                return True
        try:
            no = self._at_its_turn(u)
        except RuleError as e:
            no = "The rules can't be used: %s" % e
        if no:
            if conn is not None:
                conn.execute("ROLLBACK")
                conn.close()
            u["status"], u["error"] = FAILED, "Not sent: %s." % no
            self.save()
            self._receipt(u)
            return False
        try:
            kind = u["kind"]
            if kind == "file":
                with alone(self.home, self.root, "file", 5):
                    result = self._apply_file(u, resolve, force)
            elif kind == "db":
                result = self._apply_db(u, conn, resolve, force)
            elif kind == "web":
                result = self._apply_web(u, resolve)
            elif kind == "email":
                result = self._apply_email(u, resolve)
            else:
                result = self._apply_tool(u, resolve)
        except Unresolved as e:
            u["status"], u["error"] = FAILED, "Not sent: " + self._missing_text(e.refs)
        except Conflict as e:
            u["status"], u["conflict"], u["error"] = CONFLICT, e.problem, e.problem["message"]
        except Failed as e:
            u["status"], u["error"] = FAILED, str(e)
        except Unknown as e:
            u["status"], u["error"] = UNKNOWN, str(e)
        except Exception as e:  # noqa: BLE001
            started = u["status"] == APPLYING and not (u["kind"] == "file" and file_hash(os.path.join(self.root, u["payload"]["path"])) == u["payload"]["old"])  # a file that is as it was
            u["status"] = UNKNOWN if started else FAILED
            u["error"] = "%s: %s" % (type(e).__name__, e) + (" (it may or may not have happened)" if started else "")
        else:
            u["status"], u["result"], u["applied_at"] = APPLIED, result, time.time()
            self._has_gone(u)
        u["error"] = mask_secrets(u["error"], self.secrets)
        self.save()
        self._receipt(u)
        return u["status"] == APPLIED

    def _underway(self, u):
        """Put on record that this change is about to happen. If that fails, it doesn't happen."""
        before = u["status"]
        u["status"] = APPLYING
        try:
            self.save(sure=True)
        except BaseException:
            u["status"] = before
            raise

    def _apply_file(self, u, resolve, force):
        p = u["payload"]
        path = os.path.join(self.root, p["path"])
        final = None
        if p["final_blob"] and not p.get("raw"):
            final, missing = substitute(self.store.blob(p["final_blob"]), self.in_files(resolve))
            if missing:
                raise Unresolved(missing)
        if not within(path, self.root):
            raise Failed("%s now leads outside the workspace, through a link that wasn't there in the rehearsal." % p["path"])
        if gits_own(p["path"]):
            raise Failed("%s belongs to Git itself." % p["path"])
        current = file_hash(path)
        if current != p["base"] and not force:
            raise Conflict(self._file_conflict(u, current))
        data = final.encode("utf-8") if final is not None else None
        p["applying_hash"] = p["final_blob"] if p.get("raw") else sha(data)
        mode = stat.S_IMODE(os.stat(path).st_mode) if current else p.get("mode") or _default_mode()
        p["old"], p["old_mode"] = current, mode if current else None
        try:
            p["old_blob"] = self.store.keep(path, current) if current else None  # so that it can be put back
        except OSError:
            p["old_blob"] = None
        self._underway(u)
        if p["final_blob"] is None:
            if os.path.exists(path):
                os.unlink(path)
            self._manifest_note(p["path"])
            return {"path": p["path"], "deleted": True}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.store.take(p["final_blob"], path, mode) if p.get("raw") else atomic_write(path, data, mode)
        self._manifest_note(p["path"])
        return {"path": p["path"], "sha256": p["applying_hash"]}

    def _apply_db(self, u, conn, resolve, force):
        if conn is None:
            conn, issues, fatal = self._replay(u, resolve, force)
            if conn is None:
                raise Conflict({"type": "db", "message": issues[0]["message"], "issues": issues})
        writes = sum(1 for s in u["payload"]["statements"] if s["kind"] == "write")
        result = {"database": u["payload"]["database"], "changes": writes, "committed": True}
        extra = getattr(conn, "result", None)  # another database's transaction can add what it returned
        if callable(extra):
            result.update(extra() or {})
        number = None
        if hasattr(conn, "number"):  # and the number by which the database can say afterwards whether it happened
            try:
                number = conn.number()
            except Exception as e:  # noqa: BLE001
                conn.close()
                raise Failed("The connection to the database broke (%s); nothing was changed." % e)
            u["transaction"] = {"number": number, "result": result}
        try:
            self._underway(u)
        except BaseException:
            conn.close()
            raise
        try:
            conn.execute("COMMIT")
        except NoAnswer as e:
            said = self.db_backend.outcome(number, (0, 1, 2, 4, 8)) if number else None
            if said == "aborted":
                raise Failed("The connection broke before the database had committed (%s); nothing was changed." % e)
            if said != "committed":
                raise Unknown("The connection broke while the database was committing (%s), so this may or may not have happened. "
                              "Rehearse asks the database again when you check or approve this change." % e)
        except Exception as e:  # noqa: BLE001 - SQLite's errors, or another database's
            try:
                conn.execute("ROLLBACK")
            except Exception:  # noqa: BLE001
                pass
            raise Failed("The database could not commit (%s); nothing was changed." % e)
        finally:
            conn.close()
        u.pop("transaction", None)
        if self.state["sql"].get("unit") == u["id"]:
            self._reset_sql()
        return result

    def _ask_database(self):
        """What became of a database change that was cut off while it was committed: the database knows."""
        for u in self.units.values():
            was = u.get("transaction") or {}
            if u["kind"] != "db" or u["status"] != UNKNOWN or not was.get("number") or not hasattr(self.db_backend, "outcome"):
                continue
            said = self.db_backend.outcome(was["number"])
            if said == "committed":
                u["status"], u["result"], u["error"], u["applied_at"] = APPLIED, was["result"], None, time.time()
                if self.state["sql"].get("unit") == u["id"]:
                    self._reset_sql()
            elif said == "aborted":
                u["status"], u["error"] = FAILED, "This was cut off before the database had committed; nothing was changed."
            else:
                continue
            u.pop("transaction")
            self.save()
            self._receipt(u)

    def _apply_web(self, u, resolve):
        req, missing = fill_request(u["payload"], resolve)
        if missing:
            raise Unresolved(missing)
        try:
            sent = fill_secrets(req, self.secrets)
        except SecretError as e:
            raise Failed("Not sent: %s" % e)
        headers = dict(sent["headers"])
        repeat = services.repeat_header(sent["url"])
        if not any(k.lower() == repeat.lower() for k in headers):
            # the same key after an unknown outcome, so that it can't happen twice; a new one after a clear refusal,
            # because services such as Stripe answer a repeated key with the first answer, even once the cause is fixed
            headers[repeat] = "rehearse-%s-%s%s" % (self.state["session"], u["id"], "-%d" % (u["refused"] + 1) if u.get("refused") else "")
        self._underway(u)
        broke = False
        try:
            status, rh, text, parsed = fetch(sent["method"], sent["url"], headers, sent["body"], timeout=60,
                                            stay=bool(sent.get("stay")), longest=300)
        except CutOff as e:
            if not 200 <= e.status < 300:
                raise Unknown("No complete answer came back (%s), so it may or may not have happened. %s" % (e, services.about_repeating(sent["url"])))
            status, rh, text, parsed, broke = e.status, {}, "", None, True  # it did happen, and only what it gave back is lost
        except urllib.error.URLError as e:
            reason = e.reason
            if isinstance(reason, (ConnectionRefusedError, socket.gaierror, ssl.SSLCertVerificationError)):
                raise Failed("The request could not be sent: %s" % reason)
            raise Unknown("The connection broke after the request was sent (%s), so it may or may not have "
                          "happened. %s" % (reason, services.about_repeating(sent["url"])))
        except ValueError as e:
            raise Failed("The request could not be sent: %s" % e)
        except (socket.timeout, TimeoutError, ConnectionError, OSError) as e:
            raise Unknown("No complete answer came back (%s), so it may or may not have happened. %s" % (
                e, services.about_repeating(sent["url"])))
        u["http_status"], u["reference"] = status, services.reference(rh)
        masked = mask_secrets(text, self.secrets)
        if masked != text:
            text = masked
            try:
                parsed = json.loads(text) if parsed is not None else None
            except ValueError:
                parsed = None
        if status >= 400 and status not in (u["payload"].get("accept_status") or []):
            said = "HTTP %d: %s" % (status, text.strip()[:500])
            if services.unclear(status):
                raise Unknown("%s\nA server that breaks down like this may or may not have done it. %s" % (
                    said, services.about_repeating(sent["url"])))
            if status not in (409, 425):  # those can be about an earlier try that is still under way
                u["refused"] = u.get("refused", 0) + 1
            raise Failed(said)
        if broke:
            return {"status": status, "note": "It happened, but the answer broke off, so nothing after it can use what it said."}
        no = services.elsewhere(status, rh) or services.refused(sent["url"], parsed)  # some services say no with HTTP 200
        if no:
            u["refused"] = u.get("refused", 0) + 1
            raise Failed(no)
        stripped = text.strip()
        if parsed is not None:
            result = parsed
        elif stripped and len(stripped) <= 500 and "\n" not in stripped:
            result = stripped
        else:
            result = {"text": text[:2000]} if stripped else None
        loc = mask_secrets(next((v for k, v in rh.items() if k.lower() == "location"), None), self.secrets)
        if loc:
            if isinstance(result, dict):
                result.setdefault("location", loc)
            elif result is None:
                result = {"location": loc}
        return result if result is not None else {"status": status}

    def _apply_email(self, u, resolve):
        msg, missing = fill_email({k: v for k, v in u["payload"].items() if k != "when"}, resolve)
        if missing:
            raise Unresolved(missing)
        problem = email_problem()
        if problem:
            raise Failed(problem)
        cfg = email_config()
        sender = cfg["from"] or "rehearse@localhost"
        sender, addr = (_mail_addresses([sender]) or [(sender, sender)])[0]
        to, cc, bcc = (_mail_addresses(msg[k]) for k in ("to", "cc", "bcc"))
        m = EmailMessage()
        m["From"] = sender
        m["To"] = ", ".join(h for h, _ in to)
        if cc:
            m["Cc"] = ", ".join(h for h, _ in cc)
        m["Subject"] = msg["subject"]
        m["Date"] = email.utils.formatdate(localtime=True)
        domain = addr.rsplit("@", 1)[1] if "@" in addr else "rehearse.local"
        mid = "<rehearse.%s.%s@%s>" % (self.state["session"], u["id"], domain)
        m["Message-ID"] = mid  # the same for any retry, so a duplicate can be recognised
        m.set_content(msg["body"])
        if cfg["dir"]:
            os.makedirs(cfg["dir"], exist_ok=True)
            path = os.path.join(cfg["dir"], "%s-%s.eml" % (self.state["session"], u["id"]))
            self._underway(u)
            atomic_write(path, bytes(m), 0o644)
            return {"message_id": mid, "to": msg["to"], "saved_to": path}
        ctx = tls_context()
        # The name given to the mail server. smtplib would look up this computer's full DNS name, which on macOS
        # can take minutes when reverse DNS doesn't answer; the plain host name says the same without waiting.
        helo = os.environ.get("REHEARSE_SMTP_HELO") or socket.gethostname() or "localhost"
        try:
            if cfg["security"] == "ssl":
                smtp = smtplib.SMTP_SSL(cfg["host"], cfg["port"], local_hostname=helo, timeout=30, context=ctx)
            else:
                smtp = smtplib.SMTP(cfg["host"], cfg["port"], local_hostname=helo, timeout=30)
                if cfg["security"] == "starttls":
                    smtp.starttls(context=ctx)
            if cfg["user"]:
                smtp.login(cfg["user"], cfg["password"] or "")
        except (smtplib.SMTPException, OSError) as e:
            raise Failed("Could not reach the mail server: %s" % e)
        self._underway(u)
        try:
            # the envelope carries bare addresses: names (in any language) belong in the headers only
            refused = smtp.send_message(m, from_addr=addr, to_addrs=[a for _, a in to + cc + bcc])
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as e:
            raise Failed("The mail server refused it: %s" % e)  # it answered no, so it wasn't sent
        except smtplib.SMTPNotSupportedError as e:  # found before anything is sent
            raise Failed("The mail server can't take this email: %s" % e)
        except (smtplib.SMTPException, OSError) as e:
            raise Unknown("The mail server stopped answering while sending (%s), so it may or may not have been "
                          "sent. A retry uses the same Message-ID." % e)
        finally:
            try:
                smtp.quit()
            except (smtplib.SMTPException, OSError):
                pass
        return {"message_id": mid, "to": msg["to"], "refused": sorted(refused)}

    def _apply_tool(self, u, resolve):
        p = u["payload"]
        args, missing = substitute(p["args"], resolve)
        if missing:
            raise Unresolved(missing)
        try:
            self.upstream(p["server"])
        except UpstreamError as e:
            raise Failed(str(e))
        schema = next((e["schema"] for e in self.upstream_tools.values()
                       if e["server"] == p["server"] and e["upstream_name"] == p["tool"]), None)
        if schema:
            clear = [m for kind, m in validate(args, schema) if kind in ("type", "required")]
            if clear:
                raise Failed("Not sent: the real values don't fit %s: %s" % (p["tool"], "; ".join(clear)))
        self._underway(u)
        try:
            res = self.ask(p["server"], p["tool"], args, timeout=300)
        except UpstreamError as e:
            raise Unknown("The server stopped answering (%s), so the action may or may not have happened." % e)
        if res.get("isError"):
            raise Failed(result_text(res)[:800] or "the tool reported an error")
        return result_value(res)

    # discarding

    def discard(self, ids, actor=None):
        """Discard changes for good. A change that uses a discarded change's result goes with it."""
        with self.lock, events.acting(actor or events.current() or events.person()):
            todo = [i for i in ids if i in self.units and self.units[i]["status"] in PENDING]
            gone = set()
            while todo:
                i = todo.pop()
                if i in gone:
                    continue
                gone.add(i)
                for u in self.units.values():
                    if u["status"] in PENDING and u["id"] not in gone and i in self.deps(u):
                        todo.append(u["id"])
            self._let_go(gone)
            for i in gone:
                u = self.units[i]
                u["status"], u["discarded_at"] = DISCARDED, time.time()
                if u["kind"] == "db" and self.state["sql"].get("unit") == i:
                    self._reset_sql()
                self._receipt(u)
            self._after_round(False)
            order = sorted(gone, key=lambda x: self.units[x]["n"])
            return {"discarded": order, "also": [i for i in order if i not in ids]}

    # after each round

    def _rebaseline(self):
        """What the agent read is now checked against the world as it is after Rehearse's own changes."""
        def again(r):
            try:
                self._only_reads(r)
                if r["source"] == "file":
                    path = os.path.join(self.root, r["path"])
                    r["hash"] = file_hash(path)
                    text = None if self.state.get("sealed") else _file_text(path)
                    r["blob"] = self.store.put_blob(text) if text is not None else None
                elif r["source"] == "sql" and self.db_backend is not None:
                    self.db_backend.rebaseline(r)
                elif r["source"] == "sql":
                    conn = sqlite_ro(self.sqlite)
                    try:
                        _, rows, digest, n = read_rows(conn.execute(r["sql"], r["params"]))
                    finally:
                        conn.close()
                    r.update(rows_hash=digest, nrows=n, rows=rows[:50])
                elif r["source"] == "web":
                    sent = fill_secrets({"url": r["url"], "headers": r.get("headers"), "body": r.get("body")},
                                        self.secrets)
                    status, _, text, parsed = fetch(r["method"], sent["url"], sent["headers"], sent["body"],
                                                    stay=bool(sent.get("stay") or r.get("stay")))
                    text = mask_secrets(text, self.secrets)
                    parsed = json.loads(text) if parsed is not None else None
                    r["status"] = status
                    self._keep_value(r, parsed if parsed is not None else text[:100000])
                elif r["source"] == "tool":
                    self._keep_value(r, self._ask_again(r))
            except Exception:  # noqa: BLE001 - the next check will say it can't be read
                pass
            if self.state.get("sealed"):
                r.pop("rows", None)
                r.pop("blob", None)
        reads = self.state["reads"]
        if reads:
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                list(ex.map(again, reads))

    def _after_round(self, applied):
        if applied:
            self._rebaseline()
            if os.path.exists(os.path.join(self.dir, "manifest.json")):
                self._scan_baseline()  # what was shown at review is now the starting point
        self._finish_requests()
        if not any(u["status"] in PENDING + (APPLYING,) for u in self.units.values()):
            # nothing is waiting any more: credentials the agent passed are not kept on disk
            for u in self.units.values():
                if u["kind"] == "web":
                    h = u["payload"].get("headers") or {}
                    for k in list(h):
                        if not keepable(k, h[k]):
                            h[k] = MASK
            self.state["reads"] = []
        self.save()

    def _receipt_line(self, line):
        try:
            with open(os.path.join(self.dir, "receipt.txt"), "a", encoding="utf-8") as f:
                f.write(visible(" ".join(line.splitlines())) + "\n")
        except OSError:
            pass

    def _receipt(self, u):
        line = "%s  #%-3d %-9s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), u["n"], u["status"], " ".join(self._title(u).split()))
        if u["status"] == APPLIED and u.get("result") is not None:
            line += "  ->  " + json.dumps(u["result"], ensure_ascii=False, default=str)[:300]
        elif u.get("error"):
            line += "  (" + " ".join(u["error"].split())[:300] + ")"
        if u.get("reference"):
            line += "  [%s]" % " ".join(str(u["reference"]).split())
        under = (["signed by " + u["signed"]] if u.get("signed") else []) + (["rules " + u["rules"]] if u.get("rules") else []) + ["%s %s" % x for x in sorted((u.get("policy") or {}).items())]
        if under and u["status"] != DISCARDED:
            line += "  [%s]" % "; ".join(under)
        self._receipt_line(line)
        events.emit("change." + u["status"], session=self.state["session"], change=self.notice_change(u), rules=u.get("rules"), policy=u.get("policy"),
                    error=(u.get("error") or "")[:300] or None,
                    result=_short_result(u["result"]) if u["status"] == APPLIED else None)
