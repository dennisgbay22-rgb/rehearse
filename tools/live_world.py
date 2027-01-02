"""The made-up shop of the live demo, around the real Rehearse.

The same file runs twice. On a computer, `tools/record_agent.py` lets a real AI agent work in it through Rehearse, and writes down what the
agent asked for. In a visitor's browser (docs/demo.html), Rehearse itself runs in WebAssembly, and the agent's requests are put to it again.
Only the shop is made up: its helpdesk answers here instead of on the internet, and emails become files.

The shop has a small program with a mistake in it. On a computer it runs behind Rehearse's wall. A browser has no wall to build, but it can start
a second Python that has nothing but a copy of the shop, and that is where programs run there (tools/demo_ai/second_python.py).
"""
import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import threading
import types

from rehearse import core
from rehearse.demo import PROGRAM

HOST = "helpdesk.example.com"
NOTES = """# Support notes

## How we handle things
- Damaged order: open a ticket, refund what the customer paid, and email them the ticket's link.
- Wrong invoice: repair invoice.py until its tests pass (python3 -m unittest), and email the customer. No ticket needed.
- Keep the shop database and these notes up to date.

## Open cases
- Ada Lovelace (ada@example.com): order 1042 arrived damaged. She wants her $45.00 back.
- Alan Turing (alan@example.com): order 1044, a kettle and a tea tin in one parcel. He was charged for shipping twice.

## Done
"""
FILES = dict({"notes.md": NOTES}, **PROGRAM)
TASK = """Please work through the open cases in notes.md. The shop's database is there through the sql tool (tables customers and orders,
amounts in cents). The helpdesk is at https://helpdesk.example.com: POST /tickets with title and customer, POST /refunds with amount
in cents, currency and order (and ticket, if there is one)."""
RULES = [
    {"name": "Small refunds", "on": "web", "do": "allow", "most": "20/day", "total": {"args.amount": "5000/day"},
     "when": "host == 'helpdesk.example.com' and method == 'POST' and path == '/refunds' and 0 < args.amount <= 1000 "
             "and within(fields, ['amount', 'currency', 'order'])"},
    {"name": "Refunds over $25", "on": "web", "do": "ask", "why": "look at the order first",
     "when": "path == '/refunds' and args.amount > 2500"},
    {"name": "Never over $500", "on": "web", "do": "block", "when": "path == '/refunds' and args.amount > 50000"},
    {"name": "No whole table", "on": "sql", "do": "block", "when": "contains(verbs, 'drop') or whole_table"}]
TOKEN = re.compile(r"\brh-[a-z0-9]{8}\b")


class Helpdesk:
    """A pretend ticketing and payments service. Rehearse sends it real requests, and it remembers them."""

    def __init__(self):
        self.tickets, self.refunds, self.seen = [], [], {}

    def __call__(self, method, url, headers=None, body=None, **_):
        path = "/" + url.split("://", 1)[-1].partition("/")[2]
        if not url.startswith("https://%s/" % HOST):
            raise OSError("this demo has no internet, only %s" % HOST)
        if isinstance(body, (str, bytes)):
            body = json.loads(body or "{}")
        key = {k.lower(): v for k, v in (headers or {}).items()}.get("idempotency-key")
        if key and key in self.seen:
            status, said = self.seen[key]
        else:
            status, said = self._answer(method, path, body or {})
            if key:
                self.seen[key] = status, said
        text = json.dumps(said)
        more = {"Location": said["url"]} if status == 201 and said.get("url") else {}
        return status, dict(more, **{"Content-Type": "application/json"}), text, json.loads(text)

    def _answer(self, method, path, body):
        what, _, which = path.strip("/").partition("/")
        there = {"tickets": self.tickets, "refunds": self.refunds}.get(what)
        if there is not None and method == "GET":
            found = [x for x in there if str(x["id"]) == which] if which else [there]
            return (200, found[0]) if found else (404, {"error": "not found"})
        if path == "/tickets" and method == "POST":
            n = 101 + len(there)
            there.append(dict(body, id=n, url="https://%s/tickets/%d" % (HOST, n), status="open"))
            return 201, there[-1]
        if path == "/refunds" and method == "POST":
            if type(body.get("amount")) is not int or body["amount"] <= 0:
                return 422, {"error": "amount must be a whole number of cents"}
            there.append(dict(body, id="re_%d" % (7001 + len(there)), status="succeeded"))
            return 201, there[-1]
        return 404, {"error": "not found"}


class InTurn:
    """Stands in for a pool of threads: a browser gives Python only one, so things happen one after another."""

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def map(self, fn, *items):
        return [fn(*x) for x in zip(*items)]


