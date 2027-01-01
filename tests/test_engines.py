"""OPA and Cedar: what they are asked, what their answers mean, and that nothing gets through when they don't answer. With the real programs where
they are (REHEARSE_TEST_ENGINES names their folder), and with stand-ins that answer in the same form everywhere else."""
import http.server
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest

from helpers import ROOT, RehearseCase

sys.path.insert(0, ROOT)

import test_github  # noqa: E402
from rehearse import engines, rules  # noqa: E402

REAL = os.environ.get("REHEARSE_TEST_ENGINES") or ""
OPA, CEDAR = (shutil.which(x, path=REAL + os.pathsep + os.environ.get("PATH", "")) for x in ("opa", "cedar"))

REGO = """package rehearse

default decision := {"decision": "ask"}

decision := {"decision": "deny", "reason": "Pay is for HR only"} if {
	input.resource.type == "Table"
	input.resource.id == "salaries"
} else := {"decision": "allow"} if {
	input.action == "web:POST"
	input.resource.id == "127.0.0.1"
	input.context.args.amount <= 50
} else := {"decision": "escalate", "reason": "large", "approvers": ["finance@acme.com"]} if {
	input.action == "web:POST"
	input.context.args.amount > 500
}
"""
CEDAR_POLICY = """@id("small tickets")
permit(principal, action == Action::"web:POST", resource == Website::"127.0.0.1") when { context.args has amount && context.args.amount <= 50 };
@id("no salaries")
forbid(principal, action, resource == Table::"salaries");
@id("no large ones")
forbid(principal, action == Action::"web:POST", resource) when { context.args.amount > 500 };
"""


