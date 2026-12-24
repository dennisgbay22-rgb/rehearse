"""Budgets across agents: how much may really happen in a period, counted over every agent together.

`--budget email=5` limits one changeset. A budget with a period, such as email=20/day, limits what happens for real,
whichever agent asked for it: every agent on this computer, or every pull request of a repository on GitHub.

It is checked at approval, just before anything happens. The whole round is booked first, in one atomic step, so two
approvals at the same moment can't both take the last place. Whatever then didn't happen (a condition that didn't
hold, a refusal, something that had moved) is given back. What may have happened stays counted.
"""
from __future__ import annotations

import json
import os
import random
import secrets
import sqlite3
import time

from .core import atomic_write

KINDS = {"file": "files", "files": "files", "sql": "sql", "db": "sql", "database": "sql", "web": "web",
         "http": "web", "email": "email", "emails": "email", "mail": "email", "tool": "tools", "tools": "tools"}
PERIODS = {"minute": 60, "hour": 3600, "day": 24 * 3600, "week": 7 * 24 * 3600, "month": 30 * 24 * 3600}
NOUNS = {"files": ("file change", "file changes"), "sql": ("database change", "database changes"),
         "web": ("web request", "web requests"), "email": ("email", "emails"),
         "tools": ("tool action", "tool actions")}
KEEP = max(PERIODS.values()) + 24 * 3600
HOW = "KIND=N/PERIOD, such as email=20/day, with KIND one of files, sql, web, email, tools and PERIOD one of " \
      "minute, hour, day, week, month"


class BudgetError(Exception):
    """The budget itself can't be read or kept, so nothing may happen on it."""


class OverBudget(Exception):
    def __init__(self, over):
        self.over = over
        super().__init__("over the budget across agents")


def count(kind, n):
    return "%d %s" % (n, NOUNS[kind][0 if n == 1 else 1])


def limit(kind, value):
    """(20, "day") from "20/day". ValueError says what is wrong."""
    n, sep, period = str(value).strip().lower().partition("/")
    period = period.strip().rstrip("s")
    if not sep or not n.strip().isdigit() or period not in PERIODS:
        raise ValueError("%s=%s isn't a budget across agents. Write %s" % (kind, value, HOW))
    return int(n), period


def kind_of(name):
    kind = KINDS.get(str(name).strip().lower())
    if kind is None:
        raise ValueError("there is no kind of change called %s. Write %s" % (name, HOW))
    return kind


def limits(found):
    """[("email", 5, "hour"), ("email", 20, "day")] from {"email": "5/hour, 20/day"}, as in .github/rehearse.json."""
    if not isinstance(found, dict):
        raise ValueError("budgets is an object such as {\"email\": \"20/day\"}")
    return sorted({(kind_of(name),) + limit(name, one) for name, value in found.items()
                   for one in str(value).split(",")})


class Shared:
    """Limits, and the ledger that counts what every agent has really done."""

    def __init__(self, limits_, ledger):
        self.limits, self.ledger = list(limits_), ledger

    def usage(self, now=None):
        now = now or time.time()
        entries = self.ledger.read() if self.limits else []
        return [{"kind": k, "used": sum(n for _, n in _within(entries, k, p, now)), "limit": top, "period": p}
                for k, top, p in self.limits]

    def book(self, amounts, who, now=None):
        """Count these now, or OverBudget. Returns what settle() needs afterwards."""
        now = now or time.time()
        booking = secrets.token_hex(8)

        def add(entries):
            over = self._over(entries, amounts, now)
            if over:
                raise OverBudget(over)
            return entries + [{"id": booking, "at": round(now, 3), "kind": k, "n": n, "who": who}
                              for k, n in sorted(amounts.items()) if n]
        self.ledger.change(add, now)
        return booking

    def settle(self, booking, happened):
        """Give back what was booked and then didn't happen."""
        def keep(entries):
            out = []
            for e in entries:
                if e["id"] == booking:
                    n = min(e["n"], happened.get(e["kind"], 0))
                    if n == e["n"]:
                        out.append(e)
                    elif n:
                        out.append(dict(e, n=n))
                else:
                    out.append(e)
            return None if out == entries else out
        self.ledger.change(keep)

    def _over(self, entries, amounts, now):
        out = []
        for kind, top, period in self.limits:
            need = amounts.get(kind, 0)
            if not need:
                continue
            counted = _within(entries, kind, period, now)
            used = sum(n for _, n in counted)
            if used + need <= top:
                continue
            room_at, left = None, used
            for at, n in counted if need <= top else ():
                left -= n
                if left + need <= top:
                    room_at = at + PERIODS[period]
                    break
            out.append({"kind": kind, "limit": top, "period": period, "used": used, "need": need, "room_at": room_at})
        return out


def _within(entries, kind, period, now):
    return sorted((e["at"], e["n"]) for e in entries if e["kind"] == kind and e["at"] > now - PERIODS[period])


def explain(over, raise_it, utc=False):
    """What a person needs to know: the budget, what's used, and what they can do."""
    parts = []
    for o in over:
        text = "The budget across all agents is %s %s %s" % (
            count(o["kind"], o["limit"]), "an" if o["period"] == "hour" else "a", o["period"])
        if o["need"] > o["limit"]:
            text += ", and this needs %d." % o["need"]
        else:
            text += ". %d %s used in the last %s, and this needs %d more." % (
                o["used"], "was" if o["used"] == 1 else "were", o["period"], o["need"])
        if o["room_at"]:
            t = time.gmtime(o["room_at"] + 60) if utc else time.localtime(o["room_at"] + 60)
            text += " There's room again from %s%s." % (time.strftime("%H:%M on %d %B", t), " UTC" if utc else "")
        parts.append(text)
    return " ".join(parts) + " Untick some, or " + raise_it + "."


