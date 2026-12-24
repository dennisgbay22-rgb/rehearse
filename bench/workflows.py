"""Three everyday jobs, done directly and then through Rehearse: how long each takes, and whether the result is the same.

    python bench/workflows.py                    # the Rehearse in this folder
    python bench/workflows.py --exe rehearse     # the one that is installed
    python bench/workflows.py --times 10 --json out.json

Everything stays on this computer: a web service that takes 100 ms to answer, an SQLite database, files, and a folder
for emails. The agent's steps are written out below, so no model is involved and the times are the tools' own. A real
agent also spends seconds thinking between steps, with or without Rehearse.
"""
import argparse
import email
import email.policy
import json
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))
AWAY = 0.1  # how long the web service takes to answer


# ---- the three jobs -------------------------------------------------------------------------------------------------

def refund(do):
    """Support: refund a customer, and tell everyone who needs to know."""
    do.read("refund-policy.md")
    (who, amount, payment), = do.sql("SELECT email, amount, payment FROM orders WHERE id = ?", [1042])
    do.get("/payments/" + payment)
    refund_id = do.post("/refunds", {"payment": payment, "amount": amount}, "id")
    do.sql("UPDATE orders SET status = 'refunded', refund = ? WHERE id = ?", [refund_id, 1042])
    do.sql("INSERT INTO log (what) VALUES (?)", ["Refund %s for order 1042" % refund_id])
    do.post("/messages", {"channel": "#refunds", "text": "Order 1042 refunded: %s" % refund_id}, "id")
    do.email(who, "Your refund", "Your refund is on its way. Its number is %s." % refund_id)
    do.write("notes/1042.md", "# Order 1042\n\nRefunded in full, refund %s.\n" % refund_id)


def rename(do):
    """Engineering: rename a function in sixty files, open a ticket, and link to it."""
    for i in range(60):
        path = "src/part%02d.py" % i
        do.write(path, do.read(path).replace("fetch_all(", "fetch_rows("))
    ticket = do.post("/tickets", {"title": "fetch_all is now fetch_rows"}, "url")
    do.write("CHANGELOG.md", do.read("CHANGELOG.md") + "- `fetch_all` is now `fetch_rows`: %s\n" % ticket)
    do.post("/messages", {"channel": "#code", "text": "Please review " + ticket}, "id")


def reminders(do):
    """Finance: remind two hundred customers in the database, and open a case and send an email for the forty oldest."""
    rows = do.sql("SELECT id, email, days FROM invoices WHERE paid = 0 ORDER BY id")
    report = ["invoice,days,case"]
    for number, who, days in rows:
        do.sql("UPDATE invoices SET reminded = reminded + 1 WHERE id = ?", [number])
        if days > 90:
            case = do.post("/cases", {"invoice": number, "days": days}, "id")
            do.sql("UPDATE invoices SET case_id = ? WHERE id = ?", [case, number])
            do.email(who, "Invoice %d" % number, "Invoice %d is %d days late. Your case is %s." % (number, days, case))
            report.append("%d,%d,%s" % (number, days, case))
    do.write("reports/overdue.csv", "\n".join(report) + "\n")


def payment_moved(place):
    place.api.refunded = True  # a colleague has just refunded it by hand


def file_moved(place):
    with open(os.path.join(place.ws, "src", "part07.py"), "a", encoding="utf-8") as f:
        f.write("# a colleague's change\n")


def invoice_moved(place):
    with place.db() as db:
        db.execute("UPDATE invoices SET paid = 1 WHERE id = 17")


JOBS = [("Refund a customer", refund, payment_moved), ("Rename a function in 60 files", rename, file_moved),
        ("Remind 200 customers", reminders, invoice_moved)]


# ---- the world they work in -----------------------------------------------------------------------------------------