class Questions(unittest.TestCase):
    def asked(self, kind, payload, **more):
        return engines.questions(rules.facts_of(kind, payload, "support", {"carries": ["sql:customers"], "outside": []}), more)

    def test_each_part_is_asked_about_by_itself(self):
        q = self.asked("web", {"method": "POST", "url": "https://api.stripe.com/v1/refunds", "headers": {}, "body": {"amount": 50, "note": None}}, change=3)
        self.assertEqual(len(q), 1)
        self.assertEqual((q[0]["principal"], q[0]["action"], q[0]["resource"]), ({"type": "Agent", "id": "support"}, "web:POST", {"type": "Website", "id": "api.stripe.com"}))
        c = q[0]["context"]
        self.assertEqual((c["path"], c["args"], c["change"], c["unknown"], c["carries"]), ("/v1/refunds", {"amount": 50, "note": None}, 3, [], ["sql", "sql:customers"]))
        q = self.asked("db", {"database": "/x.db", "statements": [{"kind": "write", "sql": "DELETE FROM a", "rowcount": 2}, {"kind": "write", "sql": "INSERT INTO b SELECT * FROM c", "rowcount": 1}]})
        self.assertEqual([(x["action"], x["resource"]["id"]) for x in q], [("sql:delete", "a"), ("sql:insert", "b"), ("sql:insert", "c")])
        self.assertEqual((q[0]["context"]["rows"], q[0]["context"]["whole_table"]), (2, True))
        q = self.asked("email", {"to": ["Ada <ada@acme.com>"], "cc": ["b@x.com"], "bcc": [], "subject": "s", "body": "b"})
        self.assertEqual([x["resource"] for x in q], [{"type": "Address", "id": "ada@acme.com"}, {"type": "Address", "id": "b@x.com"}])
        self.assertEqual(self.asked("tool", {"server": "crm", "tool": "add", "args": {"a": 1}})[0]["resource"]["id"], "crm.add")
        for payload, action in (({"path": "a", "base": None, "final_blob": "x"}, "files:create"), ({"path": "a", "base": "y", "final_blob": "x"}, "files:edit"), ({"path": "a", "base": "y", "final_blob": None}, "files:delete")):
            self.assertEqual(self.asked("file", payload)[0]["action"], action)

    def test_what_isn_t_known_is_left_out_and_named(self):
        q = self.asked("web", {"method": "POST", "url": "https://api.acme.com/x?a=1&a=2", "headers": {}, "body": {"amount": "rh-abcdefgh.total", "to": {"id": "rh-abcdefgh"}}})[0]["context"]
        self.assertEqual(q["unknown"], ["args.a", "args.amount", "args.to.id"])
        self.assertNotIn("a", q["args"])
        q = self.asked("db", {"database": "/x.db", "statements": [{"kind": "write", "sql": "CALL f()", "rowcount": None}]})[0]
        self.assertEqual((q["resource"]["id"], q["context"]["unknown"]), ("?", ["rows", "tables"]))

    def test_what_an_answer_means(self):
        for said, do in ((None, "ask"), (True, "allow"), (False, "ask"), ("allow", "allow"), ("Deny", "block"), ({"decision": "escalate"}, "ask"), ({"allow": True}, "allow"), ({"allow": False}, "ask"),
                         ({"allow": True, "deny": []}, "allow"), ({"allow": True, "deny": ["no"]}, "block"), ({"deny": {"x": "no"}}, "block"), ({"decision": "allow", "deny": ["no"]}, "block"),
                         ({"allow": True, "approvals": 2}, "ask"), ({"reason": "look"}, "ask")):
            self.assertEqual(engines.understood(said).do, do, said)
        self.assertEqual(engines.understood({"deny": ["no", "never"]}).why, "no; never")
        for wrong in (3, [], "maybe", {"decision": 1}, {"decision": "ok"}, {"allowed": True}, {"allow": True, "approvers": "ada"}, {"decision": "ask", "approvals": 0}):
            with self.assertRaises(engines.PolicyError, msg=wrong):
                engines.understood(wrong)

    def test_settings_that_can_t_be_meant(self):
        for good in ({"opa": "http://localhost:8181/v1/data/x"}, {"opa": "https://opa.acme.com/v1/data/x", "most": "5/day"}, {"opa": "policy", "query": "data.x.y"}, {"cedar": "p.cedar", "enforce": False},
                     {"cedar": "p.cedar", "most": "5/day", "total": {"args.amount": "500/day"}}):
            rules.settings({"policy": good}, "x")
        for wrong in ({}, {"opa": "a", "cedar": "b"}, {"opa": "policy"}, {"opa": "http://opa.acme.com/v1/data/x"}, {"opa": "https://x.com/v1", "query": "data.x"}, {"opa": "p", "query": "data.x; true"},
                      {"opa": "p", "query": "input"}, {"cedar": "https://x.com/p"}, {"cedar": "p", "query": "data.x"}, {"cedar": "p", "most": "often"}, {"cedar": "p", "enforce": "no"}, {"cedar": "p", "seconds": 0},
                      {"cedar": "p", "total": {"args.amount": "5/day"}}, [], "opa"):
            with self.assertRaises(rules.RuleError, msg=wrong):
                rules.settings({"policy": wrong}, "x")