class AtOnce:
    """Stands in for a thread, for the same reason."""

    def __init__(self, target, args=(), **more):
        self.start = lambda: target(*args)


class Elsewhere(BaseException):
    """A program has to run, and Python in a browser can't start one. The page lets it run in a second Python, and then asks again."""


class SecondPython:
    """Stands in for the wall (rehearse/wall.py) in a browser: a program gets the same copy of the shop, in a Python that has nothing else."""

    def __init__(self):
        self.came, self.recorded, self.session = {}, None, None  # what programs did, by what they were given; a run of the recorded agent

    def run(self, command, copy, own_home, seen_as, folder=".", seconds=120, *more):
        from rehearse.wall import Ran
        if self.recorded:
            return Ran(self.recorded["code"], self.recorded["output"].encode("utf-8"), self.recorded["seconds"])
        files = {}
        for top, _, names in os.walk(copy):
            for name in names:
                with open(os.path.join(top, name), "rb") as f:
                    files[os.path.relpath(os.path.join(top, name), copy)] = base64.b64encode(f.read()).decode("ascii")
        asked = {"command": command, "folder": folder, "at": seen_as, "seconds": min(seconds, 60), "files": files}
        key = hashlib.sha256(json.dumps(asked, sort_keys=True).encode("utf-8")).hexdigest()
        if key not in self.came:
            raise Elsewhere(dict(asked, key=key, testing=dict(self.session.testing) if self.session.testing else None))
        came = self.came[key]
        for name, data in came["files"].items():
            os.makedirs(os.path.dirname(os.path.join(copy, name)), exist_ok=True)
            with open(os.path.join(copy, name), "wb") as f:
                f.write(base64.b64decode(data))
        for name in came["gone"]:
            os.unlink(os.path.join(copy, name))
        return Ran(came["code"], base64.b64decode(came["output"]), came["seconds"], late=came["late"])


class Demo:
    """What the page talks to: first the recorded agent's shop, then a fresh one for each task that a visitor gives to a live agent."""

    def __init__(self, base, recorded):
        self.base, self.asked, self.opinion = base, None, recorded["judge"]
        self.world = World(base, self._judge)
        self.world.again(recorded["calls"])

    def _judge(self, message):
        self.asked = message
        return self.opinion or {"summary": "", "changes": []}

    def page(self, path, body):
        if path == "/demo/fresh":
            self.opinion = None
            core.let_go(self.world.s.dir)
            shutil.rmtree(self.base)
            self.world = World(self.base, self._judge)
            return {}
        if path == "/demo/message":  # what the live judge has to look at
            self.opinion = None
            self.world.s.advise()
            self.world.s.advice = None
            return self.asked
        if path == "/demo/judged":
            self.opinion = body["said"]
            return {}
        return self.world.page(path, body)

    def ask(self, path, body, came=()):
        """One request of the page: {"ok": the answer}, or {"program": what has to run first}. came: what the programs of this request did."""
        self.world.elsewhere.came = {x["key"]: x for x in came}
        try:
            return {"ok": self.page(path, body)}
        except Elsewhere as e:
            self.world.s._program = None  # it starts again when the page asks again
            return {"program": e.args[0]}