class API:
    """A web service 100 ms away that hands out ids and remembers what it was asked to do."""

    def __init__(self):
        self.done, self.refunded, self.lock = [], False, threading.Lock()
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                time.sleep(AWAY)
                self.answer(200, {"id": self.path.rsplit("/", 1)[1], "amount": 120, "refunded": api.refunded})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                time.sleep(AWAY)
                with api.lock:
                    api.done.append([self.path, body])
                    number = "%s_%d" % (self.path.strip("/")[:4], 9000 + len(api.done))
                self.answer(201, {"id": number, "url": "https://example.com/" + number})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class Place:
    """A fresh folder, database, web service and outbox."""

    def __init__(self):
        self.base = tempfile.mkdtemp(prefix="rehearse-workflows-")
        self.ws, self.mail = os.path.join(self.base, "work"), os.path.join(self.base, "mail")
        os.makedirs(os.path.join(self.ws, "src"))
        os.makedirs(self.mail)
        files = {"refund-policy.md": "Refund within 30 days, in full.\n", "CHANGELOG.md": "# Changes\n\n"}
        for i in range(60):
            files["src/part%02d.py" % i] = "from store import fetch_all\n\n\ndef part%d():\n    return fetch_all(%d)\n" % (i, i) \
                + "\n# more of the file\n" * 40
        for name, text in files.items():
            with open(os.path.join(self.ws, *name.split("/")), "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
        with self.db() as db:
            db.executescript("""CREATE TABLE orders (id INTEGER PRIMARY KEY, email, amount, payment, status, refund);
                CREATE TABLE log (id INTEGER PRIMARY KEY, what);
                CREATE TABLE invoices (id INTEGER PRIMARY KEY, email, days, paid DEFAULT 0, reminded DEFAULT 0, case_id);
                INSERT INTO orders VALUES (1042, 'ada@example.com', 120, 'pay_1042', 'paid', NULL);""")
            db.executemany("INSERT INTO invoices (id, email, days) VALUES (?, ?, ?)",
                           [(i, "customer%d@example.com" % i, 120 if i % 5 == 0 else 30) for i in range(1, 201)])
        self.api = API()

    def db(self):
        db = sqlite3.connect(os.path.join(self.ws, "app.db"))

        class Closing:
            def __enter__(self):
                return db

            def __exit__(self, *e):
                db.commit()
                db.close()
        return Closing()

    def state(self):
        """Everything the job could have changed, to compare: files, rows, requests and emails."""
        files, mails = {}, []
        for folder, _, names in os.walk(self.ws):
            for name in names:
                if not name.startswith("app.db"):
                    p = os.path.join(folder, name)
                    with open(p, encoding="utf-8", newline="") as f:
                        files[os.path.relpath(p, self.ws).replace(os.sep, "/")] = f.read()
        with self.db() as db:
            rows = {t: db.execute("SELECT * FROM %s ORDER BY id" % t).fetchall() for t in ("orders", "log", "invoices")}
        for name in os.listdir(self.mail):
            with open(os.path.join(self.mail, name), "rb") as f:
                m = email.message_from_binary_file(f, policy=email.policy.default)
            mails.append((m["To"], m["Subject"], m.get_content().strip()))
        return {"files": files, "rows": rows, "requests": list(self.api.done), "emails": sorted(mails)}

    def close(self):
        self.api.server.shutdown()
        self.api.server.server_close()
        shutil.rmtree(self.base, ignore_errors=True)


# ---- the two ways of doing them -------------------------------------------------------------------------------------

class Directly:
    def __init__(self, place):
        self.place, self.mails = place, 0
        self.db = sqlite3.connect(os.path.join(place.ws, "app.db"))

    def read(self, path):
        with open(os.path.join(self.place.ws, path), encoding="utf-8", newline="") as f:
            return f.read()

    def write(self, path, text):
        p = os.path.join(self.place.ws, path)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(text)

    def sql(self, sql, params=()):
        rows = self.db.execute(sql, params).fetchall()
        self.db.commit()
        return rows

    def request(self, method, path, body=None):
        r = urllib.request.Request(self.place.api.url + path, method=method, headers={"Content-Type": "application/json"},
                                   data=None if body is None else json.dumps(body).encode())
        with DIRECT.open(r, timeout=30) as answer:
            return json.loads(answer.read())

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, body, field):
        return self.request("POST", path, body)[field]

    def email(self, to, subject, body):
        m = email.message.EmailMessage()
        m["To"], m["Subject"] = to, subject
        m.set_content(body)
        self.mails += 1
        with open(os.path.join(self.place.mail, "%d.eml" % self.mails), "wb") as f:
            f.write(bytes(m))

    def close(self):
        self.db.close()