class Server(http.server.ThreadingHTTPServer):
    """An OPA as a server: a function of the input gives its answer."""
    daemon_threads = True

    def __init__(self):
        box = self
        self.asked, self.says, self.broken, self.revision = [], lambda q: None, None, "r1"

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                q = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["input"]
                box.asked.append(q)
                said = box.says(q)
                out = {"provenance": {"version": "1.0", "bundles": {"acme": {"revision": box.revision}}}}
                if said is not None:
                    out["result"] = said
                data = json.dumps(out).encode() if box.broken is None else b"down"
                self.send_response(box.broken or 200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d/v1/data/rehearse/decision" % self.server_address[1]
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Asked(RehearseCase):
    """In front of a real Rehearse, driven over MCP."""
    policy = {}

    def more_env(self):
        self.server = Server()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        os.makedirs(self.home, exist_ok=True)
        self.write(self.settings())
        return {"PATH": REAL + os.pathsep + os.environ["PATH"]} if REAL else {}

    def settings(self):
        return {"policy": dict({"opa": self.server.url}, **self.policy)}

    def write(self, found):
        with open(os.path.join(self.home, "rules.json"), "w", encoding="utf-8") as f:
            json.dump(found, f)

    def ticket(self, amount):
        return self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "t", "amount": amount})

    def receipt(self):
        with open(os.path.join(self.home, "sessions", self.changes()["session"], "receipt.txt"), encoding="utf-8") as f:
            return f.read()

    def cli(self, *args):
        r = subprocess.run([sys.executable, "-m", "rehearse"] + list(args), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        return r.returncode, r.stdout.decode("utf-8", "replace")


class AServer(Asked):
    policy = {"most": "2/day"}

    def test_it_allows_forbids_or_leaves_it_to_a_person(self):
        self.server.says = lambda q: {"decision": "deny", "reason": "Pay is for HR only"} if q["resource"]["id"] == "orders" else {"decision": "allow"} if q["context"].get("args", {}).get("amount", 99) <= 50 else None
        self.assertIn('The user allowed this in advance (rule "OPA"), so it has happened.', self.ticket(5))
        self.assertIn("Staged as change #2", self.ticket(60))
        text, err = self.tool("sql", sql="UPDATE orders SET status = 'x'")
        self.assertTrue(err)
        self.assertIn('The rule "OPA" doesn\'t allow this: Pay is for HR only. Nothing was staged.', text)
        self.assertIn("has happened", self.ticket(6))
        self.assertIn("Staged as change #4", self.ticket(7))  # two a day
        self.assertEqual([u["rules"] for u in self.changes()["units"] if u["status"] == "staged"], [[], ['The rule "OPA" would allow this, within its limits (2 a day)']])
        self.assertEqual(self.apply()["applied"], ["u2", "u4"])
        self.assertRegex(self.receipt(), r"#2 .*\[rules [a-z2-7-]{14}; OPA acme r1\]")
        self.assertEqual(self.unit(2)["policy"], {"OPA": "acme r1"})
        self.assertEqual(self.server.asked[-1]["context"]["by"]["type"], "person")

    def test_it_comes_with_team_and_a_plan_that_ends_never_takes_a_no_away(self):
        self.server.says = lambda q: {"decision": "deny", "reason": "Not for agents"} if q["resource"]["type"] == "Table" else {"decision": "allow"}
        self.assertIn("has happened", self.ticket(5))
        with open(os.path.join(self.home, "key.json"), encoding="utf-8") as f:
            key = json.load(f)
        with open(os.path.join(self.home, "key.json"), "w", encoding="utf-8") as f:
            json.dump(dict(key, plan="pro"), f)
        self.assertIn("Staged as change #2", self.ticket(6))
        self.assertIn('The rule "OPA" doesn\'t allow this: Not for agents. Nothing was staged.', self.tool("sql", sql="UPDATE orders SET status = 'x'")[0])
        self.write(dict(self.settings(), rules=[{"name": "Small", "on": "web", "do": "allow", "most": "9/day", "when": "args.amount <= 10"}]))
        self.assertIn('The user allowed this in advance (rule "Small"), so it has happened.', self.ticket(7))  # the rules come with Pro
        for words in (("rules",), ("rules", os.path.join(self.home, "rules.json"))):
            code, said = self.cli(*words)
            self.assertEqual(code, 1, said)
            self.assertIn("rehearse: Policies in OPA or Cedar come with the Team plan.", said)

    def test_what_has_changed_its_mind_counts_at_the_approval(self):
        self.ticket(60)
        self.server.says = lambda q: {"deny": ["frozen"]}
        self.assertEqual(self.apply()["problems"]["rules"], 'Nothing was applied. #1: The rule "OPA" doesn\'t allow this: frozen.')
        self.server.says = lambda q: False
        self.assertEqual(self.apply()["applied"], ["u1"])

    def test_without_an_answer_nothing_happens(self):
        self.ticket(60)
        for broken in (500, 404):
            self.server.broken = broken
            self.assertIn("OPA can't be asked, so nothing can happen until it answers: HTTP %d down" % broken, self.apply()["problems"]["rules"])
        self.server.broken = None
        self.server.says = lambda q: {"result": "fine"}
        self.assertIn("its answer has no `decision`, `allow` or `deny`", self.apply()["problems"]["rules"])
        self.server.says = lambda q: True
        text = self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"amount": "%s.id" % self.unit(1)["token"]})
        self.assertIn("Staged as change #2", text)  # it would say yes, but the amount isn't known yet
        self.assertEqual(self.apply()["applied"], ["u1", "u2"])

    def test_it_is_asked_once_more_with_the_real_values(self):
        self.ticket(60)
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"amount": "%s.id" % self.unit(1)["token"]})
        self.server.says = lambda q: "deny" if q["context"]["args"].get("amount") == 500 else "ask"
        report = self.apply()
        self.assertEqual(report["applied"], ["u1"])
        self.assertIn('Not sent: The rule "OPA" doesn\'t allow this.', report["stopped"]["error"])
        self.assertEqual(len(self.api.tickets), 1)

    def test_before_the_agent_reads_something(self):
        """From a database, the web or another tool: that is real at once, so it is asked first. What it has no opinion on is read as always."""
        conn = sqlite3.connect(self.db)
        conn.executescript("CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT); INSERT INTO customers VALUES (1, 'Ada')")
        conn.close()
        self.server.says = lambda q: {"decision": "ask"}
        self.assertIn("HTTP 200", self.ok("http_request", url=self.api.url + "/status"))
        self.assertIn("Ada", self.ok("sql", sql="SELECT * FROM customers"))
        self.assertTrue("PATH" in self.ok("get_environment"))
        asked = [q for q in self.server.asked if q["context"]["reads"]]
        self.assertEqual([(q["action"], q["resource"]) for q in asked], [("web:GET", {"type": "Website", "id": "127.0.0.1"}), ("sql:select", {"type": "Table", "id": "customers"}),
                                                                         ("tools:call", {"type": "Tool", "id": "fake_upstream-py.get_environment"})])
        self.server.says = lambda q: {"decision": "deny", "reason": "Not for agents"} if q["resource"]["id"] in ("customers", "127.0.0.1") or "environment" in q["resource"]["id"] else None
        for name, args in (("http_request", {"url": self.api.url + "/status?again=1"}), ("sql", {"sql": "SELECT name FROM customers"}), ("get_environment", {"note": "again"}),
                           ("sql", {"sql": "SELECT count(*) FROM orders WHERE id IN (SELECT id FROM customers)"}), ("sql", {"sql": "INSERT INTO orders (note) SELECT name FROM customers"})):
            text, err = self.tool(name, **args)
            self.assertTrue(err, text)
            self.assertIn('The rule "OPA" doesn\'t allow this: Not for agents.', text)
        self.assertIn("rows", self.ok("sql", sql="SELECT * FROM orders"))
        self.assertEqual(self.changes()["units"], [])
        self.server.broken = 500
        self.assertIn("OPA can't be asked, so this isn't read until it answers: HTTP 500 down", self.tool("http_request", url=self.api.url + "/status?again=2")[0])

    def test_a_read_that_somebody_has_to_allow(self):
        self.server.says = lambda q: {"decision": "escalate", "reason": "Ask the owner", "approvers": ["ada@acme.com"]} if q["context"]["reads"] else None
        self.assertIn('held back until the user approves it: the rule "OPA" asks for a person: Ask the owner', self.ok("http_request", url=self.api.url + "/status"))
        self.assertIn('the rule "OPA" asks for an approval from ada@acme.com', self.apply()["problems"]["rules"])
        self.assertIn('The rule "OPA" asks for a person: Ask the owner. Rehearse can\'t hold back what a statement reads, so it wasn\'t run.', self.tool("sql", sql="SELECT * FROM orders")[0])

    def test_people_that_it_names(self):
        self.server.says = lambda q: {"decision": "escalate", "approvers": ["finance@acme.com"], "approvals": 2, "reason": "large"}
        self.ticket(600)
        self.assertIn('The rule "OPA" asks for 2 approvals from finance@acme.com', self.unit(1)["rules"][0])
        self.assertIn("asks for 2 approvals from finance@acme.com", self.apply()["problems"]["rules"])

    def test_rules_of_ones_own_and_it_hold_together(self):
        host = "host == '127.0.0.1' and method == 'POST'"
        self.write(dict(self.settings(), rules=[{"name": "Mine", "on": "web", "do": "allow", "most": "9/day", "when": host}, {"name": "Not these", "on": "web", "do": "block", "when": host + " and args.amount == 13"}]))
        self.assertIn("Staged as change #1", self.ticket(5))  # it says nothing, so a person decides
        self.server.says = lambda q: True
        self.assertIn('(rule "Mine")', self.ticket(6))
        self.assertTrue(self.tool("http_request", method="POST", url=self.api.url + "/tickets", body={"amount": 13})[1])

    def test_tried_out_first(self):
        self.write({"policy": {"opa": self.server.url, "most": "5/day", "enforce": False}})
        self.server.says = lambda q: {"decision": "deny", "reason": "no"} if q["context"]["args"].get("amount", 0) > 50 else True
        self.ticket(60)
        self.ticket(5)
        self.assertEqual([u["rules"] for u in self.changes()["units"]], [["OPA is only being tried out. It would forbid this: no"], ["OPA is only being tried out. It would allow this"]])
        self.assertEqual(self.apply()["applied"], ["u1", "u2"])
        code, said = self.cli("rules", "--replay")
        self.assertEqual(code, 0, said)
        self.assertIn("It answers. Its version is acme r1.", said)
        self.assertEqual(said.count("OPA is only being tried out. It would forbid this: no"), 1)
        code, said = self.cli("rules", "--questions")
        self.assertEqual([json.loads(x)["context"]["args"]["amount"] for x in said.strip().split("\n")], [60, 5])
        self.server.broken = 500
        code, said = self.cli("rules")
        self.assertEqual(code, 1)
        self.assertIn("rehearse: OPA can't be asked: HTTP 500 down", said)