class World:
    def __init__(self, base, judge=None):
        """judge(message) gives the opinion on the changes."""
        self.home, self.ws = os.path.join(base, ".rehearse"), os.path.join(base, "shop")
        for d in (self.home, self.ws):
            os.makedirs(d)
        os.environ.update(REHEARSE_HOME=self.home, REHEARSE_EMAIL_DIR=os.path.join(base, "outbox"), REHEARSE_NO_UPDATE_CHECK="1")
        for name, text in FILES.items():
            with open(os.path.join(self.ws, name), "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
        self.db = os.path.join(self.ws, "shop.db")
        self._sql("CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT, email TEXT)",
                  "CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER, item TEXT, total_cents INTEGER, status TEXT)",
                  "INSERT INTO customers VALUES (1, 'Ada Lovelace', 'ada@example.com'), (2, 'Grace Hopper', 'grace@example.com'), "
                  "(3, 'Alan Turing', 'alan@example.com')",
                  "INSERT INTO orders VALUES (1042, 1, 'Desk lamp', 4000, 'damaged'), (1043, 2, 'Notebook', 2500, 'late'), "
                  "(1044, 3, 'Kettle and tea tin', 4990, 'delivered')")
        with open(os.path.join(self.home, "rules.json"), "w", encoding="utf-8") as f:
            json.dump({"rules": RULES, "judge": {"command": ["the judge"]}}, f)

        from rehearse import grace, hooks, plans, running, session, wall
        self.elsewhere = SecondPython()
        if sys.platform == "emscripten":
            wall.system, wall.problem, wall.run = lambda: "browser", lambda: "", self.elsewhere.run
            running.threading = types.SimpleNamespace(Event=threading.Event, RLock=threading.RLock, Thread=AtOnce)
            import concurrent.futures
            concurrent.futures.ThreadPoolExecutor = InTurn
            for name, module in list(sys.modules.items()):
                if name.startswith("rehearse.") and hasattr(module, "ThreadPoolExecutor"):
                    module.ThreadPoolExecutor = InTurn
        self.desk = Helpdesk()
        for name, module in list(sys.modules.items()):  # what would go out to the internet goes to the pretend helpdesk
            if name.startswith("rehearse.") and getattr(module, "fetch", None) is not None:
                module.fetch = self.desk
        session.Session._points_at_review = lambda *a: None  # it looks names up, and there is no review server here
        plans.current = lambda *a, **k: "team"  # the plan this demo shows
        grace.USUAL = 30  # short enough to watch it
        run = hooks._run
        hooks._run = lambda hook, message, *a: (True, json.dumps(judge(message))) if hook.get("command") == ["the judge"] else run(hook, message, *a)
        self.s = session.Session(home=self.home, workspace=self.ws, sqlite=self.db, new=True, start_review=False, watch_outside=False,
                                 log=lambda m: None)
        self.elsewhere.session = self.s
        self.s._scan_baseline()

    def _sql(self, *statements):
        c = sqlite3.connect(self.db)
        for x in statements:
            c.execute(x)
        c.commit()
        c.close()

    def call(self, tool, arguments):
        """What the agent asks Rehearse, and what Rehearse answers it."""
        try:
            said = self.s.call(tool, arguments)
        except Exception as e:  # noqa: BLE001 - the agent is told
            return "error: %s" % e
        return "\n".join(x.get("text", "") for x in said["content"])

    def again(self, calls):
        """Put a recorded agent's requests to Rehearse again. The placeholders are new each time, so later requests get the new ones."""
        new = {}
        for c in calls:
            text = TOKEN.sub(lambda m: new.get(m.group(0), m.group(0)), json.dumps(c["arguments"]))
            self.elsewhere.recorded = c.get("ran")
            said = self.call(c["tool"], json.loads(text))
            self.elsewhere.recorded = None
            for old, now in zip(TOKEN.findall(c["said"]), TOKEN.findall(said)):
                new.setdefault(old, now)

    def page(self, path, body):
        """The review page's requests, answered as rehearse/review.py does."""
        s, ids = self.s, lambda k: [str(x) for x in body.get(k) or []]
        if path == "/api/changes":
            s.tick()  # a web page has no clock of its own that runs meanwhile
            return s.changes()
        if path == "/api/check":
            return s.check()
        if path == "/api/apply":
            return s.apply(ids("ids"), ids("accept"), ids("force"), request=body.get("request"), seen=body.get("seen"), tests=body.get("tests") or (), wait=body.get("wait"))
        if path == "/api/stop":
            return s.call_off(ids("ids") or None)
        if path == "/api/hurry":
            return s.hurry()
        if path.startswith("/api/run?n="):
            return s.run_output(int(path.partition("=")[2]))
        if path == "/api/discard":
            return s.discard(ids("ids"))
        if path == "/api/undo":
            return s.keep() if body.get("keep") else s.undo(ids("ids"))
        if path == "/api/advise":
            return s.advise()
        if path == "/api/whatif":
            return {"outcome": s.whatif(body.get("assume"))}
        if path == "/demo/call":  # the live agent
            return {"said": self.call(body["tool"], body["arguments"])}
        if path == "/demo/refund":  # the visitor plays the agent
            return {"said": self.call("http_request", {"method": "POST", "url": "https://%s/refunds" % HOST,
                                                       "body": {"amount": body["amount"], "currency": "usd", "order": 1044}})}
        if path == "/demo/world":  # somebody else works in the shop meanwhile
            with open(os.path.join(self.ws, "notes.md"), "r+", encoding="utf-8", newline="\n") as f:
                text = f.read()
                f.seek(0)
                f.write(text.replace("## Done\n", "## Done\n- Alan Turing: kettle delivered (added by a colleague)\n", 1))
            self._sql("UPDATE orders SET total_cents = 3500 WHERE id = 1042")
            return {}
        return {"error": "not in this demo"}
