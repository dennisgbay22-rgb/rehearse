"""A rehearsal: the stand-in world the agent works in, and the staged changeset the person reviews.

Reads are real. Every change is staged, and the agent sees it as done: files and database writes through a private
copy (read your own writes), actions whose results do not exist yet through references (core.py). Nothing here
touches reality; applying.py does, after review.
"""
from __future__ import annotations

import atexit
import difflib
import ipaddress
import json
import os
import platform
import re
import secrets
import socket
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import __version__, alerts, budgets, events, plans, plugins, reading, services, updates, walls
from .apis import Apis
from .applying import Applying, gits_own
from .bigfiles import BigFiles, about, from_base64, part_of
from .conditions import ConditionError, otherwise, parse as parse_condition
from .core import (APPLIED, APPLYING, Busy, DISCARDED, KINDS, MASK, MB, PENDING, ROWS_KEEP, SECRET_HEADERS, SECRET_RE,
                   SKIPPED, STAGED, UNKNOWN, WORDS, as_text, atomic_write, bad_address, bases_in, fetch, file_hash, file_title,
                   fill_email, fill_request, fill_secrets, fill_sql_text, hold, in_time, is_open, look_alikes, lookup, mask_secrets, new_token, ping_review, read_rows,
                   refs_in, rows_changed, SecretError, sha, spelled, split_ref, sql_problem, sqlite_authorizer, sqlite_ro, Store,
                   strip_password, substitute, sweep, text_in, ToolError, Turns)
from .governing import Governing
from .grace import Grace
from .keeper import Keeper
from .mcpclient import MCPClient, UpstreamError, result_value
from .outside import compare as compare_scans, scan as scan_workspace
from .phone import Phones
from .rules import RuleError
from .running import MOST_SECONDS, SECONDS, Programs, throw_away
from .schema import relax, sample, shape, validate
from .undoing import Undoing
from .whatif import WhatIf, lines as whatif_lines

ROWS_RETURN = 200        # rows shown to the agent
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
TX_RE = re.compile(r"^\s*(begin|commit|end|rollback|savepoint|release|vacuum|attach|detach)\b", re.I)
INSERT_RE = re.compile(r"\b(insert|replace)\s+(or\s+\w+\s+)?into\b", re.I)
VOLATILE_RE = re.compile(r"\b(random|randomblob|datetime|date|time|julianday|strftime|unixepoch|changes|"
                         r"last_insert_rowid|total_changes)\s*\(|\bcurrent_(timestamp|date|time)\b", re.I)
CHANGING = re.compile(r"\(*\s*(insert|update|delete|drop|alter|create|truncate|grant|revoke|replace|merge|upsert|call|exec|execute|do|"
                      r"copy|vacuum|mutation|put|post|patch)\b", re.I)
CHANGING_INSIDE = re.compile(r"\b(insert\s+into|update\s+\S+\s+set|delete\s+from|merge\s+into|(drop|alter|create|truncate)\s+(table|"
                             r"view|index|schema|database|role|user|function|trigger|sequence|type)|truncate\s+\w|select\b.*\binto\s+\w)",
                             re.I | re.S)
READ_NAME = re.compile(r"^(get|list|search|read|describe|view|find|fetch|query|show|lookup|count|inspect|retrieve)"
                       r"([_\-.]|$)", re.I)
WRITE_NAME = re.compile(r"^(delete|remove|drop|destroy|purge|erase|wipe|create|insert|update|write|send|post|publish|pay|refund|charge|transfer|cancel|revoke|deploy|merge|approve|"
                        r"kill|stop|restart|reset)([_\-.]|(?-i:(?=[A-Z]))|$)", re.I)

INSTRUCTIONS = """Rehearse stands between you and the real world. Reads are real. Changes you make (writing files, \
database writes, web requests that change something, emails, and other tools' actions) are staged: you see them as \
done, but they happen for real only after the user reviews and approves the changeset. Work through the whole task \
as usual, with Rehearse's tools rather than your own file or shell tools. When a staged action's result does not \
exist yet, you get a placeholder such as rh-k3j9xq2a. Use it exactly as given wherever you need that result \
(rh-k3j9xq2a for its main ID, rh-k3j9xq2a.FIELD for a field such as .url, rh-k3j9xq2a._status for a web request's \
HTTP status); it is replaced with the real value before anything that uses it is sent. To branch on a result you \
can't see yet, give an action a condition, such as when="rh-k3j9xq2a.total > 100": it happens only if the condition \
holds with the real values. If you staged something by mistake, take it back with rehearse_take_back. If you truly need a real result before you can go on, call rehearse_apply_now. Secrets: \
write ${secret:NAME} where a key belongs; Rehearse fills it in only for the hosts it belongs to, and you never see it. \
When you finish, tell the user to run `rehearse review` to see and approve the changes."""

CONDITION_HELP = ("Optional condition on earlier results, such as rh-k3j9xq2a.total > 100 or rh-k3j9xq2a._status == 404. "
                  "The action happens only if it holds with the real values; otherwise it is skipped. For the other "
                  "branch write else #3 (or else #3, #4 and rh-k3j9xq2a.total > 50), naming the changes it is the "
                  "alternative to. Also: exists(x), empty(x), len(x), lower(x), contains(x, \"vip\"), starts(x, \"a\"), "
                  "ends(x, \"a\"), matches(x, \"INV-*\"), days_since(x).")


def default_home():
    return os.environ.get("REHEARSE_HOME") or os.path.join(os.path.expanduser("~"), ".rehearse")


def _sqlite_path(url):
    """A SQLite database given as a URL (sqlite:///relative.db, sqlite:////absolute.db) or a plain path."""
    if not url.lower().startswith("sqlite:"):
        return url
    rest = url[7:]
    if rest.startswith("//"):
        rest = rest[2:]
    return rest[1:] if rest.startswith("/") else rest


def _looks_like_a_change(value):
    """A statement that writes: SQL that starts with a changing word, or a query with one inside, or a GraphQL mutation."""
    if not isinstance(value, str):
        return False
    if len(value) > 20000:  # too long to be sure
        return True
    text = re.sub(r"--[^\n]*|/\*.*?\*/", " ", value, flags=re.S).strip()
    if CHANGING.match(text):
        return True
    return bool(re.match(r"(select|with|explain|show|pragma|begin|start)\b", text, re.I) and CHANGING_INSIDE.search(text))


def _writes_in_sql(value):
    """The same where a server says that its tool only reads, so that somebody who searches for "update my CV" isn't held up: only a whole statement counts."""
    if not isinstance(value, str):
        return False
    text = re.sub(r"--[^\n]*|/\*.*?\*/", " ", value, flags=re.S).strip().lstrip("( \n\t")
    if CHANGING_INSIDE.match(text[:20000]) or re.match(r"(mutation\b\s*[\w({]|(call|exec|execute)\s+[\w.]+\s*[(;]|grant\s+[\w\s,]+\s+(on|to)\b)", text, re.I):
        return True
    return bool(re.match(r"(with|select|explain)\b", text, re.I) and (len(text) > 20000 or CHANGING_INSIDE.search(text)))