class Files(Asked):
    """The programs themselves, with policies in files."""
    kind, text, at = "opa", REGO, {"opa": "policy", "query": "data.rehearse.decision"}

    def settings(self):
        folder = os.path.join(self.home, "policy")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "rehearse.rego"), "w", encoding="utf-8") as f:
            f.write(REGO)
        with open(os.path.join(self.home, "policy.cedar"), "w", encoding="utf-8") as f:
            f.write(CEDAR_POLICY)
        return {"policy": dict(self.at, most="5/day")}

    def setUp(self):
        if not {"opa": OPA, "cedar": CEDAR}[self.kind]:
            (self.fail if REAL else self.skipTest)("there is no %s here" % self.kind)
        super().setUp()

    def test_the_three_answers(self):
        name = engines.NAMES[self.kind]
        self.assertIn('The user allowed this in advance (rule "%s"), so it has happened.' % name, self.ticket(5))
        self.assertIn("Staged as change #2", self.ticket(60))
        conn = sqlite3.connect(self.db)
        conn.execute("CREATE TABLE salaries (who)")
        conn.commit()
        conn.close()
        text, err = self.tool("sql", sql="INSERT INTO salaries VALUES ('x')")
        self.assertTrue(err)
        self.assertIn('The rule "%s" doesn\'t allow this' % name, text)
        self.assertEqual(self.apply()["applied"], ["u2"])
        before = self.unit(2)["policy"][name]
        self.assertRegex(before, r"^[a-z2-7]{4}-[a-z2-7]{4}-[a-z2-7]{4}$")
        code, said = self.cli("rules")
        self.assertIn("It answers. Its version is %s." % before, said)
        with open(os.path.join(self.home, "policy.cedar" if self.kind == "cedar" else "policy/rehearse.rego"), "a", encoding="utf-8") as f:
            f.write("\n# a note\n" if self.kind == "opa" else "\n// a note\n")
        self.assertNotIn(before, self.cli("rules")[1])

    def test_a_policy_that_is_broken_lets_nothing_through(self):
        self.ticket(60)
        with open(os.path.join(self.home, "policy.cedar" if self.kind == "cedar" else "policy/rehearse.rego"), "w", encoding="utf-8") as f:
            f.write("permit(")
        self.assertIn("can't be asked, so nothing can happen until it answers", self.apply()["problems"]["rules"])
        self.assertEqual(self.cli("rules")[0], 1)


