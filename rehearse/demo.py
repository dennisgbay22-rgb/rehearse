"""`rehearse demo`: a made-up support task, done by a scripted agent through Rehearse, ready for you to review.

Everything is local: a pretend helpdesk and payments service on 127.0.0.1, a folder, a SQLite database and an outbox
folder for email. Nothing leaves your computer.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler

from .core import TOKEN_RE, NoLookupHTTPServer
from .mcpclient import MCPClient, result_text

NOTES = """# Support notes

## Open cases
- Ada Lovelace (ada@example.com): order 1042 arrived damaged. She wants her $40.00 back.
- Grace Hopper (grace@example.com): asked when order 1043 ships.

## Done
"""


class Helpdesk:
    """A pretend ticketing and payments service."""

    def __init__(self, say, port=0):
        self.say = say
        self.tickets, self.refunds, self.seen = {}, {}, {}
        self.lock = threading.Lock()
        desk = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj, location=None):
                data = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                if location:
                    self.send_header("Location", location)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                parts = self.path.strip("/").split("/")
                with desk.lock:
                    if parts == ["tickets"]:
                        return self._send(200, list(desk.tickets.values()))
                    if len(parts) == 2 and parts[0] == "tickets" and parts[1] in desk.tickets:
                        return self._send(200, desk.tickets[parts[1]])
                return self._send(404, {"error": "not found"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                key = self.headers.get("Idempotency-Key")
                with desk.lock:
                    if key and key in desk.seen:
                        desk.say("helpdesk: the same request came again (Idempotency-Key %s); not done twice" % key)
                        code, obj, loc = desk.seen[key]
                        return self._send(code, obj, loc)
                    if self.path == "/tickets":
                        n = str(101 + len(desk.tickets))
                        url = "%s/tickets/%s" % (desk.url, n)
                        obj = {"id": int(n), "url": url, "title": body.get("title"), "customer": body.get("customer"),
                               "status": "open"}
                        desk.tickets[n] = obj
                        desk.say("helpdesk: created ticket %s (%s)" % (n, body.get("title")))
                        result = (201, obj, url)
                    elif self.path == "/refunds":
                        rid = "re_%d" % (7001 + len(desk.refunds))
                        obj = {"id": rid, "amount": body.get("amount"), "currency": body.get("currency"),
                               "ticket": body.get("ticket"), "status": "succeeded"}
                        desk.refunds[rid] = obj
                        desk.say("helpdesk: refunded %s %.2f for ticket %s (refund %s)" % (
                            str(body.get("currency", "")).upper(), (body.get("amount") or 0) / 100,
                            body.get("ticket"), rid))
                        result = (201, obj, None)
                    else:
                        return self._send(404, {"error": "not found"})
                    if key:
                        desk.seen[key] = result
                return self._send(*result)

        self.httpd = NoLookupHTTPServer(("127.0.0.1", port), Handler)
        self.httpd.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


def make_world(base):
    ws = os.path.join(base, "workspace")
    os.makedirs(ws, exist_ok=True)
    with open(os.path.join(ws, "notes.md"), "w", encoding="utf-8", newline="\n") as f:  # the same bytes on every OS
        f.write(NOTES)
    db = os.path.join(ws, "shop.db")
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT, email TEXT, status TEXT, ticket TEXT);
        CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER, total_cents INTEGER, status TEXT);
        INSERT INTO customers VALUES (1, 'Ada Lovelace', 'ada@example.com', 'waiting', NULL),
                                     (2, 'Grace Hopper', 'grace@example.com', 'waiting', NULL),
                                     (3, 'Alan Turing', 'alan@example.com', 'ok', NULL);
        INSERT INTO orders VALUES (1042, 1, 4000, 'damaged'), (1043, 2, 2500, 'packing');
    """)
    conn.commit()
    conn.close()
    return ws, db