def line(usage):
    """Budget across agents: 3 of 20 emails in the last day."""
    if not usage:
        return None
    return "Budget across agents: " + ", ".join("%d of %s in the last %s" % (
        u["used"], count(u["kind"], u["limit"]), u["period"]) for u in usage) + "."


# one computer

class ComputerLedger:
    """What agents on this computer have really done, in Rehearse's home folder. SQLite makes each change atomic,
    also between processes."""

    def __init__(self, home, name="budgets.db"):
        self.path = os.path.join(home, name)

    def _open(self):
        c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        c.execute("CREATE TABLE IF NOT EXISTS ledger (one INTEGER PRIMARY KEY CHECK (one = 1), entries TEXT NOT NULL)")
        return c

    def read(self):
        try:
            c = self._open()
            try:
                return self._entries(c)
            finally:
                c.close()
        except (sqlite3.Error, ValueError) as e:
            raise BudgetError("the budget in %s can't be read (%s)" % (self.path, e))

    @staticmethod
    def _entries(c):
        row = c.execute("SELECT entries FROM ledger").fetchone()
        return json.loads(row[0]) if row else []

    def change(self, fn, now=None):
        try:
            c = self._open()
            try:
                c.execute("BEGIN IMMEDIATE")
                new = fn(self._entries(c))
                if new is None:
                    c.execute("ROLLBACK")
                    return
                new = _recent(new, now)
                c.execute("INSERT OR REPLACE INTO ledger VALUES (1, ?)", (json.dumps(new),))
                c.execute("COMMIT")
            finally:
                c.close()  # an unfinished change is rolled back
        except (sqlite3.Error, ValueError) as e:
            raise BudgetError("the budget in %s can't be kept (%s)" % (self.path, e))


def _recent(entries, now=None):
    now = now or time.time()
    return [e for e in entries if e["at"] > now - KEEP]


def settings_path(home):
    return os.path.join(home, "budgets.json")


def computer_limits(home):
    """The budget for every agent on this computer, set with `rehearse budget`."""
    try:
        with open(settings_path(home), "rb") as f:
            found = json.loads(f.read().decode("utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        raise BudgetError("the budget in %s can't be read (%s)" % (settings_path(home), e))
    try:
        return limits(found)
    except ValueError as e:
        raise BudgetError("the budget in %s can't be used: %s" % (settings_path(home), e))


def set_computer_limits(home, found):
    os.makedirs(home, mode=0o700, exist_ok=True)
    if found:
        text = {}
        for kind, n, period in sorted(found):
            text[kind] = (text[kind] + ", " if kind in text else "") + "%d/%s" % (n, period)
        atomic_write(settings_path(home), json.dumps(text, indent=2).encode("utf-8"))
    elif os.path.exists(settings_path(home)):
        os.unlink(settings_path(home))


def for_computer(home, own=None):
    """The budget for a session on this computer: its own --budget with a period, and the computer's. None when there is
    neither and no agent here has had one, so nothing needs counting."""
    found = sorted({tuple(x) for x in own or ()} | set(computer_limits(home)))
    ledger = ComputerLedger(home)
    return Shared(found, ledger) if found or os.path.exists(ledger.path) else None


# one repository on GitHub

class RepositoryLedger:
    """What agents have really done in a repository, kept in a git ref of its own. A push that isn't a step forward
    from what was read is refused by GitHub, which makes each change atomic between pull requests."""

    REF = "refs/rehearse/budgets"
    FILE = "budgets.json"

    def __init__(self, git, tries=12, ref=None):
        self.git, self.tries, self.REF = git, tries, ref or self.REF  # git(*args, check=True, input=None) -> CompletedProcess

    def _fetch(self):
        seen = self.git("ls-remote", "origin", self.REF).stdout.split()
        if not seen:
            return None, []
        self.git("fetch", "-q", "--depth=1", "origin", "+%s:%s" % (self.REF, self.REF))
        head = self.git("rev-parse", self.REF).stdout.strip()
        try:
            return head, json.loads(self.git("show", "%s:%s" % (head, self.FILE)).stdout)
        except ValueError:
            raise BudgetError("the repository's budget record (%s) isn't readable" % self.REF)

    def read(self):
        return self._fetch()[1]

    def change(self, fn, now=None):
        for k in range(self.tries):
            head, entries = self._fetch()
            new = fn(entries)
            if new is None:
                return
            text = "[\n" + ",\n".join(json.dumps(e, sort_keys=True) for e in _recent(new, now)) + "\n]\n"
            blob = self.git("hash-object", "-w", "--stdin", input=text).stdout.strip()
            tree = self.git("mktree", input="100644 blob %s\t%s\n" % (blob, self.FILE)).stdout.strip()
            commit = self.git("commit-tree", tree, "-m", "Rehearse: budget across agents",
                              *(["-p", head] if head else [])).stdout.strip()
            if self.git("push", "-q", "origin", "%s:%s" % (commit, self.REF), check=False).returncode == 0:
                return
            time.sleep(random.uniform(0.1, 0.4) * (k + 1))  # another approval got there first: look again
        raise BudgetError("the repository's budget record kept changing, so nothing was counted. Try again")