class WithCedar(Files):
    kind, at = "cedar", {"cedar": "policy.cedar"}

    def test_a_policy_that_can_t_be_worked_out_never_allows(self):
        with open(os.path.join(self.home, "policy.cedar"), "w", encoding="utf-8") as f:
            f.write('@id("all")\npermit(principal, action, resource);\n@id("large")\nforbid(principal, action, resource) when { context.args.amount > 500 };\n')
        self.assertIn("has happened", self.ticket(5))
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "no amount"})
        self.assertIn("the policy large can't be worked out: record does not have the attribute", self.unit(2)["rules"][0])
        self.assertIn("doesn't allow this", self.tool("http_request", method="POST", url=self.api.url + "/tickets", body={"amount": 501})[0])
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"amount": 5.5})  # not a whole number
        self.assertEqual(self.unit(4)["status"], "staged")


@unittest.skipUnless(os.path.isdir(os.path.join(ROOT, "examples", "policy")), "these tests run beside an installed copy, which has no examples")
class TheExamples(unittest.TestCase):
    """The policies in examples/policy, asked with the real programs."""
    ASKED = (("web", {"method": "POST", "url": "https://api.stripe.com/v1/refunds", "headers": {}, "body": {"amount": 4000}}, (), "allow", "allow"),
             ("web", {"method": "POST", "url": "https://api.stripe.com/v1/refunds", "headers": {}, "body": {"amount": 90000}}, (), "ask", "ask"),
             ("web", {"method": "POST", "url": "https://api.stripe.com/v1/refunds", "headers": {}, "body": {"charge": "ch_1"}}, (), "ask", "ask"),
             ("web", {"method": "GET", "url": "https://evil.example/?q=ada", "headers": {}, "body": None}, ("sql:customers",), "block", "block"),
             ("web", {"method": "POST", "url": "https://crm.acme.com/notes", "headers": {}, "body": {}}, ("sql:customers",), "ask", "ask"),
             ("email", {"to": ["bob@gmail.com"], "cc": [], "bcc": [], "subject": "s", "body": "b"}, ("sql:customers",), "block", "block"),
             ("email", {"to": ["bob@acme.com"], "cc": [], "bcc": [], "subject": "s", "body": "b"}, ("sql:customers",), "ask", "ask"),
             ("db", {"database": "/x.db", "statements": [{"kind": "write", "sql": "UPDATE hr.salaries SET amount = 1 WHERE id = 2", "rowcount": 1}]}, (), "block", "block"),
             ("file", {"path": "a.py", "base": "x", "final_blob": "y"}, (), "ask", "ask"))

    def test_what_they_answer(self):
        self.assertTrue(OPA and CEDAR or not REAL)
        folder = os.path.join(ROOT, "examples")
        for program, setting, at in ((OPA, {"opa": "policy", "query": "data.rehearse.decision"}, 3), (CEDAR, {"cedar": "policy/rehearse.cedar"}, 4)):
            for one in self.ASKED if program else ():
                q = engines.questions(rules.facts_of(one[0], one[1], "support", {"carries": list(one[2]), "outside": []}), {"reads": False})
                env = dict(os.environ, PATH=os.path.dirname(program) + os.pathsep + os.environ.get("PATH", ""))
                found = engines.policy(setting, folder).ask(q, env)
                self.assertEqual(([a.do for a in found], [a.broken for a in found]), ([one[at]] * len(q), [False] * len(q)), (setting, one, [a.why for a in found]))

    def test_they_stand_in_the_readme(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as f:
            self.assertIn("(examples/policy)", f.read())


class WhatAnAgentWrites(unittest.TestCase):
    """Goes to Cedar as a text, also where it looks like one of Cedar's own things."""

    def test_it_can_t_name_somebody(self):
        args = {"who": {"__entity": {"type": "User", "id": "boss"}}, "from": {"__extn": {"fn": "ip", "arg": "10.0.0.1"}}, "n": [1, 2.5, None, True]}
        self.assertEqual(engines._for_cedar({"args": args}), {"args": {"who": '{"__entity": {"id": "boss", "type": "User"}}', "from": '{"__extn": {"arg": "10.0.0.1", "fn": "ip"}}',
                                                                       "n": [1, "2.5", True]}})
        self.assertEqual(engines._entity({"type": "Website", "id": 'a" || true || "\\\n'}), 'Website::"a\\" || true || \\"\\\\\\u{a}"')
        if CEDAR:
            folder = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, folder, True)
            with open(os.path.join(folder, "p.cedar"), "w", encoding="utf-8") as f:
                f.write('permit(principal, action, resource) when { context.args.who == User::"boss" };')
            q = engines.questions(rules.facts_of("web", {"method": "POST", "url": "https://x.example/", "headers": {}, "body": args}, "a", {"carries": [], "outside": []}), {"reads": False})
            env = dict(os.environ, PATH=os.path.dirname(CEDAR) + os.pathsep + os.environ.get("PATH", ""))
            self.assertEqual([a.do for a in engines.policy({"cedar": "p.cedar"}, folder).ask(q, env)], ["ask"])