def run(args):
    home_root = os.environ.get("REHEARSE_HOME") or os.path.join(os.path.expanduser("~"), ".rehearse")
    base = os.path.abspath(args.dir or os.path.join(home_root, "demo-" + time.strftime("%Y%m%d-%H%M%S")))
    if os.path.exists(os.path.join(base, "workspace")):
        print("rehearse: %s already has a demo in it; give another --dir" % base, file=sys.stderr)
        return 1
    os.makedirs(base, exist_ok=True)
    say_lock = threading.Lock()

    def say(msg=""):
        with say_lock:
            print(msg, flush=True)

    desk = Helpdesk(say)
    ws, db = make_world(base)
    outbox = os.path.join(base, "outbox")
    env = os.environ.copy()
    env.update({"REHEARSE_HOME": os.path.join(base, "home"), "REHEARSE_EMAIL_DIR": outbox,
                "REHEARSE_NO_UPDATE_CHECK": "1",  # the demo talks to nothing beyond this computer
                "PYTHONPATH": os.pathsep.join(filter(None, [os.path.dirname(os.path.dirname(
                    os.path.abspath(__file__))), env.get("PYTHONPATH")]))})
    log = open(os.path.join(base, "rehearse.log"), "ab")
    client = MCPClient([sys.executable, "-m", "rehearse", "serve", "--workspace", ws, "--sqlite", db, "--new"],
                       env=env, stderr=log)
    try:
        client.start()

        scripted_agent(client, desk.url, say)
        say()
        say(result_text(client.call("rehearse_status", {})))
        info = None
        for _ in range(100):
            try:
                with open(os.path.join(base, "home", "current.json"), "rb") as f:
                    info = json.loads(f.read().decode("utf-8"))
                break
            except (OSError, ValueError):
                time.sleep(0.1)
        if not info:
            say("Could not find the review page; see %s" % os.path.join(base, "rehearse.log"))
            return 1
        say()
        say("Nothing has happened for real yet: no ticket, no refund, no email, and the notes and database are "
            "unchanged. Review the changes here:")
        say("  " + info["url"])
        say()
        say("Things to try on that page:")
        say("  Untick the ticket (#1). Everything that uses its result unticks with it.")
        say("  Before you apply, edit %s in any editor, or run" % os.path.join(ws, "notes.md"))
        say("    sqlite3 \"%s\" \"UPDATE orders SET total_cents = 5000 WHERE id = 1042\"" % db)
        say("  and Rehearse stops and shows you what changed.")
        say("  Apply, and watch the placeholders turn into the real ticket link and refund number.")
        say()
        say("Afterwards look in %s and %s. Press Ctrl+C here to finish." % (ws, outbox))
        say()
        if not args.no_open:
            try:
                webbrowser.open(info["url"])
            except Exception:  # noqa: BLE001
                pass
        seen = set()
        while True:
            time.sleep(0.5)
            if os.path.isdir(outbox):
                for name in sorted(os.listdir(outbox)):
                    if name not in seen:
                        seen.add(name)
                        say("outbox: email saved as %s" % os.path.join(outbox, name))
    except KeyboardInterrupt:
        say()
        return 0
    finally:
        client.close()
        log.close()


def scripted_agent(client, desk_url, say=print):
    """The made-up support task, done through Rehearse over MCP, as an agent would."""
    def call(tool, arguments, show):
        res = client.call(tool, arguments)
        text = result_text(res)
        first = text.strip().splitlines()[0] if text.strip() else ""
        say("  %-14s %s" % (tool, show))
        say("  %-14s %s" % ("", ("error: " if res.get("isError") else "") + first[:110]))
        return text

    say("A scripted agent is working on this task, through Rehearse:")
    say('  "Refund Ada for her damaged order, tell her, and update the notes and the shop database."')
    say("")
    call("read_file", {"path": "notes.md"}, "notes.md")
    call("sql", {"sql": "SELECT id, name, email FROM customers WHERE name LIKE ?", "params": ["Ada%"]},
         "find Ada")
    call("sql", {"sql": "SELECT id, total_cents, status FROM orders WHERE id = ?", "params": [1042]},
         "look up order 1042")
    text = call("http_request", {"method": "POST", "url": desk_url + "/tickets",
                                 "body": {"title": "Refund for damaged order 1042",
                                          "customer": "ada@example.com"}}, "POST /tickets")
    ticket = TOKEN_RE.search(text).group(0)
    text = call("http_request", {"method": "POST", "url": desk_url + "/refunds",
                                 "body": {"amount": 4000, "currency": "usd", "order": 1042,
                                          "ticket": ticket + ".id"}}, "POST /refunds (uses the ticket)")
    refund = TOKEN_RE.search(text).group(0)
    call("sql", {"sql": "UPDATE orders SET status = 'refunded' WHERE id = ?", "params": [1042]},
         "mark order 1042 refunded")
    call("sql", {"sql": "UPDATE customers SET status = ?, ticket = ? WHERE id = ?",
                 "params": ["refunded", ticket + ".url", 1]}, "save the ticket link on Ada's record")
    call("edit_file", {"path": "notes.md",
                       "old_text": "- Ada Lovelace (ada@example.com): order 1042 arrived damaged. She wants "
                                   "her $40.00 back.\n", "new_text": ""}, "notes.md: close Ada's case")
    call("edit_file", {"path": "notes.md", "old_text": "## Done\n",
                       "new_text": "## Done\n- Ada Lovelace: refunded $40.00 for order 1042 (refund %s, "
                                   "ticket %s.url)\n" % (refund, ticket)}, "notes.md: record what was done")
    call("send_email", {"to": "ada@example.com", "subject": "Your refund for order 1042",
                        "body": "Hi Ada,\n\nSorry your order arrived damaged. We have refunded $40.00 "
                                "(refund %s).\nYou can follow your case here: %s.url\n\nBest wishes,\n"
                                "The support team" % (refund, ticket)}, "email Ada")
    call("send_email", {"to": "manager@example.com", "subject": "Large refund needs a look",
                        "body": "Refund %s for order 1042 is over $100." % refund,
                        "when": "%s.amount > 10000" % refund}, "tell the manager, only if over $100")