def workflow_run(environ=None):
    """The GitHub Actions job this runs in, or None. On a runner that keeps its files, a session belongs to the job that
    made it: another job is another task, often for another pull request."""
    env = os.environ if environ is None else environ
    return ".".join(env.get(k) or "" for k in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_JOB")) if env.get("GITHUB_RUN_ID") else None


def _same_database(url, shown):
    """Whether this URL, with its password, is the database that a session names without one."""
    try:
        return strip_password(url) == shown
    except ValueError:
        return False


def _origin(url):
    p = urllib.parse.urlsplit(url)
    return (p.scheme.lower(), (p.hostname or "").lower(), p.port)


class Session(Applying, Grace, Governing, Undoing, WhatIf, BigFiles, Programs):
    def __init__(self, home=None, workspace=None, sqlite=None, upstreams=None, upstream_env=None, budget=None,
                 read_tools=(), write_tools=(), http=True, email=True, new=False, session_dir=None, review_port=0,
                 start_review=True, log=None, secret_hosts=None, apply_now=True, watch_outside=True,
                 database=None, plugin_args=None, shared_budget=(), undo_rules=None, apis=(),
                 max_file=None, agent=None, programs=True, tests=(), websites=None, wait=0, review_key=None, kept=False, wall=None, beside=None, seal_key=None):
        self._made = {k: v for k, v in locals().items() if k not in ("self", "__class__")}  # to make another one like it (forks.py)
        self.beside = beside  # the rehearsal that this one is a fork's own copy of. Nobody hears about it until it joins that one
        self.max_file = int(max_file * MB) if max_file else self.max_file
        self.apis, self._doubted, self._shapes = Apis(apis), set(), {}
        if undo_rules:
            self.undo_web, self.undo_tools = services.read_rules(undo_rules)
        self.lock = Turns()
        self.log = log or (lambda msg: print("rehearse: " + msg, file=sys.stderr, flush=True))
        self.home = os.path.abspath(home or default_home())
        os.makedirs(os.path.join(self.home, "sessions"), mode=0o700, exist_ok=True)
        self.http, self.email = http, email
        self.tests, self.websites = [t.strip() for t in tests if t.strip()], dict(websites or {})
        self.wait, self._given = wait, {"database": database, "undo_rules": undo_rules}  # for keeper.py, which never writes them down
        self.seal_key = bytes.fromhex(seal_key) if seal_key else secrets.token_bytes(32)  # nor this: see grace.py
        self.read_tools, self.write_tools = set(read_tools), set(write_tools)
        self.upstream_env = dict(upstream_env or {})
        self.upstreams = {}
        self.upstream_tools = {}
        self.upstream_failed = {}
        self._up_lock = threading.Lock()
        self.secrets = dict(secret_hosts or {})
        self.marks = None if self.on_github else reading.Marks(os.environ, self.secrets)
        self.told = not self.on_github and bool(workflow_run())  # what waits here goes into a pull request, where others can read it
        self.wall_given = wall or ""  # another wall than Rehearse's own, as it was named: see walls.py
        self.apply_now_enabled = apply_now
        self._events = {}
        self._scan_lock = threading.Lock()
        self.protocol_version = "2025-06-18"
        if session_dir:
            self.dir = os.path.abspath(session_dir)
            if not self.on_github and beside is None:
                hold(self.dir, patience=10 if kept else 0, by=self)  # the keeper's turn comes when the first program is gone, which takes a moment
            self.store = Store(self.dir)
            self.state = self.store.load()
            if not self.on_github:  # opened later, by itself: what the agent's app asked for still holds
                self.tests, self.websites = self.tests or list(self.state.get("tests") or []), self.websites or dict(self.state.get("websites") or {})
                self.wait = self.wait or self.state.get("wait") or 0
                self.wall_given = self.wall_given or self.state.get("wall") or ""
            self._prepare_state()
            self._after_load()
        else:
            root = os.path.realpath(workspace or os.getcwd())
            if not os.path.isdir(root):
                raise SystemExit("rehearse: the workspace %s is not a directory" % root)
            db = os.path.abspath(sqlite) if sqlite else None
            if database and "://" not in database and re.search(r"\b(host|dbname|password)\s*=", database):
                raise SystemExit("rehearse: give the database as a URL, such as postgres://user@db.example.com/shop")
            if database and (database.lower().startswith("sqlite:") or "://" not in database):
                db, database = os.path.abspath(_sqlite_path(database)), None
            try:
                shown = strip_password(database) if database else None
            except ValueError as e:
                raise SystemExit("rehearse: %s" % e)
            ups = {k: list(v) for k, v in (upstreams or {}).items()}
            found = None if new else self._find_resumable(root, db, ups, shown)
            if found:
                self.dir = found
                self.store = Store(self.dir)
                self.state = self.store.load()
                self.state["budget"] = dict(budget or {})
                self.state["shared_budget"] = [list(x) for x in shared_budget]
                self.state["tests"], self.state["websites"], self.state["wait"], self.state["wall"] = self.tests, self.websites, self.wait, self.wall_given
                self._after_load()
                self.save()
                self.log("resuming the changeset in %s" % self.dir)
            else:
                while True:
                    sid = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
                    self.dir = os.path.join(self.home, "sessions", sid)
                    try:
                        os.makedirs(self.dir, mode=0o700)
                        break
                    except FileExistsError:  # another one began in this very second, and has drawn the same four letters
                        if not os.path.isdir(self.dir):
                            raise
                hold(self.dir, by=self)
                self.store = Store(self.dir)
                self.state = {"version": 1, "session": sid, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                              "workspace": root, "sqlite": db, "database": shown, "upstreams": ups,
                              "budget": dict(budget or {}), "shared_budget": [list(x) for x in shared_budget],
                              "tests": self.tests, "websites": self.websites, "wait": self.wait, "wall": self.wall_given,
                              "seq": 0, "units": {}, "tokens": {}, "reads": [],
                              "sql": {"unit": None, "shadow": False, "base": None, "pending": []}}
                if workflow_run():
                    self.state["run"] = workflow_run()
                self.save()
        if self.wall_given:
            self.wall = walls.chosen(self.wall_given, self.secrets)
        self.programs = bool(programs and self.wall.there())
        if agent:
            self.state["agent"] = agent
        self.root = self.state["workspace"]
        self.sqlite = self.state["sqlite"]
        self.database = self.state.get("database")
        self.db_backend = None
        if self.database:  # Postgres, or another one from a plugin; its password is never stored
            self.db_backend = plugins.database_factory(self.database)(self, self._database_address(database))
        self.upstream_cmds = self.state.get("upstreams") or {}
        self.state.setdefault("requests", [])
        self.plugin_args = plugin_args
        if watch_outside and not os.path.exists(os.path.join(self.dir, "manifest.json")):
            threading.Thread(target=self._scan_baseline, daemon=True, name="rehearse-scan").start()
        self.review = None
        if start_review:
            os.makedirs(self.drop, mode=0o700, exist_ok=True)
            from .review import ReviewServer
            self.review = ReviewServer(self, review_port, key=review_key, guard=plugins.review_guard(self, plugin_args), once=self.opens_once)
            self._publish()
            updates.start(self.home)  # in the background, at most once a day
        self.alerts = self.phones = None
        if start_review and not workflow_run():  # on GitHub, the step that publishes says what is waiting, with a link to it
            if self.review.guard is None:  # who has to sign in does that on a phone too, on the company's own address
                self.phones = Phones(self)
            self.alerts = alerts.start(phones=self.phones, where="%s on %s" % (os.path.basename(self.root) or self.root, platform.node()),
                                       link=getattr(plugin_args, "public_url", None), waiting=self._waiting,
                                       plan=self.tier, log=self.log, escalate=self._steps,
                                       how="%s on that computer." % (WORDS["review"][0].upper() + WORDS["review"][1:]))
        if not beside:
            plugins.started(self, plugin_args)
            events.emit("session.started", session=self.state["session"], workspace=self.root,
                        database=self.sqlite or self.database, version=__version__,
                        review=self.review.url.split("?")[0] if self.review else None)
        with self.lock:
            self._ask_database()
        if start_review:
            self.keeper = None if kept else Keeper(self)  # kept: this is what the keeper runs
            self._grace_after_load()

    # plans

    on_github = False
    opens_once = False  # whether each address of the review page works just once: see review.py

    def tier(self, wait=True):
        """The plan this runs on (free, pro, team, ...), which decides which paid features there are: see plans.py."""
        return plans.current(self.home, wait)

    # persistence

    def _prepare_state(self):
        """A hook for sessions loaded from elsewhere (a pull request) to fix up paths."""

    def save(self, sure=False):
        """sure: it's on the disk even if the power fails a moment later."""
        self.store.save(self.state, sure)

    def _database_address(self, given):
        """The database's URL as it was given, with its password. The session's own has none."""
        for url in (given, os.environ.get("REHEARSE_DATABASE")):
            if url and _same_database(url, self.database):
                return url
        return self.database

    def _find_resumable(self, root, db, ups, database=None):
        sessions = os.path.join(self.home, "sessions")
        for sid in sorted(os.listdir(sessions), reverse=True):
            path = os.path.join(sessions, sid, "state.json")
            try:
                with open(path, "rb") as f:
                    st = json.loads(f.read().decode("utf-8"))
            except (OSError, ValueError):
                continue
            if (st.get("workspace"), st.get("sqlite"), st.get("upstreams") or {}, st.get("database")) != (
                    root, db, ups, database) or st.get("run") != workflow_run():
                continue
            if not any(u["status"] in PENDING + (APPLYING,) for u in st.get("units", {}).values()):
                return None
            if ping_review(os.path.join(sessions, sid)):  # another Rehearse is serving it right now
                return None
            try:
                hold(os.path.join(sessions, sid), by=self)
            except Busy:  # or it has it open, and is too busy to answer
                return None
            return os.path.join(sessions, sid)
        return None

    def _after_load(self):
        """A crash while applying leaves a change marked 'applying': find out what happened, or say we don't know."""
        self._read_before()
        changed = False
        for u in self.state["units"].values():
            if u["status"] != APPLYING:
                continue
            changed = True
            if u["kind"] == "file":
                path = os.path.join(self.state["workspace"], u["payload"]["path"])
                sweep(os.path.dirname(path))
                current = file_hash(path)
                if current == u["payload"].get("applying_hash"):
                    u["status"] = APPLIED
                    u["result"] = {"path": u["payload"]["path"], "sha256": current}
                    continue
                if current == u["payload"]["base"]:
                    u["status"] = STAGED
                    continue
            u["status"] = UNKNOWN
            u["error"] = ("Rehearse stopped while applying this, so it may or may not have happened. "
                          "Check, then retry it or discard it.")
        if changed:
            self.save()

    def _publish(self):
        host = self.review.httpd.server_address[0]
        host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
        info = {"session": self.state["session"], "dir": self.dir, "url": self.review.url, "port": self.review.port,
                "key": self.review.hello, "pid": os.getpid(), "workspace": self.state["workspace"],
                "ping": "%s://%s:%d" % (self.review.scheme, ("[%s]" % host) if ":" in host else host,
                                        self.review.port)}
        data = json.dumps(info, indent=1).encode("utf-8")
        atomic_write(os.path.join(self.dir, "server.json"), data)
        current = os.path.join(self.home, "current.json")
        atomic_write(current, data)

        def cleanup():
            try:
                with open(current, "rb") as f:
                    if json.loads(f.read()).get("pid") == os.getpid():
                        os.unlink(current)
            except (OSError, ValueError):
                pass
            try:
                os.unlink(os.path.join(self.dir, "server.json"))
            except OSError:
                pass

        atexit.register(cleanup)
        if self.programs:
            atexit.register(self.clear_stage)
            threading.Thread(target=self._clear_old_stages, daemon=True, name="rehearse-clear").start()
        self.log("review the changes with `rehearse review`, or open %s" % self.review.url)

    def _clear_old_stages(self):
        """A copy of the workspace that a rehearsal left behind when it was killed takes up room for nothing."""
        for name in os.listdir(os.path.join(self.home, "sessions")):
            folder = os.path.join(self.home, "sessions", name)
            left = [x for x in (os.path.join(folder, "stage"), os.path.join(folder, "inside")) if os.path.isdir(x)]
            if folder != self.dir and left and not is_open(folder):
                for x in left:
                    throw_away(x)

    # units

    @property
    def units(self):
        return self.state["units"]

    def _new_unit(self, kind, title, payload, token=False):
        self.state["seq"] += 1
        n = self.state["seq"]
        now = time.time()
        u = {"id": "u%d" % n, "n": n, "kind": kind, "title": title, "status": STAGED, "payload": payload,
             "token": new_token() if token else None, "result": None, "error": None, "created": now, "updated": now}
        self.units[u["id"]] = u
        if u["token"]:
            self.state["tokens"][u["token"]] = u["id"]
        return u

    def unit_refs(self, u):
        """The base references a change's own content uses."""
        k, p = u["kind"], u["payload"]
        if k == "file":
            return bases_in(self.store.blob(p["final_blob"])) if p.get("final_blob") and not p.get("raw") else set()
        if k == "db":
            return bases_in([[s["sql"], s.get("params")] for s in p["statements"]])
        return bases_in(p)

    def deps(self, u):
        """The changes whose results this one uses."""
        out = set()
        for base in self.unit_refs(u):
            uid = self.state["tokens"].get(base)
            if uid and uid != u["id"]:
                out.add(uid)
        after, seen = list(u.get("after") or []), {u["id"]}
        while after:  # a file moved twice: its old place goes only once the last new one is there
            i = after.pop()
            if i in seen or i not in self.units:
                continue
            seen.add(i)
            if self.units[i]["status"] == DISCARDED:
                after += self.units[i].get("after") or []
            else:
                out.add(i)
        return sorted(out, key=lambda i: self.units[i]["n"])

    def _usage(self):
        """How many changes of each kind are waiting for review."""
        return self._amounts([i for i, u in self.units.items() if u["status"] in PENDING + (APPLYING,)])

    def _amounts(self, ids):
        """How many changes of each kind these are; each statement of a database change counts."""
        out = {}
        for u in (self.units[i] for i in ids):
            n = sum(1 for s in u["payload"]["statements"] if s["kind"] == "write") if u["kind"] == "db" else 1
            out[KINDS[u["kind"]]] = out.get(KINDS[u["kind"]], 0) + n
        return out

    raise_budget = ("raise the budget (rehearse budget email=N/day, or --budget in the agent's settings)",)

    def _budget_across(self):
        """The budget every agent on this computer shares, or None. A pull request has its repository's instead."""
        return budgets.for_computer(self.home, self.state.get("shared_budget"))

    def _across_line(self):
        try:
            shared = self._budget_across()
            return budgets.line(shared.usage()) if shared else None
        except budgets.BudgetError as e:
            return "Nothing can be applied until this is fixed: %s." % e

    def _charge(self, cls):
        limit = self.state["budget"].get(cls)
        if limit is None:
            return
        used = self._usage().get(cls, 0)
        if used >= limit:
            raise ToolError("Budget reached: %d of %d %s changes are already waiting for review. The user can "
                            "review and apply them, or allow more." % (used, limit, cls))

    # references in what the agent sends

    @staticmethod
    def lookup_unit(u, path, base=None):
        """A field of a change's real result. _status is a web request's HTTP status. A change can give some of its
        parts references of their own (a database's statements with RETURNING): their results are under by_token."""
        if path == ["_status"]:
            return u.get("http_status") is not None, u.get("http_status")
        result = u["result"]
        if base and base != u.get("token") and isinstance(result, dict) and base in (result.get("by_token") or {}):
            result = result["by_token"][base]
        return lookup(result, path)

    def resolver(self):
        """Resolve references from changes that are already applied."""
        def resolve(ref):
            base, path = split_ref(ref)
            uid = self.state["tokens"].get(base)
            if not uid or self.units[uid]["status"] != APPLIED:
                return False, None
            return self.lookup_unit(self.units[uid], path, base)
        return resolve

    def in_files(self, resolve):
        """The same for a file: what only looks like a reference there is a name of the file's own, such as rh-python36, and stays."""
        return lambda ref: resolve(ref) if split_ref(ref)[0] in self.state["tokens"] else (True, ref)

    def look_alikes(self, u):
        """What looks like a reference in a file's new text and is none, unless it stood there before."""
        p = u["payload"]
        if u["kind"] != "file" or p.get("raw") or not p.get("final_blob"):
            return []
        found = look_alikes(self.store.blob(p["final_blob"]), self.state["tokens"])
        before = self.store.blob(p["base_blob"]) if found and p.get("base_blob") else ""
        return [b for b in found if b not in before]

    def _check_refs(self, value, file=False):
        """Check the references in the agent's input; references to applied changes with no such field are errors."""
        for r in refs_in(value):
            base, path = split_ref(r)
            uid = self.state["tokens"].get(base)
            if uid is None and file:
                continue
            if uid is None:
                raise ToolError("%s is not a reference from this rehearsal. Use references exactly as given. If it is the name of something "
                                "else, write it another way here, because only files can hold it." % r)
            u = self.units[uid]
            if u["status"] == DISCARDED:
                raise ToolError("%s refers to change #%d, which %s, so it will never have a real "
                                "value." % (r, u["n"], "you took back" if u.get("taken_back") else "the user discarded"))
            if u["status"] == SKIPPED:
                raise ToolError("%s refers to change #%d, which was skipped because its condition did not hold."
                                % (r, u["n"]))
            if u.get("undone"):
                raise ToolError("%s refers to change #%d, which the user has undone, so its result no longer exists. Do that "
                                "step again if it is still needed." % (r, u["n"]))
            if u["status"] == APPLIED and not self.lookup_unit(u, path, base)[0]:
                raise ToolError("%s: change #%d is done, but its result has no field %s. Its result: %s"
                                % (r, u["n"], ".".join(path) or "that can stand for it",
                                   json.dumps(u["result"], ensure_ascii=False)[:600]))
            doubt = self.doubt(r)
            if doubt and r not in self.state.setdefault("doubted", {}):
                self.state["doubted"][r] = doubt  # descriptions can be incomplete, so asking twice is enough
                raise ToolError("%s. Use one of those. If you are sure that %s exists, make the same call again." % (doubt, r))

    def _fill(self, value, escape=None, file=False):
        self._check_refs(value, file)
        return substitute(value, self.in_files(self.resolver()) if file else self.resolver(), escape)[0]

    def _fill_sql(self, sql, postgres=False):
        self._check_refs(sql)
        try:
            return fill_sql_text(sql, self.resolver(), postgres)[0]
        except ValueError as e:
            raise ToolError("SQL error: %s" % e)

    def _pending_bases(self, value):
        return sorted({split_ref(r)[0] for r in refs_in(value)})

    def _described(self, u, form):
        """Remember which fields the change's answer is described as having. Returns their names, for the agent."""
        if isinstance(form, list) or isinstance(form, dict) and form:
            self._shapes[u["id"]] = form  # not saved: some answers have a very long description
        return sorted(k for k in form if k != "*")[:60] if isinstance(form, dict) else None

    def doubts(self, u, keys=True):
        """What the person should look at closely: a key goes where it doesn't belong, or the agent insisted although a description says
        otherwise."""
        said, used = self.state.get("doubted") or {}, self._refs_of(u)
        strange = self.look_alikes(u) if {split_ref(r)[0] for r in used} - set(self.state["tokens"]) else []
        return (self._leaks(u["kind"], u["payload"], u.get("marks")) if keys else []) + (u.get("doubts") or []) + [said[r] for r in sorted(used) if r in said] + [
            "%s looks like a placeholder, but nothing here fills it in, so it stays in the file as it is" % b for b in strange]

    def doubt(self, ref):
        """Why this placeholder may have no value: its change's answer is described, without this field. Or None."""
        base, path = split_ref(ref)
        u = self.units.get(self.state["tokens"].get(base) or "")
        form = self._shapes.get(u["id"]) if u is not None else None
        if form is None or u["status"] not in PENDING or path == ["_status"]:
            return None
        cur = form
        for part in path:  # nothing is said below a "*"
            if isinstance(cur, dict) and "*" in cur and part not in cur or cur == "any":
                return None
            cur = cur.get(part) if isinstance(cur, dict) else cur[0] if isinstance(cur, list) and part.isdigit() else None
        if lookup(sample(form), ["0" if p.isdigit() else p for p in path])[0]:
            return None
        names = sorted(k for k in form if k != "*") if isinstance(form, dict) else ["a list: .0.FIELD for its first item"]
        return "#%d's answer is described without %s. It has: %s" % (
            u["n"], "." + ".".join(path) if path else "a main ID", ", ".join(names[:40]))

    def _staged_text(self, u, fields=None):
        t = u["token"]
        lines = ["Staged as change #%d. Its result will be %s." % (u["n"], t),
                 "The result does not exist yet. Use %s wherever you need it: %s stands for its main ID, and "
                 "%s.FIELD for a field of its result (for example %s.id or %s.url). The real values are filled in "
                 "before anything that uses them is sent." % (t, t, t, t, t)]
        if fields:
            lines.append("Fields it returns: " + ", ".join("%s.%s" % (t, f) for f in fields))
        lines.append("What it does when approved: %s" % u["title"])
        return "\n".join(lines)

    def _stage_answer(self, bases):
        lines = []
        for b in bases:
            u = self.units[self.state["tokens"][b]]
            lines.append("%s stands for the result of change #%d (%s). That change is staged and has not happened "
                         "yet, so it cannot be looked up for real." % (b, u["n"], u["title"]))
            if u["kind"] in ("web", "tool", "email"):
                lines.append("What will be sent: " + json.dumps(self._detail(u), ensure_ascii=False)[:2000])
        lines.append("Keep using the reference; it becomes the real value when the change is applied.")
        return "\n".join(lines)

    def _record_read(self, r):
        reads = self.state["reads"]
        if r["source"] == "file":
            r["key"] = "file:" + r["path"]
        else:
            r["key"] = r["source"] + ":" + sha(json.dumps({k: v for k, v in r.items() if k in (
                "server", "method", "url", "headers", "body", "tool", "args", "sql", "params")}, sort_keys=True,
                default=str))[:16]
        if r["source"] == "file" and any(x["key"] == r["key"] for x in reads):
            return  # the first read is what the agent's view rests on
        if r["source"] != "file" and self._told_keys([r.get(k) for k in ("url", "headers", "body", "args", "sql", "params")]):
            r["private"] = True
        if "value" in r:  # kept beside the state, so the state file stays small
            r["value_blob"] = self.store.put_blob(json.dumps(r.pop("value"), ensure_ascii=False, default=str))
        reads[:] = [x for x in reads if x["key"] != r["key"]]
        reads.append(r)
        if len(reads) > 500:
            del reads[:len(reads) - 500]

    # the MCP side

    def initialize(self, params):
        pv = params.get("protocolVersion") or self.protocol_version
        self.protocol_version = pv
        if self.upstream_cmds:  # start them in the background, so this answer is not held up
            threading.Thread(target=self._ensure_upstreams, daemon=True, name="rehearse-upstreams").start()
        return {"protocolVersion": pv, "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "rehearse", "version": __version__}, "instructions": INSTRUCTIONS}

    def _ensure_upstreams(self, names=None):
        """Start the servers Rehearse stands in front of, and start again any that stopped."""
        with self._up_lock:
            return self._start_upstreams(names)

    def _start_upstreams(self, names):
        builtin = {t["name"] for t in self.builtin_specs()}
        started = False
        for name, cmd in self.upstream_cmds.items():
            if names is not None and name not in names:
                continue
            if name in self.upstreams:
                if self.upstreams[name].proc.poll() is None:
                    continue
                self.log("%s stopped; starting it again" % name)
                del self.upstreams[name]
            failed = self.upstream_failed.get(name)
            if failed and time.time() - failed[0] < 30:
                continue  # it failed moments ago: don't hold every call up trying again
            try:
                up = MCPClient(cmd, env=self._env_for(name), roots=[self.root])
                up.start(self.protocol_version, timeout=60)
            except (UpstreamError, OSError) as e:
                self.upstream_failed[name] = (time.time(), str(e))
                self.log("could not start %s (%s): %s" % (name, " ".join(cmd), e))
                continue
            self.upstream_failed.pop(name, None)
            self.upstreams[name] = up
            started = True
        if started:
            self.upstream_tools = {}
            for name, up in self.upstreams.items():
                for t in up.tools:
                    exposed = t["name"]
                    if exposed in builtin or exposed in self.upstream_tools:
                        exposed = re.sub(r"[^A-Za-z0-9_\-]", "_", "%s_%s" % (name, t["name"]))[:64]
                    spec = {k: v for k, v in t.items() if k != "outputSchema"}
                    spec["name"] = exposed
                    original = t.get("inputSchema") or {"type": "object", "properties": {}}
                    entry = {"server": name, "spec": spec, "upstream_name": t["name"], "schema": original,
                             "output": shape(t.get("outputSchema")), "said": t}
                    relaxed = relax(original)
                    if not self._is_read_tool(entry):
                        relaxed = dict(relaxed, properties=dict(relaxed.get("properties") or {},
                                                                rehearse_when={"type": "string",
                                                                               "description": CONDITION_HELP}))
                    spec["inputSchema"] = relaxed
                    self.upstream_tools[exposed] = entry
            plugins.filter_tools(self.home, self.upstream_tools, self.log)
        return self.upstreams

    not_for_others = ()  # more settings that aren't handed on

    def _env_for(self, name):
        """What another server is started with: this process's environment, without the secrets that belong to a host and
        without Rehearse's own settings, some of which are passwords. A server that needs one gets it in its own env."""
        keep = {n.upper() for n in list(self.secrets) + list(self.not_for_others) + (["PGPASSWORD"] if self.database else [])}
        env = {k: v for k, v in os.environ.items() if k.upper() not in keep and not k.upper().startswith("REHEARSE_")}
        env.update({k: str(v) for k, v in (self.upstream_env.get(name) or {}).items()})
        return env

    def ask(self, server, tool, args, **more):
        """Another server's answer, with the secrets it may hold hidden."""
        try:
            return self._hidden(self.upstream(server).call(tool, args, **more))
        except UpstreamError as e:
            raise UpstreamError(mask_secrets(str(e), self.secrets))

    def _hidden(self, value):
        if not self.secrets:
            return value
        if isinstance(value, dict):
            return {k: self._hidden(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._hidden(v) for v in value]
        return mask_secrets(value, self.secrets)

    def upstream(self, name):
        self._ensure_upstreams([name])
        if name not in self.upstreams:
            why = self.upstream_failed.get(name, (0, "unknown reason"))[1]
            raise UpstreamError("the server %s could not be started: %s" % (name, why))
        return self.upstreams[name]

    def _is_read_tool(self, entry, args=None):
        """Whether a tool only reads: as the user says, else as its server says, else by its name, unless this call looks
        like a change (a tool called "query" may take an UPDATE)."""
        names = {entry["upstream_name"], entry["spec"]["name"], "%s.%s" % (entry["server"], entry["upstream_name"])}
        if names & self.write_tools:
            return False
        if names & self.read_tools:
            return True
        ann = entry["spec"].get("annotations") or {}
        if ann.get("readOnlyHint") is True:  # it says so. Where its own name or this call says something else, a person looks at it
            return not WRITE_NAME.match(entry["upstream_name"]) and not any(map(_writes_in_sql, (args or {}).values()))
        if ann.get("readOnlyHint") is False or ann.get("destructiveHint") is True:
            return False
        return bool(READ_NAME.match(entry["upstream_name"])) and not any(map(_looks_like_a_change, (args or {}).values()))

    def builtin_specs(self):
        def tool(name, desc, props, required=(), read=False):
            spec = {"name": name, "description": desc,
                    "inputSchema": {"type": "object", "properties": props, "required": list(required)}}
            if read:
                spec["annotations"] = {"readOnlyHint": True}
            return spec

        s = {"type": "string"}
        specs = [
            tool("read_file", "Read a file in the workspace, or look at a picture. You see your own staged changes.",
                 {"path": s, "first_line": {"type": "integer", "description": "For part of a long text."},
                  "lines": {"type": "integer", "description": "How many lines (200 if you give only first_line)."}}, ["path"], read=True),
            tool("write_file", "Create or overwrite a file in the workspace (staged until the user approves).",
                 {"path": s, "content": s, "encoding": {"type": "string", "enum": ["base64"], "description":
                                                        "For content that isn't text."}}, ["path", "content"]),
            tool("copy_file", "Copy a file of any kind and size (staged). To bring in a file that you made with your own "
                 "tools, save it in %s and give its full path as source." % self.drop,
                 {"source": s, "path": s}, ["source", "path"]),
            tool("move_file", "Move or rename a file of any kind and size (staged).", {"source": s, "path": s}, ["source", "path"]),
            tool("edit_file", "Replace one exact occurrence of old_text with new_text in a file (staged).",
                 {"path": s, "old_text": s, "new_text": s}, ["path", "old_text", "new_text"]),
            tool("list_directory", "List a directory in the workspace, including your staged changes.",
                 {"path": s}, read=True),
            tool("delete_file", "Delete a file in the workspace (staged).", {"path": s}, ["path"]),
        ]
        if self.db_backend is not None:
            specs.append(tool("sql", self.db_backend.tool_description(),
                              {"sql": s, "params": {"type": "array", "items": {}}}, ["sql"]))
        elif self.sqlite:
            specs.append(tool("sql", "Run one SQL statement on the SQLite database. Reads are real; writes are "
                                     "staged, you see their effect, and they are applied together as one "
                                     "transaction when the user approves. Pass values, including references, in "
                                     "params rather than inside the SQL text.",
                              {"sql": s, "params": {"type": "array", "items": {}}}, ["sql"]))
        if self.http:
            desc = ("Make an HTTP request. GET, HEAD and OPTIONS are real; POST, PUT, PATCH and DELETE are staged "
                    "until the user approves.")
            if self.secrets:
                desc += (" Secrets: write ${secret:NAME} in a header, the URL or the body; Rehearse fills it in only "
                         "for its hosts, and you never see the value. Available: " + "; ".join(
                             "${secret:%s} for %s" % (n, ", ".join(h)) for n, h in sorted(self.secrets.items())) + ".")
            specs.append(tool("http_request", desc,
                              {"method": s, "url": s, "headers": {"type": "object"}, "body": {},
                               "when": {"type": "string", "description": CONDITION_HELP},
                               "undo": {"type": "string", "description": "How to take this back if the user asks "
                                        "later: a method and path on the same site, with {fields} of this "
                                        "request's answer, such as DELETE /tickets/{id}. Give it whenever the "
                                        "service has a way."},
                               "undo_body": {"description": "The body the undo request needs, if any."},
                               "accept_status": {"type": "array", "items": {"type": "integer"},
                                                 "description": "HTTP statuses of 400 and above that still count "
                                                                "as done, such as [404, 409]."}}, ["url"]))
        if self.email:
            specs.append(tool("send_email", "Send an email (staged until the user approves).",
                              {"to": {"type": ["string", "array"]}, "subject": s, "body": s,
                               "cc": {"type": ["string", "array"]}, "bcc": {"type": ["string", "array"]},
                               "when": {"type": "string", "description": CONDITION_HELP}},
                              ["to", "subject", "body"]))
        specs.append(tool("rehearse_status", "Summarise the changes staged so far, or see what would happen with "
                          "pretend results, to check your conditions.",
                          {"assume": {"type": "object", "description": "Pretend results by change number, such as "
                                      "{\"1\": {\"total\": 50, \"_status\": 201}}."}}, read=True))
        specs.append(tool("rehearse_take_back", "Take back changes that you staged by mistake, such as an email to a wrong address. They won't happen. The user "
                          "sees that you took them back, and why. What has happened, or what the user has approved, can't be taken back here.",
                          {"changes": {"type": "array", "items": {"type": "integer"}, "description": "The change numbers, such as [3]."},
                           "why": {"type": "string", "description": "What was wrong, in a few words, for the user."}}, ["changes", "why"]))
        if self.programs:
            specs.append(tool("run_program", "Run a program, a build or the tests with a shell command. It runs in a copy of the workspace that has your staged "
                              "changes in it, behind a wall: %s, and nothing outside the copy can be changed. You get what it printed and its exit code. "
                              "Files that it changes are staged like your own changes; what git ignores isn't kept. Everything it starts ends with it, so "
                              "start a server and use it in one command. It waits up to about 45 seconds; call it again with the same command to go on waiting." % (
                                  "no internet except https to " + ", ".join(sorted(self.websites)) if self.websites else "no internet"),
                              {"command": s, "folder": {"type": "string", "description": "Where to run it: a folder in the workspace."},
                               "seconds": {"type": "integer", "description": "How long it may take: %d if you don't say, at most %d." % (SECONDS, MOST_SECONDS)},
                               "stop": {"type": "boolean", "description": "End the program that is still running."}}))
        if self.apply_now_enabled:
            specs.append(tool("rehearse_apply_now",
                              "Ask the user to apply some staged changes now, because you need their real results "
                              "before you can go on. Use it only when a condition (when=...) can't express what "
                              "you need. It waits up to about 45 seconds for the user's answer; call it again with "
                              "the same changes to keep waiting.",
                              {"changes": {"type": "array", "items": {"type": "integer"},
                                           "description": "The change numbers, such as [3]."},
                               "reason": {"type": "string", "description": "Why you need them now, for the user."}},
                              ["changes", "reason"]))
        return specs

    def tool_specs(self):
        self._ensure_upstreams()
        return self.builtin_specs() + [e["spec"] for e in self.upstream_tools.values()]

    def call(self, name, args):
        if name == "rehearse_apply_now" and self.apply_now_enabled:
            try:
                return {"content": [{"type": "text", "text": self._apply_now(args or {})}]}
            except ToolError as e:
                return {"content": [{"type": "text", "text": str(e)}], "isError": True}
        if name == "run_program" and self.programs:  # it takes its time, and the person's page has to go on working
            try:
                self._program_first(args or {})
            except ToolError as e:
                return {"content": [{"type": "text", "text": str(e)}], "isError": True}
        self.lock.let_others_first()
        with self.lock:
            before = {u["id"]: u["updated"] for u in self.units.values()}
            told = []
            try:
                governance = self._calling()
                if name in {t["name"] for t in self.builtin_specs()}:
                    out = getattr(self, "tool_" + name)(**(args or {}))
                else:
                    self._ensure_upstreams()
                    if name not in self.upstream_tools:
                        raise ToolError("unknown tool: %s" % name)
                    out = self._proxy(name, args or {})
                self._still_as_approved()
                told = self._staged(before, governance)
            except RuleError as e:  # rules that can't be read must never pass for no rules
                return {"content": [{"type": "text", "text": "Rehearse's rules can't be used, so nothing goes on until the user "
                                                             "has fixed them: %s" % e}], "isError": True}
            except TypeError as e:
                return {"content": [{"type": "text", "text": "bad arguments for %s: %s" % (name, e)}], "isError": True}
            except (ToolError, UpstreamError) as e:
                return {"content": [{"type": "text", "text": str(e)}], "isError": True}
            if events.listening() and not self.beside:
                self._notice_staged(before, name)
            if isinstance(out, str):
                return {"content": [{"type": "text", "text": "\n".join(told) or out}]}
            return dict(out, content=list(out.get("content") or []) + [{"type": "text", "text": x} for x in told]) if told else out

    def _waiting(self):
        with self.lock:
            approved = self.waiting_to_happen()
            return [self.notice_change(u) for u in sorted(self.units.values(), key=lambda x: x["n"])
                    if u["status"] in PENDING and u["id"] not in approved]

    def _notice_staged(self, before, tool):
        for u in sorted(self.units.values(), key=lambda x: x["n"]):
            if u["status"] not in PENDING:
                continue
            if u["id"] not in before:
                event = "change.staged"
            elif u["updated"] != before[u["id"]]:
                event = "change.updated"
            else:
                continue
            events.emit(event, session=self.state["session"], change=self.notice_change(u), tool=tool,
                        actor=events.AGENT)

    def notice_change(self, u):
        """What a notice says about a change: what the review page's list shows, without details."""
        return {"n": u["n"], "kind": u["kind"], "title": self._title(u), "status": u["status"]}

    # files

    def _a_path(self, path):
        """A path as it was given, before anything looks where it leads."""
        p = path.strip()
        if p.startswith("file://"):
            p = urllib.parse.unquote(p[7:])
        if "\0" in p:
            raise ToolError("no path has a character like that in it")
        if os.name == "nt" and re.match(r"[\\/]{2}", p) and not os.path.normcase(p).startswith(os.path.normcase(self.root)):
            raise ToolError("%s is outside the workspace (%s)" % (path, self.root))  # Windows would sign in to that other computer as this person, only to look
        return p

    def _rel(self, path, allow_root=False):
        if not isinstance(path, str) or not path.strip():
            raise ToolError("give a path")
        if bases_in(path) & set(self.state["tokens"]):
            raise ToolError("a file path cannot contain a reference; choose a fixed name")
        p = self._a_path(path)
        real, top = spelled(os.path.realpath(p if os.path.isabs(p) else os.path.join(self.root, p))), self._on_disk()[0]
        nr, root = os.path.normcase(real), os.path.normcase(top)
        if nr != root and not nr.startswith(root.rstrip(os.sep) + os.sep):
            raise ToolError("%s is outside the workspace (%s)" % (path, self.root))
        if self._is_ours(real):
            raise ToolError("%s belongs to Rehearse itself" % path)
        rel = os.path.relpath(real, top).replace(os.sep, "/")
        if rel == ".":
            if allow_root:
                return "."
            raise ToolError("give a file path, not the workspace itself")
        return rel

    def _on_disk(self):
        """The workspace and Rehearse's own folder, as the disk spells them."""
        now = (self.root, self.home)
        if self.__dict__.get("_spelled", (None,))[0] != now:
            self._spelled = (now, tuple(spelled(os.path.realpath(p)) for p in now))
        return self._spelled[1]

    def _is_ours(self, real):
        """Rehearse's own folder (its changesets and the review page's key) is never part of the workspace."""
        top, home = self._on_disk()
        if real.startswith(self.root.rstrip(os.sep) + os.sep):
            real = os.path.join(top, real[len(self.root.rstrip(os.sep)) + 1:])
        home, nr = os.path.normcase(home), os.path.normcase(real)
        return nr == home or nr.startswith(home.rstrip(os.sep) + os.sep)

    def _readable(self, rel):
        name = os.path.basename(rel).lower()
        if name == ".git-credentials" or gits_own(rel) and re.match(r"config|credential", name):
            raise ToolError("%s can hold the password to the repository, so it isn't read" % rel)
        no = self._not_readable(rel) if os.path.lexists(os.path.join(self.root, rel)) else None
        if no:
            events.emit("reading.refused", session=self.state["session"], reason=no)
            raise ToolError(no)

    def _staged_file(self, rel):
        found = [u for u in self.units.values() if u["kind"] == "file" and u["payload"]["path"] == rel
                 and u["status"] in PENDING]
        return max(found, key=lambda u: u["n"]) if found else None

    def _file_view(self, rel):
        """(where the file's content is, as this rehearsal has it, or None if there is no such file; its text, or None if
        it isn't a small text)."""
        u = self._staged_file(rel)
        if u:
            fb = u["payload"]["final_blob"]
            return (self.store.path(fb), None if u["payload"].get("raw") else self.store.blob(fb)) if fb else (None, None)
        self._readable(rel)
        path = os.path.join(self.root, rel)
        if os.path.isdir(path):
            raise ToolError("%s is a directory" % rel)
        return (path, text_in(path)) if os.path.isfile(path) else (None, None)

    def _file_unit(self, rel):
        u = self._staged_file(rel)
        if u:
            return u
        if rel.split("/")[0].lower() == ".rehearse":  # a repository's changesets and receipts
            raise ToolError("%s belongs to Rehearse itself, so it can be read but not changed" % rel)
        if gits_own(rel):
            raise ToolError("%s belongs to Git itself, so it can't be changed here" % rel)
        path, text = self._file_view(rel)
        self._charge("files")
        blob = self.store.put_blob(text) if text is not None else None
        payload = {"path": rel, "base": blob or (file_hash(path) if path else None), "final_blob": None, "writes": 0, "base_blob": blob}
        if path and text is None:  # only its fingerprint is kept, until it is replaced
            payload["was"] = about(path, rel)
        return self._new_unit("file", rel, payload)

    def _set_final(self, u, content):
        p = u["payload"]
        for k in ("raw", "now", "hunks", "from", "by"):
            p.pop(k, None)
        p["final_blob"] = self.store.put_blob(content) if content is not None else None
        return self._settled(u)

    def _settled(self, u):
        """Whether the change still changes anything. If not, there is nothing to stage."""
        p = u["payload"]
        p["writes"] += 1
        u["updated"] = time.time()
        if p["final_blob"]:  # it has a content of its own again, so it no longer waits for a new place
            u.pop("after", None)
            p.pop("to", None)
        same = p["final_blob"] == p["base"]
        if same:
            u["status"] = DISCARDED
        self.save()
        return not same

    def tool_read_file(self, path, first_line=None, lines=None):
        rel = self._rel(path)
        staged = self._staged_file(rel)
        at, text = self._file_view(rel)
        if at is None:
            raise ToolError("%s does not exist (you deleted it in this rehearsal)" % rel if staged else "%s: no such file" % rel)
        if not staged:
            blob = self.store.put_blob(text) if text is not None else None
            self._record_read({"source": "file", "path": rel, "hash": blob or file_hash(at), "blob": blob})
            self.save()
        out = self._read_big(rel, at, first_line, lines) if text is None else part_of(text.splitlines(True), rel, about(at, rel), first_line, lines) if (
            first_line or lines) else text
        self.saw(["files:" + rel], out if isinstance(out, str) else "", "files:" + rel)
        return out

    def tool_write_file(self, path, content, encoding=None):
        rel = self._rel(path)
        if not isinstance(content, str):
            raise ToolError("content must be text")
        if encoding == "base64":
            data = from_base64(content)
            if data is None:
                raise ToolError("content isn't base64")
            u, changes = self._write_bytes(rel, data)
            return "Wrote %s (%s). Staged as change #%d." % (rel, u["payload"].get("now") or "text", u["n"]) if changes else (
                "%s already has exactly this content, so nothing is staged for it." % rel)
        if encoding not in (None, "", "utf-8", "text"):
            raise ToolError("encoding is base64, or nothing for text")
        content = self._fill(content, file=True)
        u = self._file_unit(rel)
        if self._set_final(u, content):
            return "Wrote %s (%d characters). Staged as change #%d.%s" % (rel, len(content), u["n"], self._none_of_ours(u))
        return "Wrote %s; it is now the same as the real file, so nothing is staged for it." % rel

    def _none_of_ours(self, u):
        """What the agent should know about names in its file that look like references."""
        return "".join(" %s in it is not a reference from this rehearsal, so it stays there as it is." % b for b in self.look_alikes(u))

    def tool_edit_file(self, path, old_text, new_text):
        rel = self._rel(path)
        at, text = self._file_view(rel)
        if at is None:
            raise ToolError("%s: no such file" % rel)
        if not old_text:
            raise ToolError("old_text is empty")
        if text is None:
            u, changes = self._edit_big(rel, at, old_text, new_text)
            return "Edited %s. Staged as change #%d." % (rel, u["n"]) if changes else (
                "Edited %s; it is now the same as the real file, so nothing is staged for it." % rel)
        count = text.count(old_text)
        if count == 0:
            raise ToolError("old_text was not found in %s" % rel)
        if count > 1:
            raise ToolError("old_text appears %d times in %s; include more of the surrounding text" % (count, rel))
        new_text = self._fill(new_text, file=True)
        u = self._file_unit(rel)
        if self._set_final(u, text.replace(old_text, new_text, 1)):
            return "Edited %s. Staged as change #%d.%s" % (rel, u["n"], self._none_of_ours(u))
        return "Edited %s; it is now the same as the real file, so nothing is staged for it." % rel

    def tool_delete_file(self, path):
        rel = self._rel(path)
        if self._file_view(rel)[0] is None:
            raise ToolError("%s: no such file" % rel)
        u = self._file_unit(rel)
        if self._set_final(u, None):
            return "Deleted %s. Staged as change #%d." % (rel, u["n"])
        return "Deleted %s; it never existed for real, so nothing is staged for it." % rel

    def tool_list_directory(self, path="."):
        rel = self._rel(path, allow_root=True)
        real_dir = self.root if rel == "." else os.path.join(self.root, rel)
        entries = {}
        if os.path.isdir(real_dir):
            for name in os.listdir(real_dir):
                if self._is_ours(os.path.realpath(os.path.join(real_dir, name))):
                    continue
                entries[name] = os.path.isdir(os.path.join(real_dir, name))
        elif os.path.exists(real_dir):
            raise ToolError("%s is not a directory" % rel)
        prefix = "" if rel == "." else rel + "/"
        seen = False
        for u in sorted((u for u in self.units.values() if u["kind"] == "file" and u["status"] in PENDING),
                        key=lambda u: u["n"]):
            p = u["payload"]["path"]
            if not p.startswith(prefix):
                continue
            first, sep, _ = p[len(prefix):].partition("/")
            if sep:
                if u["payload"]["final_blob"]:
                    entries[first] = True
                    seen = True
            elif u["payload"]["final_blob"]:
                entries[first] = False
                seen = True
            else:
                entries.pop(first, None)
        if not os.path.isdir(real_dir) and not seen:
            raise ToolError("%s: no such directory" % rel)
        return "\n".join(sorted(n + ("/" if d else "") for n, d in entries.items())) or "(empty)"

    # the database

    def _shadow(self):
        return os.path.join(self.dir, "shadow.db")

    def _probe(self, path, sql, params):
        """Run a statement on a read-only connection. If SQLite refuses because it writes, it is a write."""
        conn, asked = sqlite_ro(path), reading.Asked()
        conn.set_authorizer(asked)
        try:
            cols, rows, digest, n = read_rows(conn.execute(sql, params))
            self._may_read_tables(asked, sql, conn)
            self._saw_rows(asked.tables(), cols, rows)
            return "read", cols, rows, digest, n, asked.tables()
        except sqlite3.OperationalError as e:
            msg = str(e).lower()
            if "readonly" in msg or "read-only" in msg:
                return "write", None, None, None, 0, []
            raise ToolError("SQL error: %s" % sql_problem(e))
        except (sqlite3.DatabaseError, sqlite3.Warning, ValueError, OverflowError) as e:  # a Warning is what Python 3.9 and 3.10 say to two statements at once
            raise ToolError("SQL error: %s" % e)
        finally:
            conn.close()

    def _may_read_tables(self, asked, sql, conn):
        """Stop here if the person doesn't let the agent read what this statement reads."""
        limits, found = self.limits(), list(asked.found)
        if limits.about("sql") and found:
            real = sqlite_ro(self.sqlite) if os.path.exists(self.sqlite) else sqlite3.connect(":memory:")
            try:
                no = reading.of_statement(limits, found, sql, reading.made(conn), reading.made(real))
            finally:
                real.close()
            if no:
                self.refuse_to_read(no)
        self.may_read_from(asked.tables(), sql)

    def _saw_rows(self, tables, cols, rows):
        self.saw(["sql:" + t for t in tables] or ["sql:?"], [dict(zip(cols, r)) for r in rows[:ROWS_RETURN]])

    def _make_shadow(self):
        st = self.state["sql"]
        shadow = self._shadow()
        if os.path.exists(shadow):
            os.unlink(shadow)
        if os.path.exists(self.sqlite):
            src, dst = sqlite_ro(self.sqlite), sqlite3.connect(shadow)
            src.backup(dst)
            src.close()
            dst.close()
            st["base"] = "present"
        else:
            sqlite3.connect(shadow).close()
            st["base"] = "absent"
        st["shadow"] = True

    def _reset_sql(self):
        """After the database's changes are applied or discarded, reads go back to the real database."""
        self.state["sql"] = {"unit": None, "shadow": False, "base": None, "pending": []}
        if self.db_backend is not None:
            self.db_backend.reset()
        try:
            os.unlink(self._shadow())
        except OSError:
            pass

    def _db_unit(self):
        st = self.state["sql"]
        u = self.units.get(st["unit"]) if st["unit"] else None
        if u is None or u["status"] not in PENDING:
            u = self._new_unit("db", "Database changes", {"database": self.sqlite or self.database, "base": st["base"],
                                                          "statements": st["pending"]})
            st["pending"] = []
            st["unit"] = u["id"]
            for r in self.state["reads"]:  # the reads so far are replayed as part of this transaction
                if r["source"] == "sql" and not r.get("unit"):
                    r["unit"] = u["id"]
        return u

    def _rows_json(self, cols, rows, n):
        return json.dumps({"columns": cols, "rows": rows[:ROWS_RETURN], "total": n, "truncated": n > ROWS_RETURN},
                          default=str, ensure_ascii=False)

    def tool_sql(self, sql, params=None):
        if self.db_backend is not None:
            return self.db_backend.tool_sql(sql, params)
        if not self.sqlite:
            raise ToolError("no database is configured; start rehearse with --sqlite PATH")
        if not isinstance(sql, str) or not sql.strip():
            raise ToolError("give one SQL statement")
        if TX_RE.match(sql):
            raise ToolError("Transaction statements, VACUUM, ATTACH and DETACH are not needed here: every change "
                            "is staged, and the database's changes are applied together as one transaction.")
        sql = self._fill_sql(sql)
        params = self._fill(params if params is not None else [])
        if not isinstance(params, (list, dict)):
            raise ToolError("params must be a list (or an object for named parameters)")
        st = self.state["sql"]
        if not st["shadow"] and not os.path.exists(self.sqlite):
            self._make_shadow()
        target = self._shadow() if st["shadow"] else self.sqlite
        kind, cols, rows, digest, n, tables = self._probe(target, sql, params)
        volatile = bool(VOLATILE_RE.search(sql))
        if kind == "read":
            stmt = {"kind": "read", "sql": sql, "params": params, "rows": rows if n <= ROWS_KEEP else None,
                    "rows_hash": digest, "nrows": n, "volatile": volatile}
            u = self.units.get(st["unit"]) if st["unit"] else None
            if u is not None and u["status"] in PENDING:
                u["payload"]["statements"].append(stmt)
            else:
                st["pending"].append(stmt)
                if not st["shadow"]:
                    self._record_read({"source": "sql", "sql": sql, "params": params, "rows_hash": digest,
                                       "nrows": n, "rows": rows[:50], "volatile": volatile, "tables": tables})
            self.save()
            return self._rows_json(cols, rows, n)
        self._charge("sql")
        if not st["shadow"]:
            self._make_shadow()
        conn, asked = in_time(sqlite3.connect(self._shadow(), isolation_level=None, timeout=10)), reading.Asked()
        conn.set_authorizer(asked)
        try:
            conn.execute("BEGIN")
            before = conn.total_changes
            cur = conn.execute(sql, params)
            self._may_read_tables(asked, sql, conn)
            cols, rows, digest, n = read_rows(cur)  # INSERT ... RETURNING gives rows back
            rowcount, lastrowid = rows_changed(conn, cur, sql, before), cur.lastrowid
            self._may_stage_sql(sql, rowcount, params)
            conn.execute("COMMIT")
        except (sqlite3.DatabaseError, sqlite3.Warning, ValueError, OverflowError) as e:
            raise ToolError("SQL error: %s" % sql_problem(e))
        finally:
            conn.close()
        u = self._db_unit()
        inserted = lastrowid if INSERT_RE.search(sql) and rowcount and rowcount > 0 else None
        stmt = {"kind": "write", "sql": sql, "params": params, "rowcount": rowcount, "lastrowid": inserted,
                "volatile": volatile}
        if cols:
            stmt.update({"rows": rows if n <= ROWS_KEEP else None, "rows_hash": digest, "nrows": n})
        u["payload"]["statements"].append(stmt)
        u["updated"] = time.time()
        self.save()
        note = ("Staged as change #%d; the database's changes are applied together as one transaction." % u["n"])
        if cols:
            self._saw_rows(asked.tables(), cols, rows)
            return self._rows_json(cols, rows, n) + "\n" + note
        text = "OK: %d row(s) changed" % max(rowcount, 0)
        if inserted is not None:
            text += ", new row id %s" % inserted
        return text + ". " + note

    # the web

    def _points_at_review(self, url):
        """Does this address reach Rehearse's own review page, by any name for this machine?"""
        if not self.review:
            return False
        p = urllib.parse.urlsplit(url)
        try:
            port = p.port or (443 if p.scheme == "https" else 80)
        except ValueError:
            return False
        if port != self.review.port:
            return False
        host = p.hostname or ""
        ips = []
        try:  # short forms such as 127.1, which not every system's resolver accepts
            ips.append(ipaddress.ip_address(socket.inet_aton(host)))
        except (OSError, ValueError, UnicodeError):
            pass
        try:
            infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
        except (OSError, UnicodeError):
            infos = []
        ips += [ipaddress.ip_address(info[4][0].split("%")[0]) for info in infos]
        for ip in ips:
            mapped = getattr(ip, "ipv4_mapped", None)
            if ip.is_loopback or ip.is_unspecified or (mapped is not None and mapped.is_loopback):
                return True
        return False

    def _condition(self, when):
        """Check a condition's form now; it is evaluated with the real values when its change is applied."""
        if when is None or when == "":
            return None
        try:
            if isinstance(when, str) and len(when) > 500:
                raise ConditionError("a condition can be at most 500 characters")
            when = otherwise(when, self._condition_of)[0]
            parse_condition(when)
        except ConditionError as e:
            raise ToolError(str(e))
        self._check_refs(when)
        return when

    def _condition_of(self, n):
        """The condition of change #n, for the changes that are its alternative."""
        u = next((u for u in self.units.values() if u["n"] == n), None)
        if u is None or u["status"] == DISCARDED:
            raise ConditionError("there is no change #%d" % n)
        when = (u["payload"] or {}).get("when")
        if not when:
            raise ConditionError("change #%d has no condition, so there is no \"else\" to it" % n)
        return when

    def _send_form(self, req):
        """The request as it is sent: secret values in, for their hosts only."""
        try:
            return fill_secrets(req, self.secrets)
        except SecretError as e:
            raise ToolError(str(e))

    def tool_http_request(self, url, method="GET", headers=None, body=None, when=None, accept_status=None, undo=None,
                          undo_body=None):
        method = (method or "GET").upper()
        if method not in SAFE_METHODS + WRITE_METHODS:
            raise ToolError("unsupported method %s" % method)
        if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
            raise ToolError("the url must start with http:// or https://")
        if headers is not None and not isinstance(headers, dict):
            raise ToolError("headers must be an object")
        for k, v in (headers or {}).items():
            if any(c in str(k) + str(v) for c in "\r\n\0"):
                raise ToolError("header %s contains a line break, which HTTP does not allow" % k)
        if accept_status is not None and (not isinstance(accept_status, list) or not all(
                isinstance(x, int) and 400 <= x <= 599 for x in accept_status)):
            raise ToolError("accept_status is a list of HTTP statuses from 400 to 599, such as [404, 409]")
        req, held = {"method": method, "url": url, "headers": {str(k): str(v) for k, v in (headers or {}).items()}, "body": body}, []
        self._check_refs(req)
        req = fill_request(req, self.resolver())[0]
        why = bad_address(req["url"])
        if why:
            raise ToolError("The address can't be used: %s." % why)
        if self._points_at_review(req["url"]):
            raise ToolError("Rehearse's own review page cannot be reached from here.")
        acts = services.seems_to_act(req["url"]) if method == "GET" and not self.limits().vouched(req["url"]) else None
        if method in SAFE_METHODS and not acts:
            if when:
                raise ToolError("conditions are for changes; a read happens now")
            hidden = services.not_a_read(method, req["url"], req["headers"])
            if hidden:
                raise ToolError("This %s is real at once, and %s. Make it with the method that says so, such as POST or "
                                "DELETE, and it's held back until the user approves it." % (method, hidden))
            pending = self._pending_bases(req)
            if pending:
                return self._stage_answer(pending)
            held = self._may_read("web", req)
            if not held:
                return self._read_web(req)
            waits = self._waits_already("web", req)
            if waits:
                return waits
        if not self._pending_bases(req):
            self._send_form(req)  # a secret that may not go there is refused now, not after approval
        req["when"] = self._condition(when)
        if accept_status:
            req["accept_status"] = accept_status
        about = self.apis.check(req)
        same = sha(json.dumps([method, url, body], sort_keys=True, default=str))
        if about and about[0] and same not in self._doubted:
            self._doubted.add(same)
            raise ToolError("This doesn't fit the API's own description: %s. Fix it, or, if you are sure that the "
                            "description is out of date, make the same call again; the user will see this warning."
                            % "; ".join(about[0]))
        if undo:
            try:
                services.planned(req, undo, undo_body)
            except ValueError as e:
                raise ToolError(str(e))
            req["undo"] = undo.strip()
            if undo_body is not None:
                req["undo_body"] = undo_body
        self._charge("web")
        u = self._new_unit("web", "%s %s" % (method, req["url"]), req, token=True)
        text = ("This GET isn't made at once, because %s. It waits for the user like a change.\n" % acts if acts else "") + self._held_back(u, held) + \
            self._staged_text(u, self._described(u, about[2] if about else None))
        if acts:
            u["doubts"] = [acts]
        if about and about[0]:
            u["doubts"] = u.get("doubts", []) + ["it doesn't fit the API's description: " + x for x in about[0]]
        if about and about[1]:
            text += "\nNote: the service may refuse this: " + "; ".join(about[1])
        self.save()
        return text

    def _read_web(self, req):
        """A request that only reads, for real."""
        sent, method, limited = self._send_form(req), req["method"], self.limits().about("web")
        try:
            status, rh, text, parsed = fetch(method, sent["url"], sent["headers"], sent["body"], stay=bool(sent.get("stay") or limited))
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise ToolError("request failed: %s" % mask_secrets(str(e), self.secrets))
        masked = mask_secrets(text, self.secrets)
        if masked != text:
            text = masked
            try:
                parsed = json.loads(text) if parsed is not None else None
            except ValueError:
                parsed = None
        self._record_read(dict({"source": "web", "method": method, "url": req["url"], "headers": req["headers"], "body": req["body"], "status": status,
                                "value": parsed if parsed is not None else text[:100000]}, **({"stay": True} if limited else {})))
        self._saw_site(req["url"], parsed if parsed is not None else text)
        self.save()
        out = "HTTP %d\n%s" % (status, text[:50000])
        if 300 <= status < 400 and (sent.get("stay") or limited):
            out += ("\n[Rehearse: this redirects to another site, %s. %s isn't followed "
                    "there. Ask for that address on its own if you need it.]" % (mask_secrets(
                        next((v for k, v in rh.items() if k.lower() == "location"), "?"), self.secrets),
                        "A request that carries a secret" if sent.get("stay") else "The user has said which websites you may read, so a redirect"))
        same = [u for u in self.units.values() if u["kind"] == "web" and u["status"] in PENDING
                and _origin(u["payload"]["url"]) == _origin(req["url"])]
        if same:
            out += ("\n\n[Rehearse: this answer is from the real world, so it does not include your %d staged "
                    "change(s) to this site (%s). They happen when the user approves.]"
                    % (len(same), ", ".join("#%d %s" % (u["n"], u["title"]) for u in same[:5])))
        return out

    # reads that wait for the person, because they would take something along or go where the person hasn't said that the agent may read

    def _waits_already(self, kind, p):
        """What to answer if exactly this read waits already, or None."""
        u = next((u for u in self.units.values() if u.get("read") and u["status"] in PENDING and u["kind"] == kind and
                  self._same_read(kind, u["payload"]) == self._same_read(kind, p)), None)
        return u and "This waits for the user already, as change #%d.%s" % (u["n"], self._how_to_wait(u))

    def _how_to_wait(self, u):
        return (" If you can't go on without the answer, call rehearse_apply_now with changes [%d]: once the user has approved it, make the same request again to "
                "read all of it." % u["n"]) if self.apply_now_enabled else ""

    def _held_back(self, u, why):
        """Note why this read waits, and what the agent should know about that. Empty for a change, which always waits."""
        if not why:
            return ""
        u["read"] = why
        return "This only reads, but it is held back until the user approves it: %s.%s%s\n" % (
            "; ".join(why), " If the key belongs there, the user can give it to Rehearse instead, with --secret NAME@host, and you write ${secret:NAME}." if u["kind"] == "web" and
            self.marks.carried(*self._leaves("web", u["payload"])).keys else "", self._how_to_wait(u))

    # email

    def tool_send_email(self, to, subject, body, cc=None, bcc=None, when=None):
        def addrs(v):
            if v is None:
                return []
            items = [v] if isinstance(v, str) else list(v)
            return [a.strip() for item in items for a in str(item).split(",") if a.strip()]

        msg = {"to": addrs(to), "cc": addrs(cc), "bcc": addrs(bcc), "subject": str(subject), "body": str(body)}
        self._check_refs(msg)
        msg = fill_email(msg, self.resolver())[0]
        if not msg["to"]:
            raise ToolError("give at least one recipient")
        msg["when"] = self._condition(when)
        self._charge("email")
        u = self._new_unit("email", "Email to %s: %s" % (", ".join(msg["to"]), msg["subject"]), msg, token=True)
        self.save()
        return "Email to %s staged as change #%d. It is sent only when the user approves the changeset." % (
            ", ".join(msg["to"]), u["n"])

    def tool_rehearse_status(self, assume=None):
        if assume:
            try:
                outcome = self.whatif(assume)
            except ValueError as e:
                raise ToolError(str(e))
            return "With those pretend results (nothing happened):\n" + "\n".join(whatif_lines(outcome))
        approved, waits = self.waiting_to_happen(), self.approved_and_waiting()
        pending = [u for u in self.units.values() if u["status"] in PENDING and u["id"] not in approved]
        if not pending and waits:
            return waits
        if not pending:
            outside = self.outside_changes()
            if outside:
                return ("Nothing is staged, but %d file(s) changed outside Rehearse since the session started (%s)."
                        % (len(outside), ", ".join(o["path"] for o in outside[:5])))
            return "Nothing is staged."
        counts = {}
        for u in pending:
            counts[u["kind"]] = counts.get(u["kind"], 0) + 1
        names = {"file": ("file", "files"), "db": ("database transaction", "database transactions"),
                 "web": ("web request", "web requests"), "email": ("email", "emails"),
                 "tool": ("tool action", "tool actions")}
        parts = ", ".join("%d %s" % (counts[k], names[k][counts[k] != 1]) for k in names if k in counts)
        text = ("%d change%s staged (%s). Nothing has happened for real yet. When the task is done, tell the user "
                "%s." % (len(pending), " is" if len(pending) == 1 else "s are", parts,
                          "that they wait on Rehearse's review page" if "inside" in self.state else "to %s to see and approve them" % WORDS["review"]))
        outside = self.outside_changes()
        if outside:
            text += ("\nRehearse also noticed %d file(s) changed outside it since the session started (%s). Those "
                     "changes are real already and not part of the changeset. If you changed them with your own "
                     "tools, redo the change with Rehearse's tools instead." % (
                         len(outside), ", ".join(o["path"] for o in outside[:5])))
        return text + ("\n" + waits if waits else "") + self.last_failed()

    def tool_rehearse_take_back(self, changes, why):
        by_n, why = {u["n"]: u for u in self.units.values()}, " ".join(str(why or "").split())[:300]
        if not isinstance(changes, list) or not changes or not all(type(n) is int and n in by_n for n in changes):
            raise ToolError("`changes` is a list of the numbers of changes in this rehearsal, such as [3]")
        if not why:
            raise ToolError("say in `why` what was wrong, for the user")
        units, approved = [by_n[n] for n in dict.fromkeys(changes)], self.waiting_to_happen()
        ids = {u["id"] for u in units}
        for u in units:
            if u["id"] in approved:
                raise ToolError("The user has approved change #%d already, so only they can stop it now. Tell them what is wrong with it." % u["n"])
            if u["status"] not in PENDING:
                raise ToolError("Change #%d can't be taken back: %s." % (u["n"], {DISCARDED: "it is gone already", APPLIED: "it has happened", SKIPPED: "it was skipped"}.get(
                    u["status"], "it may have happened")))
        uses = sorted(u["n"] for u in self.units.values() if u["status"] in PENDING and u["id"] not in ids and ids & set(self.deps(u)))
        if uses:
            raise ToolError("%s use%s the result of what you want to take back. Take %s back as well, or write %s without it first." % (
                ", ".join("#%d" % n for n in uses), "s" if len(uses) == 1 else "", *(("it", "it") if len(uses) == 1 else ("them", "them"))))
        for u in units:
            u["taken_back"], u["error"] = why, "the agent took it back: " + why
        self.discard(list(ids), actor=events.AGENT)
        return "Taken back: %s. %s won't happen, and the user sees your reason.%s" % (
            ", ".join("#%d" % u["n"] for u in units), "It" if len(units) == 1 else "They",
            " The database is as it really is again, without any change that you staged in it." if any(u["kind"] == "db" for u in units) else "")

    # any other server

    def _proxy(self, name, args):
        entry = self.upstream_tools[name]
        args = dict(args)
        when = args.pop("rehearse_when", None)
        self._check_refs(args)
        args = substitute(args, self.resolver())[0]
        problems = validate(args, entry["schema"], wildcard=True)
        clear = [m for kind, m in problems if kind in ("type", "required")]
        if clear:
            raise ToolError("These arguments don't fit %s: %s" % (entry["upstream_name"], "; ".join(clear)))
        held, this = [], {"server": entry["server"], "tool": entry["upstream_name"], "args": args}
        if self._is_read_tool(entry, args):
            pending = self._pending_bases(args)
            if pending:
                return self._stage_answer(pending)
            held = self._may_read("tool", this)
            waits = self._waits_already("tool", this) if held else None
            if waits:
                return {"content": [{"type": "text", "text": waits}]}
        if self._is_read_tool(entry, args) and not held:
            res = self.ask(entry["server"], entry["upstream_name"], args)
            self._saw_tool(entry, result_value(res))
            if not res.get("isError"):
                self._record_read({"source": "tool", "server": entry["server"], "tool": entry["upstream_name"],
                                   "args": args, "value": result_value(res)})
                self.save()
                same = [u for u in self.units.values() if u["kind"] == "tool" and u["status"] in PENDING
                        and u["payload"]["server"] == entry["server"]]
                if same:
                    res = dict(res)
                    res["content"] = list(res.get("content") or []) + [{"type": "text", "text": (
                        "[Rehearse: this answer is from the real world, so it does not include your %d staged "
                        "change(s) on this server (%s). They happen when the user approves.]"
                        % (len(same), ", ".join("#%d %s" % (u["n"], u["title"]) for u in same[:5])))}]
            return res
        when = self._condition(when)
        self._charge("tools")
        u = self._new_unit("tool", "%s %s" % (entry["upstream_name"], json.dumps(args, ensure_ascii=False)[:120]), dict(this, when=when), token=True)
        text = self._held_back(u, held) + self._staged_text(u, self._described(u, entry["output"]))
        self.save()
        loose = [m for kind, m in problems if kind == "limit"]
        if loose:
            text += "\nNote: the tool may refuse this when it is applied: " + "; ".join(loose)
        return text

    # what the review page shows

    def _detail(self, u):
        k, p = u["kind"], u["payload"]
        if k == "file":
            key = (u["id"], p.get("base_blob"), p.get("final_blob"), p.get("raw"), p.get("from"), p.get("to"), p.get("by"))
            cache = self.__dict__.setdefault("_diffs", {})
            if key not in cache:
                cache[key] = self._file_detail(p)
            return cache[key]
        return self._other_detail(u)

    def _file_detail(self, p):
        action = "create" if p["base"] is None else "edit" if p.get("final_blob") else "delete"
        out = dict({k: p[k] for k in ("now", "was", "from", "to", "by") if p.get(k)}, action=action, path=p["path"])
        if p.get("raw"):  # not a text to compare: what it is, and the places an edit changed
            return dict(out, diff="".join(p.get("hunks") or []))
        base = self.store.blob(p["base_blob"]) if p.get("base_blob") else ""
        final = self.store.blob(p["final_blob"]) if p.get("final_blob") else ""
        diff = list(difflib.unified_diff(base.splitlines(True), final.splitlines(True), "a/" + p["path"], "b/" + p["path"], n=3))
        text = "".join(x if x.endswith("\n") else x + "\n" for x in diff[:800])
        if len(diff) > 800:
            text += "… and %d more lines that don't fit here.%s\n" % (len(diff) - 800, (
                " The whole new file: " + self.whereabouts(p["final_blob"])) if p.get("final_blob") else "")
        return dict(out, diff=text)

    def whereabouts(self, blob):
        """Where a person can open content that is too long to show."""
        return self.store.path(blob)

    def _other_detail(self, u):
        k, p = u["kind"], u["payload"]
        if k == "db":
            return {"database": p["database"], "statements": [
                {"kind": s["kind"], "sql": s["sql"], "params": s.get("params"), "rowcount": s.get("rowcount"),
                 "lastrowid": s.get("lastrowid"), "nrows": s.get("nrows")} for s in p["statements"]]}
        if k == "web":
            headers = {h: (MASK if h.lower() in SECRET_HEADERS and not SECRET_RE.search(str(v)) else v)
                       for h, v in (p.get("headers") or {}).items()}
            return {"method": p["method"], "url": p["url"], "headers": headers, "body": p.get("body"),
                    "when": p.get("when"), "accept_status": p.get("accept_status")}
        if k == "email":
            return dict(p)
        return {"server": p["server"], "tool": p["tool"], "args": p["args"], "when": p.get("when")}

    def _title(self, u):
        if u["kind"] == "file":
            return file_title(u["payload"])
        if u["kind"] == "db":
            n = sum(1 for s in u["payload"]["statements"] if s["kind"] == "write")
            return "Database: %d change%s in one transaction" % (n, "" if n == 1 else "s")
        p = u["payload"]  # from what it does, never from a description beside it
        if u["kind"] == "web":
            return "%s %s" % (p["method"], p["url"])
        if u["kind"] == "email":
            return "Email to %s: %s" % (", ".join(p["to"]), p["subject"])
        return "%s %s" % (p["tool"], json.dumps(p["args"], ensure_ascii=False)[:120])

    @staticmethod
    def version(u):
        """Changes whenever what the change would do changes, so that an approval is for what the person saw."""
        return sha(json.dumps(u["payload"], sort_keys=True, ensure_ascii=False, default=str))[:16]

    def changes(self):
        with self.lock:
            out = []
            for u in sorted(self.units.values(), key=lambda u: u["n"]):
                if u["status"] == DISCARDED:
                    continue
                out.append({"id": u["id"], "n": u["n"], "kind": u["kind"], "title": self._title(u), "version": self.version(u),
                            "status": u["status"], "token": u["token"], "deps": self.deps(u),
                            "detail": self._detail(u), "error": u.get("error"), "conflict": u.get("conflict"),
                            "reference": u.get("reference"),
                            "condition": u.get("condition"),
                            "result": u["result"] if u["status"] == APPLIED else None,
                            "undo": self.undo_plan(u) if u["status"] == APPLIED else self.undo_outlook(u),
                            "takes_key": u["status"] in PENDING and u["kind"] in ("web", "tool", "email") and bool((u.get("marks") or {}).get("keys")),
                            "doubts": self.doubts(u) if u["status"] in PENDING else []})
            used = self._usage()
            budget = {cls: {"used": used.get(cls, 0), "limit": lim} for cls, lim in self.state["budget"].items()}
            refs, resolved, resolve = {}, {}, self.resolver()
            for t, uid in self.state["tokens"].items():
                u = self.units[uid]
                refs[t] = {"unit": uid, "n": u["n"], "status": u["status"]}
            for item in out:
                for r in refs_in(item["detail"]):
                    if r not in resolved:
                        ok, val = resolve(r)
                        if ok:
                            resolved[r] = as_text(val)
            ruled, (noted, kinds) = self.rule_lines(), self.standing_out()
            for item in out:
                item["rules"], item["by_rule"] = ruled.get(item["n"], []), self.units[item["id"]].get("by_rule")
                item["rules_version"] = None if item["status"] in PENDING else self.units[item["id"]].get("rules")
                item["policy"], item["signed"] = (None, None) if item["status"] in PENDING else (self.units[item["id"]].get("policy"), self.units[item["id"]].get("signed"))
                item["read"] = self.units[item["id"]].get("read")
                item["carries"] = self.has_from(self.units[item["id"]])
                item["doubts"] += noted.get(item["n"], []) if item["status"] in PENDING else []
            requests = [dict(r, ns=[self.units[i]["n"] for i in r["units"] if i in self.units])
                        for r in self.state.get("requests", []) if r["status"] == "waiting"]
            return {"session": self.state["session"], "workspace": self.root, "database": self.sqlite or self.database,
                    "upstreams": sorted(self.upstream_cmds), "budget": budget, "units": out, "refs": refs,
                    "resolved": resolved, "requests": requests, "version": __version__,
                    "across": self._across_line(), "partway": self.partway(), "whatif": self.fields_used(),
                    "kinds": kinds if len(out) > 9 else [], "advice": self.advice_now(), "judge": self._has_judge(),
                    "undo_needs": None if plans.includes(self.tier(wait=False), "undo") else plans.offer("undo"),
                    "runs": self.runs(), "inside": self.inside_shown(), "over": self.over, "free_runs": self.free_runs(), "tests": self.tests_shown(), "now": time.time(), "wait": self.waits_shown(),
                    "graces": self.graces_shown(), "graced": self.state.get("graced"), "phones": bool(getattr(self, "phones", None)),
                    "taken_back": [{"n": u["n"], "title": self._title(u), "why": u["taken_back"]} for u in sorted(
                        self.units.values(), key=lambda u: u["n"]) if u["status"] == DISCARDED and u.get("taken_back")],
                    "update": updates.notice(self.home)}

    # asking for real results now

    def _apply_now(self, args):
        changes, reason = args.get("changes"), str(args.get("reason") or "").strip()
        if not isinstance(changes, list) or not changes or not all(isinstance(n, int) for n in changes):
            raise ToolError("changes is a list of change numbers, such as [3]")
        if not reason:
            raise ToolError("say why you need these now; the user sees your reason")
        with self.lock:
            by_n = {u["n"]: u for u in self.units.values()}
            missing = [n for n in changes if n not in by_n]
            if missing:
                raise ToolError("there is no change #%s" % missing[0])
            wanted = set()
            todo = [by_n[n]["id"] for n in changes]
            while todo:  # the changes, and every waiting change whose result they use
                uid = todo.pop()
                if uid in wanted or self.units[uid]["status"] not in PENDING:
                    continue
                wanted.add(uid)
                todo += self.deps(self.units[uid])
            if not wanted:
                return self._now_answer([by_n[n]["id"] for n in changes], None)
            ids = sorted(wanted, key=lambda i: self.units[i]["n"])
            req = next((r for r in self.state["requests"] if r["status"] == "waiting" and r["units"] == ids), None)
            if req is None:
                req = {"id": "r%d" % (len(self.state["requests"]) + 1), "units": ids, "reason": reason,
                       "status": "waiting", "created": time.time()}
                self.state["requests"].append(req)
                self.save()
                events.emit("apply.requested", session=self.state["session"], request=req["id"], reason=reason,
                            changes=[self.units[i]["n"] for i in ids], actor=events.AGENT)
            event = self._events.setdefault(req["id"], threading.Event())
        event.wait(45)
        with self.lock:
            req = next(r for r in self.state["requests"] if r["id"] == req["id"])
            if req["status"] == "declined":
                return ("The user decided not to apply %s now%s. Carry on without those results: stage what "
                        "depends on them with placeholders or conditions instead." % (
                            ", ".join("#%d" % self.units[i]["n"] for i in req["units"]),
                            (": " + req["note"]) if req.get("note") else ""))
            if req["status"] == "waiting" and self.approved_and_waiting(req["units"]):
                return self.approved_and_waiting(req["units"]) + (" Its real result comes then: call rehearse_apply_now again with the same changes to wait for "
                                                                  "it, or carry on with other work meanwhile.")
            if req["status"] == "waiting":
                return ("The user has not decided yet. Call rehearse_apply_now again with the same changes to keep "
                        "waiting, or carry on with other work meanwhile.")
            return self._now_answer(req["units"], req)

    def _now_answer(self, ids, req):
        lines = []
        for uid in ids:
            u = self.units[uid]
            line = "#%d %s: %s" % (u["n"], self._title(u), u["status"])
            if u["status"] == APPLIED and u.get("result") is not None:
                line += ". Real result: " + json.dumps(u["result"], ensure_ascii=False, default=str)[:1500]
                self._saw_result(u)
                if u.get("read"):
                    line += " (You can make the same request again now, to read all of it.)"
            elif u.get("error"):
                line += " (%s)" % u["error"][:300]
            lines.append(line)
        lines.append("Placeholders for applied changes now stand for these real values, and you can use the values "
                     "directly too.")
        return "\n".join(lines)

    def decline(self, request_id, note=""):
        with self.lock:
            req = next((r for r in self.state["requests"] if r["id"] == request_id), None)
            if req is None or req["status"] != "waiting":
                return {"ok": False}
            req["status"], req["note"] = "declined", str(note or "")[:500]
            self.save()
            events.emit("apply.declined", session=self.state["session"], request=request_id,
                        changes=[self.units[i]["n"] for i in req["units"] if i in self.units])
            self._events.setdefault(request_id, threading.Event()).set()
            return {"ok": True}

    def _finish_requests(self):
        """Requests whose changes have all been dealt with get their answer."""
        for req in self.state.get("requests", []):
            if req["status"] == "waiting" and all(
                    self.units[i]["status"] not in PENDING + (APPLYING,) for i in req["units"] if i in self.units):
                req["status"] = "done"
                self._events.setdefault(req["id"], threading.Event()).set()

    # changes made outside Rehearse

    def _skip_paths(self):
        skip = [self.home, self.dir]
        return skip

    def _scan_baseline(self):
        with self._scan_lock:
            files, partial = scan_workspace(self.root, self._skip_paths())
            atomic_write(os.path.join(self.dir, "manifest.json"), json.dumps(
                {"files": files, "partial": partial, "at": time.time()}).encode("utf-8"))

    def _manifest_note(self, rel):
        """Rehearse itself wrote this file: it is not an outside change."""
        with self._scan_lock:
            path = os.path.join(self.dir, "manifest.json")
            try:
                with open(path, "rb") as f:
                    m = json.loads(f.read().decode("utf-8"))
            except (OSError, ValueError):
                return
            try:
                st = os.lstat(os.path.join(self.root, rel))
                m["files"][rel] = [st.st_size, st.st_mtime_ns]
            except OSError:
                m["files"].pop(rel, None)
            atomic_write(path, json.dumps(m).encode("utf-8"))

    def outside_changes(self):
        """Files in the workspace that changed since the session started without going through Rehearse."""
        try:
            with open(os.path.join(self.dir, "manifest.json"), "rb") as f:
                before = json.loads(f.read().decode("utf-8"))["files"]
        except (OSError, ValueError, KeyError):
            return []
        after, _ = scan_workspace(self.root, self._skip_paths())
        ignore = set()
        if self.sqlite:
            try:
                rel = os.path.relpath(self.sqlite, self.root).replace(os.sep, "/")
                ignore |= {rel + x for x in ("", "-wal", "-shm", "-journal")}
            except ValueError:
                pass
        return compare_scans(before, after, ignore)[:50]