class ThroughRehearse:
    """The same steps as calls to `rehearse serve`, over MCP, as an agent app makes them."""

    def __init__(self, place, exe):
        self.place, self.id, self.home = place, 0, os.path.join(place.base, "home")
        env = dict(os.environ, REHEARSE_HOME=self.home, REHEARSE_EMAIL_DIR=place.mail, REHEARSE_NO_UPDATE_CHECK="1")
        if exe is None:
            env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
        self.process = subprocess.Popen(
            (exe or [sys.executable, "-m", "rehearse"]) + ["serve", "--workspace", place.ws, "--sqlite",
                                                           os.path.join(place.ws, "app.db")],
            env=env, cwd=place.ws, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                "clientInfo": {"name": "workflows", "version": "1"}})
        self.process.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        self.process.stdin.flush()

    def rpc(self, method, params):
        self.id += 1
        self.process.stdin.write((json.dumps({"jsonrpc": "2.0", "id": self.id, "method": method, "params": params}) + "\n").encode())
        self.process.stdin.flush()
        while True:
            message = json.loads(self.process.stdout.readline())
            if message.get("id") == self.id:
                return message["result"]

    def call(self, tool, **args):
        result = self.rpc("tools/call", {"name": tool, "arguments": args})
        text = "".join(c.get("text", "") for c in result["content"])
        if result.get("isError"):
            raise RuntimeError("%s: %s" % (tool, text[:300]))
        return text

    def read(self, path):
        return self.call("read_file", path=path)

    def write(self, path, text):
        self.call("write_file", path=path, content=text)

    def sql(self, sql, params=()):
        text = self.call("sql", sql=sql, params=list(params))
        return json.loads(text.split("\n")[0])["rows"] if sql.startswith("SELECT") else None

    def get(self, path):
        return self.call("http_request", method="GET", url=self.place.api.url + path)

    def post(self, path, body, field):
        text = self.call("http_request", method="POST", url=self.place.api.url + path, body=body)
        return "%s.%s" % (text[text.index("rh-"):][:11], field)  # the placeholder, copied like any id

    def email(self, to, subject, body):
        self.call("send_email", to=to, subject=subject, body=body)

    def review(self, path, body=None):
        with open(os.path.join(self.home, "current.json"), encoding="utf-8") as f:
            info = json.load(f)
        r = urllib.request.Request("http://127.0.0.1:%d%s" % (info["port"], path), data=None if body is None else json.dumps(body).encode(),
                                   headers={"X-Rehearse-Key": info["key"], "Content-Type": "application/json"})
        with DIRECT.open(r, timeout=300) as answer:
            return json.loads(answer.read())

    def approve(self):
        """What the review page sends when someone approves everything."""
        ids = [u["id"] for u in self.review("/api/changes")["units"]]
        return self.review("/api/apply", {"ids": ids, "accept": [], "force": []}), len(ids)

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(15)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.process.stdout.close()


def clock(fn, *args):
    t = time.perf_counter()
    out = fn(*args)
    return time.perf_counter() - t, out


def measure(job, moved, exe, times):
    direct, agent, approval, same, early, changes = [], [], [], True, 0, 0
    for _ in range(times):
        a, b = Place(), Place()
        do = Directly(a)
        try:
            direct.append(clock(job, do)[0])
        finally:
            do.close()
        before, do = b.state(), ThroughRehearse(b, exe)
        try:
            agent.append(clock(job, do)[0])
            early += b.state() != before
            seconds, (report, changes) = clock(do.approve)
            approval.append(seconds)
            if report.get("problems") or report.get("stopped") or len(report["applied"]) != changes:
                raise RuntimeError("the approval went wrong: %s" % json.dumps(report)[:400])
        finally:
            do.close()
        same = same and a.state() == b.state()
        a.close()
        b.close()
    c = Place()  # once more, and now something it relied on changes before anyone approves
    do = ThroughRehearse(c, exe)
    try:
        job(do)
        moved(c)
        before = c.state()
        report, _ = do.approve()
        noticed = bool(report.get("problems")) and c.state() == before
    finally:
        do.close()
        c.close()
    m = statistics.median
    return {"changes": changes, "direct_s": round(m(direct), 2), "agent_s": round(m(agent), 2), "approval_s": round(m(approval), 2),
            "same_result": same, "happened_before_approval": early, "noticed_a_change": noticed}


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--exe", help="the rehearse command to measure, instead of the code in this folder")
    p.add_argument("--times", type=int, default=5, help="how often to do each job (default 5); the median is shown")
    p.add_argument("--json", help="also write the figures to this file")
    args = p.parse_args()
    print("%-30s %7s %9s %14s %9s  %-11s %-15s %s" % ("", "changes", "directly", "agent's part", "approval", "same result",
                                                     "before approval", "noticed a change"))
    results = {}
    for name, job, moved in JOBS:
        r = results[name] = measure(job, moved, [args.exe] if args.exe else None, args.times)
        print("%-30s %7d %7.2f s %12.2f s %7.2f s  %-11s %-15s %s" % (
            name, r["changes"], r["direct_s"], r["agent_s"], r["approval_s"], "yes" if r["same_result"] else "NO",
            "nothing" if not r["happened_before_approval"] else "SOMETHING", "yes, did nothing" if r["noticed_a_change"] else "NO"), flush=True)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=1)
    return 0 if all(r["same_result"] and r["noticed_a_change"] and not r["happened_before_approval"] for r in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