class OnPullRequests(test_github.GitHubFlow):
    def setUp(self):
        super().setUp()
        self.server = Server()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def test_only_the_default_branch_names_one(self):
        self.fake.files[("main", ".github/rehearse.json")] = json.dumps({"policy": {"opa": self.server.url}})
        self.server.says = lambda q: {"decision": "deny", "reason": "No mail to @alice, see #7"} if q["action"] == "email:send" else True
        ws, s = self.work()
        ctx = test_github.github.Context(self.env(ws, "pull_request", {"pull_request": {"number": 7}}, REHEARSE_SESSION=s.dir))
        self.assertEqual(test_github.github.publish(ctx), 0)
        self.assertIn('The rule "OPA" doesn', self.fake.changeset_comment()["body"])
        self.comment_event("alice", "/rehearse apply")
        self.assertIn("No mail to", "".join(self.fake.written))


    def test_a_branch_can_t_bring_its_own(self):
        """It could name a server that always says yes, or one that hears everything."""
        self.fake.files[("main", ".github/rehearse.json")] = json.dumps({"rules": [{"name": "Mail asks", "on": "email", "do": "ask"}]})
        self.fake.files[("release", ".github/rehearse.json")] = json.dumps({"policy": {"opa": self.server.url, "most": "9/day"}})
        g = test_github.github._both(rules.Governance(**rules.settings({"policy": {"opa": self.server.url}}, "x")), rules.Governance())
        self.assertEqual((g.policies, test_github.github._only_stricter(rules.Governance(**rules.settings({"policy": {"opa": self.server.url}}, "x"))).policies), ([], []))
        self.assertEqual(self.server.asked, [])


for name in [n for n in dir(test_github.GitHubFlow) if n.startswith("test_")]:
    setattr(OnPullRequests, name, None)  # those run in test_github

if __name__ == "__main__":
    unittest.main()
