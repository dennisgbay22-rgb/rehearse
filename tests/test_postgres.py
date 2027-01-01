"""Postgres behind the sql tool, against a real Postgres: rehearsal, placeholders for new ids, drift, approval, and pull
requests. Skipped where there is no Postgres (see pgserver.py)."""
import json
import os
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import uuid
from unittest import mock

import pgserver
from helpers import ROOT, FakeAPI
from test_github import GitHubFlow, git

from rehearse import github, pg, plugins, postgres
from rehearse.core import strip_password
from rehearse.session import Session

SERVER = None


def setUpModule():
    global SERVER
    SERVER = pgserver.Server()


def tearDownModule():
    if SERVER:
        SERVER.stop()


class PostgresCase(unittest.TestCase):
    def setUp(self):
        if not (SERVER and SERVER.url):
            self.skipTest("no Postgres to test with")
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        for k in list(os.environ):
            if k.startswith("PG") and k != "PGBIN" or k == "REHEARSE_DATABASE":
                del os.environ[k]
        self.tmp = tempfile.mkdtemp(prefix="rehearse-pgt-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = pg.connect(SERVER.url)
        self.addCleanup(self.db.close)
        self.db.simple("DROP TABLE IF EXISTS refunds; DROP TABLE IF EXISTS orders;"
                       "CREATE TABLE orders (id serial PRIMARY KEY, customer text, status text, total numeric(10,2), ticket integer);"
                       "CREATE TABLE refunds (id serial PRIMARY KEY, order_id integer REFERENCES orders(id), amount numeric(10,2));"
                       "INSERT INTO orders (customer, status, total) VALUES ('ada', 'open', 40.00), ('grace', 'open', 12.50)")

    def session(self, **more):
        return Session(home=os.path.join(self.tmp, "home"), workspace=self.tmp, start_review=False, watch_outside=False, new=True,
                       log=lambda m: None, database=SERVER.url, **more)

    def real(self, sql, params=()):
        return self.db.query(sql, params).rows

    def sql(self, s, sql, params=None):
        out = s.call("sql", {"sql": sql, "params": params or []})
        return out["content"][0]["text"], out.get("isError", False)


class Rehearsal(PostgresCase):
    def test_amounts_can_be_read_written_and_used(self):
        s = self.session()
        text, err = self.sql(s, "SELECT total, 12345678901234567.89::numeric, 'NaN'::numeric, 7::numeric, -0.5::numeric FROM orders ORDER BY id")
        self.assertFalse(err, text)
        self.assertEqual(json.loads(text)["rows"], [["40.00", "12345678901234567.89", "NaN", 7, "-0.5"], ["12.50", "12345678901234567.89", "NaN", 7, "-0.5"]])
        text, err = self.sql(s, "INSERT INTO orders (customer, total) VALUES ('lin', 99.95) RETURNING id, total")
        self.assertFalse(err, text)
        ref = re.search(r"rh-[a-z2-7]{8}", text).group(0)
        text, err = self.sql(s, "INSERT INTO refunds (order_id, amount) VALUES ($1, $2)", [ref + ".id", ref + ".total"])
        self.assertFalse(err, text)
        s.call("http_request", {"method": "POST", "url": "http://127.0.0.1:9/x", "when": ref + ".total > 99.96"})
        self.assertIn("99.95", self.sql(s, "SELECT sum(total) - 52.5 AS more FROM orders")[0])
        report = s.apply(list(s.units))
        self.assertIsNone(report["problems"], report)
        self.assertEqual(self.real("SELECT amount FROM refunds"), [["99.95"]])
        self.assertEqual([u["status"] for u in s.units.values()], ["applied", "skipped"])  # and compared: 99.95 isn't more than 99.96

    def test_writes_are_rehearsed_and_nothing_is_real_until_applied(self):
        s = self.session()
        with open(os.path.join(s.dir, "state.json"), encoding="utf-8") as f:
            self.assertNotIn(pgserver.PASSWORD, f.read())
        text, err = self.sql(s, "SELECT customer, status FROM orders ORDER BY id")
        self.assertFalse(err, text)
        self.assertIn('["ada", "open"]', text)
        text, err = self.sql(s, "UPDATE orders SET status = 'refunded' WHERE customer = $1", ["ada"])
        self.assertIn("1 row(s) would change", text)
        text, _ = self.sql(s, "SELECT status FROM orders WHERE customer = 'ada'")
        self.assertIn("refunded", text)  # the agent sees its own change
        self.assertEqual(self.real("SELECT status FROM orders WHERE customer = 'ada'"), [["open"]])  # reality doesn't
        report = s.apply(list(s.units))
        self.assertEqual(report["applied"], ["u1"], report)
        self.assertEqual(self.real("SELECT status FROM orders WHERE customer = 'ada'"), [["refunded"]])

    def test_new_ids_are_placeholders_until_they_are_real(self):
        api = FakeAPI()
        self.addCleanup(api.close)
        s = self.session()
        text, err = self.sql(s, "INSERT INTO orders (customer, status, total) VALUES ('lin', 'open', 99) RETURNING id")
        self.assertFalse(err, text)
        token = json.loads(text.split("\n")[0])["rows"][0][0]
        self.assertRegex(token, r"^rh-[a-z2-7]{8}\.id$")
        self.real("SELECT nextval('orders_id_seq')")  # someone else takes ids meanwhile
        text, err = self.sql(s, "INSERT INTO refunds (order_id, amount) VALUES ($1, 99)", [token])
        self.assertFalse(err, text)
        text, _ = self.sql(s, "SELECT order_id FROM refunds")
        self.assertIn(token, text)  # shown as the placeholder, not an id that isn't final
        out = s.call("http_request", {"method": "POST", "url": api.url + "/tickets", "body": {"title": token}})["content"][0]["text"]
        self.assertIn("Staged as change #2", out)
        report = s.apply(list(s.units))
        self.assertEqual(report["applied"], ["u1", "u2"], report)
        new_id = self.real("SELECT id FROM orders WHERE customer = 'lin'")[0][0]
        self.assertEqual(self.real("SELECT order_id FROM refunds"), [[new_id]])
        self.assertEqual([r["body"] for r in api.writes()], [{"title": new_id}])

    def test_drift_stops_the_transaction(self):
        s = self.session()
        self.sql(s, "SELECT id, status FROM orders WHERE status = 'open' ORDER BY id")
        self.sql(s, "UPDATE orders SET status = 'refunded' WHERE status = 'open'")
        self.real("UPDATE orders SET status = 'shipped' WHERE customer = 'grace'")
        report = s.apply(list(s.units))
        self.assertEqual(report["applied"], [])
        msg = report["problems"]["units"]["u1"]["message"]
        self.assertIn("Statement 1 returns 1 row(s) now; it returned 2", msg)
        self.assertEqual(self.real("SELECT status FROM orders ORDER BY id"), [["open"], ["shipped"]])
        report = s.apply(list(s.units), force=["u1"])  # the person decides to apply anyway
        self.assertEqual(report["applied"], ["u1"], report)
        self.assertEqual(self.real("SELECT status FROM orders ORDER BY id"), [["refunded"], ["shipped"]])

    def test_a_real_value_stays_one_value(self):
        """What another service answers goes into the statement at approval. It can't become a piece of the statement."""
        nasty = "x'); DELETE FROM orders; -- \\' OR '1'='1' */ \n $$ \" ` ]"
        s = self.session()
        t = github.refs_in(s.call("http_request", {"method": "POST", "url": "https://api.example.com/x", "body": {}})["content"][0]["text"])[0]
        for text in ("INSERT INTO orders (customer, status) VALUES (%s.v, 'a')", "INSERT INTO orders (customer, status) VALUES ('%s.v', 'b')",
                     "INSERT INTO orders (customer, status) VALUES (E'%s.v', 'c') /* %s.v */", "INSERT INTO orders (customer, status) VALUES ($1, 'd') -- %s.v"):
            said, err = self.sql(s, text.replace("%s", t), [t + ".v"] if "$1" in text else [])
            self.assertFalse(err, said)
        said, err = self.sql(s, "DO $$ BEGIN RAISE NOTICE '%s.v'; END $$" % t)
        self.assertTrue(err and "give it in params" in said, said)
        unit = next(u for u in s.units.values() if u["kind"] == "db")
        for value in (nasty, "it's", "5"):
            tx, issues, fatal = s.db_backend.replay(unit, lambda ref: (True, value))
            self.assertEqual((issues, fatal), ([], False))
            self.assertEqual(tx.conn.query("SELECT customer, status FROM orders WHERE id > 2 ORDER BY status").rows, [[value, x] for x in "abcd"])
            self.assertEqual(tx.conn.query("SELECT count(*) FROM orders").rows, [[6]])
            tx.execute("ROLLBACK")
            tx.close()

    def test_a_statement_that_needs_another_result_waits_for_it(self):
        api = FakeAPI()
        self.addCleanup(api.close)
        s = self.session()
        out = s.call("http_request", {"method": "POST", "url": api.url + "/tickets", "body": {"title": "x"}})
        ticket = github.refs_in(out["content"][0]["text"])[0]
        text, err = self.sql(s, "SELECT * FROM orders WHERE ticket = $1", [ticket + ".id"])
        self.assertTrue(err)
        self.assertIn("doesn't exist until its change is applied", text)
        text, err = self.sql(s, "UPDATE orders SET ticket = $1 WHERE customer = 'ada'", [ticket + ".id"])
        self.assertFalse(err, text)
        self.assertIn("can't be tried now", text)
        text, err = self.sql(s, "WITH made AS (INSERT INTO orders (customer, ticket) VALUES ('lin', $1) RETURNING id) SELECT count(*) FROM made", [ticket + ".id"])
        self.assertIn("can't be tried now", text)  # it reads like a query, and changes something
        report = s.apply(list(s.units))
        self.assertEqual(report["applied"], ["u1", "u2"], report)
        self.assertEqual(self.real("SELECT customer, ticket FROM orders WHERE ticket IS NOT NULL ORDER BY id"), [["ada", 500], ["lin", 500]])

    def test_the_agent_sees_the_tables_and_columns_that_it_has_added(self):
        s = self.session()
        self.addCleanup(self.db.simple, "DROP TABLE IF EXISTS notes")
        for text in ("ALTER TABLE orders ADD COLUMN paid boolean DEFAULT false", "CREATE TABLE notes (id int, body text)", "INSERT INTO notes VALUES (1, 'hello')",
                     "/* o */ WITH x AS (UPDATE orders AS o SET paid = true WHERE id = 1 RETURNING id) SELECT count(*) FROM x"):
            said, err = self.sql(s, text)
            self.assertFalse(err, said)
        self.assertEqual(json.loads(self.sql(s, "SELECT customer, paid FROM orders ORDER BY id")[0])["rows"], [["ada", True], ["grace", False]])
        self.assertEqual(json.loads(self.sql(s, "-- mine\nSELECT body FROM notes")[0])["rows"], [["hello"]])
        for text, why in (("SELECT nothing FROM orders", 'column "nothing" does not exist'), ("SELECT * FROM missing", 'relation "missing" does not exist')):
            said, err = self.sql(s, text)
            self.assertTrue(err and why in said, said)
        with self.assertRaises(pg.PgError):
            self.real("SELECT paid FROM orders")
        report = s.apply(["u1"])
        self.assertEqual(report["applied"], ["u1"], report)
        self.assertEqual(self.real("SELECT customer, paid, body FROM orders LEFT JOIN notes USING (id) ORDER BY id"), [["ada", True, "hello"], ["grace", False, None]])

    def test_rows_are_not_locked_between_steps(self):
        s = self.session()
        for text in ("SELECT * FROM orders WHERE id = 1 FOR UPDATE", "SELECT * FROM orders FOR NO KEY UPDATE SKIP LOCKED", "WITH x AS (SELECT * FROM orders FOR SHARE) SELECT * FROM x"):
            said, err = self.sql(s, text)
            self.assertTrue(err and "Leave out FOR UPDATE and FOR SHARE" in said, said)
        text, err = self.sql(s, "WITH next AS (SELECT id FROM orders WHERE status = 'open' ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED) "
                                "UPDATE orders o SET status = 'taken' FROM next WHERE o.id = next.id")
        self.assertIn("1 row(s) would change", text)  # as a queue of jobs is read
        self.assertEqual(s.apply(["u1"])["applied"], ["u1"])
        self.assertEqual(self.real("SELECT status FROM orders ORDER BY id"), [["taken"], ["open"]])

    def test_an_answer_too_big_to_be_of_use(self):
        s = self.session()
        self.sql(s, "UPDATE orders SET status = 'x'")
        with mock.patch.object(pg, "MOST_ROWS", 500):
            for text in ("SELECT generate_series(1, 100000)", "SELECT generate_series(1, 100000) FROM orders WHERE status = 'x'", "UPDATE orders SET total = 1 RETURNING generate_series(1, 0)"):
                said, err = self.sql(s, text)
                self.assertTrue(err, said)
                self.assertIn("returns more than 500 rows: narrow it down" if "100000" in text else "set-returning functions", said)
            self.assertFalse(self.sql(s, "SELECT generate_series(1, 500)")[1])
        with mock.patch.object(pg, "MOST_BYTES", 1024 * 1024):
            said, err = self.sql(s, "SELECT repeat('x', 300000) FROM generate_series(1, 100)")
            self.assertTrue(err and "returns more than 1 MB" in said, said)
        self.assertEqual(self.real("SELECT count(*) FROM orders WHERE status = 'x'"), [[0]])
        self.assertEqual(s.apply(["u1"])["applied"], ["u1"])

    def test_trying_out_two_new_ids(self):
        """Each RETURNING has an id of its own, so pretending one says nothing about the other."""
        s = self.session()
        ids = [json.loads(self.sql(s, "INSERT INTO orders (customer) VALUES ($1) RETURNING id", [who])[0].split("\n")[0])["rows"][0][0]
               for who in ("lin", "max")]
        for who, token in zip(("lin", "max"), ids):
            s.call("send_email", {"to": who + "@example.com", "subject": "Order " + token, "body": "x", "when": token + " > 100"})
        self.assertEqual(sorted(f["field"] for f in s.changes()["whatif"]["u1"]), sorted(ids))
        out = {o["n"]: o for o in s.whatif({"1": {ids[0]: 500, ids[1]: 7}})}
        self.assertEqual([out[n]["would"] for n in (1, 2, 3)], ["happen", "happen", "skip"])
        self.assertEqual(out[2]["sent"]["subject"], "Order 500")
        self.assertIn("can't be taken back by itself", s.undo_outlook(s.units["u1"])["why"])


class WithRules(PostgresCase):
    def test_rules_about_tables_and_rows(self):
        os.makedirs(os.path.join(self.tmp, "home"), exist_ok=True)
        with open(os.path.join(self.tmp, "home", "rules.json"), "w", encoding="utf-8") as f:
            json.dump({"rules": [
                {"name": "One order", "on": "sql", "do": "allow", "most": "1/day", "when": "within(tables, ['orders']) and within(verbs, ['update']) and rows == 1"},
                {"name": "No dropping", "on": "sql", "do": "block", "when": "contains(verbs, 'drop') or contains(verbs, 'truncate')"},
                {"name": "Few rows", "on": "sql", "do": "block", "when": "rows > 1"}]}, f)
        s = self.session()
        s.tier = lambda wait=True: "team"
        for bad in ("DROP TABLE orders CASCADE", "TRUNCATE orders, refunds", "UPDATE orders SET status = 'x'", "WITH g AS (UPDATE orders SET status = 'x' RETURNING *) SELECT * FROM g"):
            text, err = self.sql(s, bad)
            self.assertTrue(err and "Nothing was staged" in text, text)
        self.assertEqual(s.units, {})
        self.assertIn("so it has happened", self.sql(s, "UPDATE orders SET status = 'paid' WHERE id = 1")[0])
        self.assertEqual(self.real("SELECT status FROM orders ORDER BY id"), [["paid"], ["open"]])
        self.assertIn("Staged", self.sql(s, "UPDATE orders SET status = 'paid' WHERE id = 2")[0])  # its one for today is used
        self.assertIn("Staged", self.sql(s, "INSERT INTO refunds (order_id, amount) VALUES (1, 5)")[0])
        self.assertEqual(self.real("SELECT status FROM orders WHERE id = 2"), [["open"]])
        self.assertIsNone(s.apply(list(s.units))["problems"])
        self.assertEqual(self.real("SELECT status FROM orders WHERE id = 2"), [["paid"]])


    def test_what_can_never_be_known_counts_as_forbidden(self):
        """How many rows a statement changes that waits for another result isn't known until it runs, which is too late to ask."""
        os.makedirs(os.path.join(self.tmp, "home"), exist_ok=True)
        with open(os.path.join(self.tmp, "home", "rules.json"), "w", encoding="utf-8") as f:
            json.dump({"rules": [{"name": "Few rows", "on": "sql", "do": "block", "when": "rows > 1"}]}, f)
        api = FakeAPI()
        self.addCleanup(api.close)
        s = self.session()
        out = s.call("http_request", {"method": "POST", "url": api.url + "/tickets", "body": {"title": "t"}})["content"][0]["text"]
        ref = re.search(r"rh-[a-z2-7]{8}", out).group(0)
        self.assertIn("runs with the real values", self.sql(s, "UPDATE orders SET ticket = $1", [ref + ".id"])[0])
        report = s.apply(list(s.units))
        self.assertIn("can't tell", report["stopped"]["error"])
        self.assertEqual(self.real("SELECT ticket FROM orders"), [[None], [None]])


class WhatMayBeRead(PostgresCase):
    """Limits on what an agent may read, by the database's own plan for each statement: it goes through views, and through what a table is made of."""

    def setUp(self):
        super().setUp()
        self.addCleanup(self.db.simple, "DROP SCHEMA hr CASCADE; DROP VIEW totals; DROP TABLE customers, sales; DROP FUNCTION pay(text), pay_sql(text)")
        self.db.simple("""CREATE SCHEMA hr; CREATE TABLE hr.salaries (who text, amount integer); INSERT INTO hr.salaries VALUES ('ada', 90000);
            CREATE TABLE customers (id integer, name text, card text); INSERT INTO customers VALUES (1, 'Alna Berzina', '4242');
            CREATE VIEW people AS SELECT who FROM hr.salaries; CREATE VIEW team AS SELECT who FROM people; CREATE VIEW totals AS SELECT sum(total) AS total FROM orders;
            CREATE MATERIALIZED VIEW kept AS SELECT amount FROM hr.salaries;
            CREATE TABLE sales (day date, amount integer) PARTITION BY RANGE (day); CREATE TABLE sales_2026 PARTITION OF sales FOR VALUES FROM ('2026-01-01') TO ('2027-01-01');
            CREATE FUNCTION pay(w text) RETURNS integer LANGUAGE plpgsql AS 'BEGIN RETURN (SELECT amount FROM hr.salaries WHERE who = w); END';
            CREATE FUNCTION pay_sql(w text) RETURNS integer LANGUAGE sql STABLE AS 'SELECT amount FROM hr.salaries WHERE who = w'""")

    def limited(self, rules=None, **sql):
        os.makedirs(os.path.join(self.tmp, "home"), exist_ok=True)
        with open(os.path.join(self.tmp, "home", "rules.json"), "w", encoding="utf-8") as f:
            json.dump(rules or {"reading": {"sql": sql}}, f)
        s = self.session()
        s.tier = lambda wait=True: "team"
        return s

    def refused(self, s, why, *statements):
        for x in statements:
            text, err = self.sql(s, x)
            self.assertTrue(err, x + "\n" + text)
            self.assertRegex(text, why + r".*, so this statement wasn't run\.", x)
            self.assertNotIn("90000", text)
        self.assertEqual(s.units, {})

    def test_what_is_never_read(self):
        s = self.limited(never=["salaries", "customers.card"])
        self.refused(s, "The user doesn't let you read (hr\\.)?salaries", "SELECT * FROM hr.salaries", "SELECT count(*) FROM hr.\"salaries\"", "SELECT who FROM people", "SELECT * FROM team",
                     "SELECT amount FROM kept", "TABLE hr.salaries", "WITH s AS (SELECT * FROM hr.salaries) SELECT 1 FROM s", "SELECT (SELECT max(amount) FROM hr.salaries)",
                     "INSERT INTO orders (customer) SELECT who FROM team", "CREATE TABLE mine AS SELECT * FROM kept",
                     "UPDATE orders SET customer = (SELECT who FROM people LIMIT 1)", "EXPLAIN ANALYZE SELECT * FROM hr.salaries", "CREATE VIEW mine AS SELECT * FROM hr.salaries")
        self.refused(s, "The user doesn't let you read customers\\.card", "SELECT card FROM customers", "SELECT * FROM customers", "SELECT c FROM customers c", "SELECT row_to_json(c) FROM customers c",
                     "SELECT max(card) FROM customers", "SELECT count(*) FROM customers GROUP BY card", "WITH s AS MATERIALIZED (SELECT card AS x FROM customers) SELECT x FROM s",
                     "SELECT name FROM customers UNION ALL SELECT card FROM customers", "INSERT INTO orders (customer) SELECT card FROM customers", "SELECT (SELECT card FROM customers LIMIT 1)",
                     "SELECT count(*) FROM customers a, customers b WHERE a.card < b.card", "SELECT x.y FROM (SELECT card AS y, random() FROM customers OFFSET 0) x",
                     "SELECT name FROM customers WHERE card = '4242'", "SELECT c.name FROM customers c JOIN orders o ON o.customer = c.card", "SELECT name FROM customers ORDER BY card")
        self.refused(s, "The user doesn't let you read everything in this database", "SELECT pay('ada')", "SELECT pay_sql('ada')", "SELECT * FROM pg_stats", "SELECT most_common_vals FROM pg_catalog.pg_stats",
                     "SELECT query_to_xml('select * from hr.salaries', true, true, '')", "DO $$ BEGIN PERFORM 1; END $$", "CREATE FUNCTION f() RETURNS integer LANGUAGE sql AS 'SELECT 1'",
                     "CREATE OR REPLACE PROCEDURE p() LANGUAGE plpgsql AS 'BEGIN END'")
        for fine in ("SELECT name FROM customers", "SELECT count(*) FROM customers", "SELECT c.name, 'card' FROM customers c WHERE c.name <> 'card'", "SELECT * FROM orders", "SELECT * FROM totals", "SELECT upper(name), now() FROM customers", "SHOW server_version",
                     "SELECT table_name FROM information_schema.tables", "SELECT amount FROM sales"):
            text, err = self.sql(s, fine)
            self.assertFalse(err, fine + "\n" + text)
        self.assertLessEqual({"sql:customers", "sql:orders", "sql:totals", "sql:sales"}, set(s.state["seen"]["labels"]))
        # what it has staged itself can't show it either
        self.assertFalse(self.sql(s, "CREATE TABLE log (x text)")[1])
        self.assertFalse(self.sql(s, "INSERT INTO log VALUES ('a')")[1])
        self.assertIn('["a"]', self.sql(s, "SELECT * FROM log")[0])
        text, err = self.sql(s, "INSERT INTO log SELECT who FROM team")
        self.assertTrue(err and "doesn't let you read salaries" in text, text)
        self.assertEqual(s.units["u1"]["payload"]["statements"][-1]["kind"], "read")

    def test_opa_is_asked_about_every_table_that_is_read(self):
        """Whatever view the statement goes through, and before anything of it is shown."""
        import test_engines
        server = test_engines.Server()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        server.says = lambda q: {"decision": "deny", "reason": "HR only"} if q["action"] == "sql:select" and q["resource"]["id"] == "salaries" else None
        s = self.limited({"policy": {"opa": server.url}})
        for x in ("SELECT * FROM hr.salaries", "SELECT * FROM team", "SELECT amount FROM kept", "INSERT INTO orders (customer) SELECT who FROM team"):
            text, err = self.sql(s, x)
            self.assertTrue(err, x + "\n" + text)
            self.assertIn('The rule "OPA" doesn\'t allow this: HR only.', text)
        self.assertFalse(self.sql(s, "SELECT name FROM customers")[1])
        self.assertEqual(s.units, {})

    def test_only_these(self):
        s = self.limited(only=["orders", "team", "sales"])
        self.refused(s, "The user lets you read only orders, team and sales", "SELECT * FROM customers", "SELECT who FROM people", "SELECT * FROM hr.salaries", "SELECT t.who, s.amount FROM team t, hr.salaries s",
                     "WITH team AS (SELECT amount AS who FROM hr.salaries) SELECT who FROM team", "WITH team AS (SELECT amount AS who FROM hr.salaries) SELECT who::text FROM team UNION SELECT who FROM public.team",
                     "SELECT * FROM (WITH salaries AS (SELECT 1 AS x) SELECT * FROM salaries) a, team, hr.salaries b", "SELECT total FROM totals, kept", "SELECT total FROM totals")
        for fine in ("SELECT * FROM orders", "SELECT who FROM team", "SELECT count(*) FROM team", "WITH r AS (SELECT * FROM orders) SELECT count(*) FROM r", "SELECT * FROM sales",
                     "SELECT o.id FROM public.orders o, team", "SELECT 1", "SELECT relname FROM pg_class LIMIT 1"):
            text, err = self.sql(s, fine)
            self.assertFalse(err, fine + "\n" + text)

    def test_a_statement_that_can_t_be_tried_yet(self):
        api = FakeAPI()
        self.addCleanup(api.close)
        s = self.limited(never=["salaries"])
        ref = re.search(r"rh-[a-z2-7]{8}", s.call("http_request", {"method": "POST", "url": api.url + "/tickets", "body": {"title": "t"}})["content"][0]["text"]).group(0)
        text, err = self.sql(s, "INSERT INTO orders (customer, ticket) SELECT who, $1::integer FROM hr.salaries", [ref + ".id"])
        self.assertTrue(err and "The user doesn't let you read" in text, text)

    def test_a_rule_hears_which_tables_a_view_is_made_of(self):
        os.makedirs(os.path.join(self.tmp, "home"), exist_ok=True)
        with open(os.path.join(self.tmp, "home", "rules.json"), "w", encoding="utf-8") as f:
            json.dump({"rules": [{"name": "Pay stays here", "on": "email", "do": "block", "when": "contains(carries, 'sql:salaries')"}]}, f)
        s = self.session()
        s.tier = lambda wait=True: "team"
        self.real("UPDATE hr.salaries SET who = 'Ada Lovelace'")
        self.assertIn("Ada Lovelace", self.sql(s, "SELECT * FROM team")[0])
        out = s.call("send_email", {"to": "x@example.com", "subject": "Hi", "body": "Dear Ada Lovelace"})
        self.assertTrue(out.get("isError") and 'The rule "Pay stays here" doesn\'t allow this' in out["content"][0]["text"], out)


class NothingBeforeApproval(PostgresCase):
    """A rehearsal is a transaction that is rolled back. What would end it, or act outside it, isn't let through."""

    def test_what_ends_a_transaction_is_refused_however_it_is_written(self):
        s = self.session()
        self.sql(s, "UPDATE orders SET status = 'changed'")
        for text in ("COMMIT", "commit;", "END", "ROLLBACK", "BEGIN", "/* a /* nested */ note */ COMMIT", "-- note\nCOMMIT", " ;; COMMIT", "PREPARE/**/TRANSACTION 'x'",
                     "START -- note\nTRANSACTION", "SAVEPOINT x", "RELEASE x", "ABORT"):
            said, err = self.sql(s, text)
            self.assertTrue(err, text)
            self.assertIn("Transaction statements are not needed here", said, text)
        for text in ("COPY orders TO STDOUT", "/**/COPY orders TO STDOUT", "SET search_path = x", "/**/ VACUUM", "LISTEN x", "ALTER/**/SYSTEM RESET ALL", "EXECUTE x",
                     "CREATE DATABASE x"):
            said, err = self.sql(s, text)
            self.assertTrue(err and "isn't available through Rehearse" in said, (text, said))
        for text in ("SELECT 1; SELECT 2", "SELECT 1; COMMIT"):
            said, err = self.sql(s, text)
            self.assertTrue(err and "multiple commands" in said, (text, said))
        self.assertEqual(self.real("SELECT DISTINCT status FROM orders"), [["open"]])
        self.assertEqual(len(s.units["u1"]["payload"]["statements"]), 1)  # none of them was staged

    def test_what_postgres_cannot_roll_back_is_refused(self):
        s = self.session()
        self.sql(s, "UPDATE orders SET status = 'changed'")
        for text in ("SELECT setval('orders_id_seq', 5000)", "SELECT pg_catalog.setval /* note */ ('orders_id_seq', 5000)", 'SELECT "setval"(\'orders_id_seq\', 5000)',
                     "UPDATE orders SET ticket = setval('orders_id_seq', 5000)", "SELECT * FROM dblink('dbname=x', 'SELECT 1') AS t(a int)",
                     "DO $$ BEGIN PERFORM setval('orders_id_seq', 5000); END $$", "SELECT * FROM http(('GET', 'https://example.com')::http_request)"):
            said, err = self.sql(s, text)
            self.assertTrue(err and "it acts at once, even in a rehearsal" in said, (text, said))
        said, err = self.sql(s, "SELECT 1 \0 COMMIT")
        self.assertTrue(err and "NUL character" in said, said)
        said, err = self.sql(s, 'SELECT U&"\\0073etval"(\'orders_id_seq\', 5000)')
        self.assertTrue(err and "Write the name itself" in said, said)
        self.assertEqual(self.real("SELECT last_value FROM orders_id_seq"), [[2]])
        for text in ("UPDATE orders SET customer = 'copy to setval'", "SELECT count(*) AS setval FROM orders"):  # only words
            said, err = self.sql(s, text)
            self.assertFalse(err, said)
        said, err = self.sql(s, "UPDATE orders SET customer = $1", ["SELECT setval('x', 1)"])
        self.assertFalse(err, said)

    def test_a_statement_from_an_older_version_is_checked_too(self):
        s = self.session()
        self.sql(s, "UPDATE orders SET status = 'changed'")
        s.units["u1"]["payload"]["statements"].append({"kind": "write", "sql": "/* x */ COMMIT", "params": [], "rowcount": None})
        report = s.apply(["u1"], force=["u1"])
        self.assertEqual(report["applied"], [])
        self.assertIn("Statement 2: Transaction statements are not needed here", report["problems"]["units"]["u1"]["message"])
        self.assertEqual(self.real("SELECT DISTINCT status FROM orders"), [["open"]])

    def test_the_transaction_is_watched_all_the_same(self):
        s = self.session()
        self.sql(s, "UPDATE orders SET customer = 'x'")
        with mock.patch.object(postgres, "TRANSACTION", set()):
            said, err = self.sql(s, "ROLLBACK")
        self.assertTrue(err and "ended the transaction it was tried in" in said, said)


    def test_the_password_is_not_handed_on(self):
        server = {"crm": [sys.executable, os.path.join(ROOT, "tests", "fake_upstream.py")]}
        with mock.patch.dict(os.environ, {"PGPASSWORD": pgserver.PASSWORD, "PGAPPNAME": "x"}):
            seen = [json.loads(self.session(upstreams=server, **more).call("get_environment", {})["content"][0]["text"])
                    for more in ({}, {"upstream_env": {"crm": {"PGPASSWORD": "its own"}}})]
        self.assertEqual([(x.get("PGPASSWORD"), x["PGAPPNAME"]) for x in seen], [(None, "x"), ("its own", "x")])


class CutOff(PostgresCase):
    """The connection breaks, or Rehearse itself is stopped, at the moment the database commits. The database knows what happened."""

    def waiting(self):
        s = self.session()
        text, err = self.sql(s, "INSERT INTO orders (customer, status) VALUES ('lin', 'new') RETURNING id")
        self.assertFalse(err, text)
        self.token = json.loads(text.split("\n")[0])["rows"][0][0]
        return s

    def cut(self, sent, how=None):
        """COMMIT is sent, or not, and then the connection is gone (or this program)."""
        real = pg.Connection.simple

        def simple(c, sql):
            if sql != "COMMIT":
                return real(c, sql)
            if sent:
                self.assertEqual(real(c, sql), "COMMIT")
            c.sock.close()
            if how:
                raise how
            c._broke("cut off")
        return mock.patch.object(pg.Connection, "simple", simple)

    def made(self):
        for _ in range(100):  # until the database has noticed that the other connection is gone
            if self.real("SELECT count(*) FROM pg_stat_activity WHERE state LIKE 'idle in transaction%' AND pid <> pg_backend_pid()") == [[0]]:
                break
            time.sleep(0.1)
        return self.real("SELECT count(*) FROM orders WHERE customer = 'lin'")[0][0]

    def test_it_had_happened(self):
        s = self.waiting()
        with self.cut(True):
            report = s.apply(["u1"])
        self.assertEqual((report["applied"], self.made()), (["u1"], 1), report)
        self.assertEqual(s.resolver()(self.token), (True, self.real("SELECT max(id) FROM orders")[0][0]))
        self.assertNotIn("transaction", s.units["u1"])

    def test_it_had_not_happened(self):
        s = self.waiting()
        with self.cut(False):
            report = s.apply(["u1"])
        self.assertEqual((report["stopped"]["status"], self.made()), ("failed", 0), report)
        self.assertIn("nothing was changed", report["stopped"]["error"])
        self.assertEqual((s.apply(["u1"])["applied"], self.made()), (["u1"], 1))

    def test_it_is_not_done_twice_when_the_database_cannot_be_asked(self):
        for sent in (True, False):
            with self.subTest(sent=sent):
                self.real("DELETE FROM orders WHERE customer = 'lin'")
                s = self.waiting()
                with self.cut(sent), mock.patch.object(postgres.PostgresBackend, "outcome", lambda *a: None):
                    report = s.apply(["u1"])
                    self.assertEqual(report["stopped"]["status"], "unknown", report)
                    self.assertIn("may or may not have happened", report["stopped"]["error"])
                self.assertEqual(self.made(), int(sent))
                s.check()
                self.assertEqual(s.units["u1"]["status"], "applied" if sent else "failed")
                s.apply(["u1"])
                self.assertEqual((s.units["u1"]["status"], self.made()), ("applied", 1))

    def test_rehearse_was_stopped_at_that_moment(self):
        for sent in (True, False):
            with self.subTest(sent=sent):
                self.real("DELETE FROM orders WHERE customer = 'lin'")
                s = self.waiting()
                with self.cut(sent, KeyboardInterrupt()), self.assertRaises(KeyboardInterrupt):
                    s.apply(["u1"])
                self.assertEqual(self.made(), int(sent))
                again = Session(session_dir=s.dir, home=s.home, database=SERVER.url, start_review=False, watch_outside=False, log=lambda m: None)
                self.assertEqual(again.units["u1"]["status"], "applied" if sent else "failed")
                self.assertEqual(again.resolver()(self.token)[0], sent)
                again.apply(["u1"])
                self.assertEqual((again.units["u1"]["status"], self.made()), ("applied", 1))

    def test_the_connection_was_gone_before(self):
        s = self.waiting()
        real = postgres.PostgresBackend.replay

        def replay(*a, **k):
            tx, issues, fatal = real(*a, **k)
            tx.conn.sock.shutdown(socket.SHUT_RDWR)
            return tx, issues, fatal
        with mock.patch.object(postgres.PostgresBackend, "replay", replay):
            report = s.apply(["u1"])
        self.assertEqual((report["stopped"]["status"], self.made()), ("failed", 0), report)
        self.assertIn("nothing was changed", report["stopped"]["error"])
        with self.assertRaises(pg.PgError):
            postgres.Transaction(mock.Mock(sock=None)).execute("COMMIT")

    def test_what_the_database_rolled_back_did_not_happen(self):
        self.db.simple("ALTER TABLE refunds ALTER CONSTRAINT refunds_order_id_fkey DEFERRABLE INITIALLY DEFERRED")
        s = self.session()
        self.assertFalse(self.sql(s, "INSERT INTO refunds (order_id, amount) VALUES (99, 1)")[1])  # only noticed when it commits
        report = s.apply(["u1"])
        self.assertEqual(report["stopped"]["status"], "failed", report)
        self.assertRegex(report["stopped"]["error"], r"could not commit \(.*violates foreign key.*nothing was changed")
        with mock.patch.object(pg.Connection, "simple", lambda c, sql: "ROLLBACK"), self.assertRaises(pg.PgError):
            postgres.Transaction(self.db).execute("COMMIT")


class Client(PostgresCase):
    def test_lists(self):
        """A list is an array where Postgres wants one, and JSON everywhere else."""
        self.assertEqual(self.real("SELECT customer FROM orders WHERE id = ANY($1) ORDER BY id", [[2, 1, None]]), [["ada"], ["grace"]])
        odd = ['a"b', "c\\d", "e,f", "{g}", "", "NULL", None, "ü"]
        self.assertEqual(self.real("SELECT x FROM unnest($1::text[]) WITH ORDINALITY AS t(x, n) ORDER BY n", [odd]), [[x] for x in odd])
        self.assertEqual(self.real("SELECT ($1::int[])[2][1], $2::jsonb, $3::text, $4::jsonb[]", [[[1, 2], [3, 4]], [1, {"a": [2]}], ["x"], [{"a": 1}]]),
                         [[3, [1, {"a": [2]}], '["x"]', '{"{\\"a\\": 1}"}']])
        with self.assertRaises(pg.PgError) as e:
            self.real("SELECT * FROM missing WHERE id = ANY($1)", [[1]])
        self.assertEqual(e.exception.code, "42P01")
        s = self.session()
        new = json.loads(self.sql(s, "INSERT INTO orders (customer) VALUES ('lin') RETURNING id")[0].split("\n")[0])["rows"][0][0]
        text, err = self.sql(s, "UPDATE orders SET status = 'x' WHERE id = ANY($1)", [[1, new]])
        self.assertIn("2 row(s) would change", text)
        self.assertEqual(s.apply(["u1"])["applied"], ["u1"])
        self.assertEqual(self.real("SELECT customer FROM orders WHERE status = 'x' ORDER BY id"), [["ada"], ["lin"]])

    def test_addresses(self):
        for url in ("postgres://a:se/cret@h/d", "postgres://a:se#cret@h/d", "postgres://a:se?cret@h/d", "postgres://a:se[cret@h/d", "postgres://a:12/34@h/d", "postgres://a:/x@h/d"):
            with self.assertRaises(ValueError) as e:
                strip_password(url)
            with self.assertRaises(SystemExit) as x:
                Session(home=os.path.join(self.tmp, "home"), workspace=self.tmp, start_review=False, watch_outside=False, log=lambda m: None, database=url)
            for said in (str(e.exception), str(x.exception)):
                self.assertIn("%2F %3F %23 %5B %5D", said)
                self.assertNotIn("cret", said)
        with self.assertRaises(SystemExit):
            Session(home=os.path.join(self.tmp, "home"), workspace=self.tmp, start_review=False, watch_outside=False, log=lambda m: None, database="host=h password=secret")
        for url in ("postgres://a:b@c@h/d", "postgres://h:5432/d?user=me@example.com", "postgres://a@h/d?sslmode=require"):
            self.assertNotIn("b@c", strip_password(url))
        self.assertEqual(pg.parse_url("postgres://h/d?user=me@x.y&password=a+b%2Fc")["password"], "a+b/c")
        for url in ("postgres://a:b@h:x/d", "postgres://a:b@h:99999/d", "postgres://a:b@h1:6432,h2:6432/d", "postgres://a:b@h1,h2/d"):
            with self.assertRaises(ValueError) as e:
                pg.parse_url(url)
            self.assertIn("names one server", str(e.exception))

    def certificate(self, name, *how):
        """Made in the folder itself: openssl on Windows can't open a path with Japanese letters in it."""
        made = subprocess.run(["openssl", "req", "-new", "-x509", "-nodes", "-days", "2", "-subj", "/CN=x", "-keyout", "k.pem", "-out", name, *how], cwd=self.tmp,
                              capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        return os.path.join(self.tmp, name)

    def test_whom_to_trust(self):
        if not (SERVER.mine and SERVER.tls):
            self.skipTest("this needs a server of our own, with TLS")
        other = urllib.parse.quote(self.certificate("other.pem", "-newkey", "rsa:2048"))
        with mock.patch.object(pg, "tls_context", lambda: ssl.create_default_context(cafile=SERVER.certificate)):  # as if a public authority had signed it
            self.assertTrue(self.connect("sslmode=verify-ca").bound)
            for url in (SERVER.url + "?sslmode=verify-ca", SERVER.url.replace("127.0.0.1", "localhost") + "?sslmode=verify-ca&sslrootcert=" + other,
                        SERVER.url.replace("127.0.0.1", "localhost") + "?sslmode=require&sslrootcert=" + other):
                with self.assertRaises(ssl.SSLCertVerificationError, msg=url.split("?")[1]):
                    pg.connect(url)
        c = pg.connect(SERVER.url + "?sslmode=verify-ca&sslrootcert=" + SERVER.certificate.replace(os.sep, "/"))  # one's own authority, by any name
        self.addCleanup(c.close)
        self.assertTrue(c.bound)

    def test_a_password_is_not_sent_for_everyone_to_read(self):
        with socket.socket() as fake:
            fake.bind(("127.0.0.1", 0))
            fake.listen()
            got = []

            def serve():
                for _ in range(2):
                    c, _ = fake.accept()
                    with c:
                        c.settimeout(5)
                        data = c.recv(1000)
                        if data[4:8] == struct.pack("!i", 80877103):
                            c.sendall(b"N")
                            data = c.recv(1000)
                        c.sendall(b"R" + struct.pack("!ii", 8, 3))
                        got.append(c.recv(1000))
                fake.close()
            t = threading.Thread(target=serve, daemon=True)
            t.start()
            url = "postgres://a:secret@127.0.0.1:%d/d" % fake.getsockname()[1]
            with mock.patch.object(pg.Connection, "_here", lambda self: False):
                with self.assertRaises(pg.PgError) as e:
                    pg.connect(url)
                self.assertIn("so it wasn't sent", str(e.exception))
                with self.assertRaises((pg.PgError, OSError)):
                    pg.connect(url + "?sslmode=disable")  # that is up to whoever says so
            t.join(10)
        self.assertNotIn(b"secret", got[0])
        self.assertIn(b"secret", got[1])

    def test_a_password_with_odd_letters(self):
        if not SERVER.mine:
            self.skipTest("this needs a server of our own")
        self.addCleanup(self.db.simple, "DROP ROLE IF EXISTS odd")
        for kept, given in (("p\u00e4\u2168", ("p\u00e4\u2168", "pa\u0308IX", "p\u00e4\u00adIX")), ("\u2168 \U0001f511", ("\u2168 \U0001f511",)), ("a\u00a0\u00fc", ("a \u00fc",)),
                            ("\u0627\u0031\ufe8d", ("\u0627\u0031\u0627",)), ("\u0627\ufe8d\u0031", ("\u0627\ufe8d\u0031",)), ("\u0627\u2168\ufe8d", ("\u0627\u2168\ufe8d",)), ("\u00ad", ("\u00ad",))):
            self.db.simple("DROP ROLE IF EXISTS odd; CREATE ROLE odd LOGIN PASSWORD '%s'" % kept)
            for password in given:  # the first four are as in the server; the others are kept as they were given
                c = pg.connect(SERVER.url.replace("rehearse:" + pgserver.PASSWORD, "odd:" + urllib.parse.quote(password)))
                self.assertEqual(c.query("SELECT current_user").rows, [["odd"]], (kept, password))
                c.close()

    def test_each_query_is_one_trip_that_never_waits(self):
        """Sent in pieces, every query waited about 40 ms for nothing, so 50 waiting changes took seconds."""
        real, sent = self.db.sock, []

        class Counting:
            def __getattr__(self, name):
                return getattr(real, name)

            def sendall(self, data):
                sent.append(data)
                real.sendall(data)

        self.db.sock = Counting()
        try:
            self.assertEqual(self.db.query("SELECT status FROM orders WHERE customer = $1", ["ada"]).rows, [["open"]])
        finally:
            self.db.sock = real
        self.assertEqual(len(sent), 1)
        self.assertTrue(real.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY))

    def test_values_come_back_as_they_are(self):
        row = self.real("SELECT 1::int, 2.5::float8, 3.10::numeric, true, null::text, $1::jsonb, $2::text, $3::bytea, $4::int[]",
                        [{"a": [1, "é"]}, "it's ü 名前", b"\x00\xff", "{1,2}"])[0]
        self.assertEqual(row, [1, 2.5, "3.10", True, None, {"a": [1, "é"]}, "it's ü 名前", "\\x00ff", "{1,2}"])

    def connect(self, more, **env):
        with mock.patch.dict(os.environ, env):
            c = pg.connect(SERVER.url.replace("127.0.0.1", "localhost") + ("?" + more if more else ""))
        self.addCleanup(c.close)
        return c

    def test_signing_in(self):
        """With a password that never leaves this computer, and tied to the encrypted connection, as hosted databases ask."""
        if not (SERVER.mine and SERVER.tls):
            self.skipTest("this needs a server of our own, with TLS")
        ca = SERVER.certificate.replace(os.sep, "/")
        for more, encrypted, bound in (("", True, True), ("sslmode=require&channel_binding=require", True, True), ("sslmode=require&channel_binding=disable", True, False),
                                       ("sslmode=disable", False, False), ("sslmode=verify-full&sslrootcert=" + ca, True, True)):
            c = self.connect(more)
            self.assertEqual((c.query("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()").rows, c.bound), ([[encrypted]], bound), more)
        self.assertTrue(self.connect("", PGSSLMODE="require", PGCHANNELBINDING="require").bound)
        for more, env in (("options=-c%20statement_timeout%3D1234", {}), ("", {"PGOPTIONS": "-c statement_timeout=1234"})):
            self.assertEqual(self.connect(more, **env).query("SHOW statement_timeout").rows, [["1234ms"]])
        for more, why in (("sslmode=disable&channel_binding=require", "needs a server that offers it, over TLS"), ("sslmode=verify-full", "certificate"),
                          ("sslmode=verify-full&sslrootcert=system", "certificate"), ("password=wrong", "password authentication failed")):
            url = SERVER.url.replace("127.0.0.1", "localhost") + "?" + more
            if more.startswith("password"):
                url = SERVER.url.replace(pgserver.PASSWORD, "wrong")
            with self.assertRaises((pg.PgError, OSError)) as e:
                pg.connect(url)
            self.assertIn(why, str(e.exception), more)
        with mock.patch.object(pg.Connection, "_certificate_hash", lambda self: b"\0" * 48), self.assertRaises(pg.PgError):
            self.connect("")  # someone in between, with another certificate

    def test_a_connection_that_breaks_before_it_is_signed_in(self):
        real, tries = pg.Connection._authenticate, []

        def shaky(c):
            tries.append(c)
            if len(tries) < broken:
                c.sock.close()
            return real(c)
        with mock.patch.object(pg.Connection, "_authenticate", shaky), mock.patch.object(pg.time, "sleep"):
            broken = 3
            self.assertEqual(self.connect("").query("SELECT 1").rows, [[1]])
            self.assertEqual(len(tries), 3)
            tries[:], broken = [], 100
            with self.assertRaisesRegex(pg.PgError, "the connection to the database broke"):
                self.connect("")
            self.assertEqual(len(tries), 3)
            tries[:], broken = [], 0
            with self.assertRaisesRegex(pg.PgError, "authentication failed"):  # that is an answer, and asking again won't change it
                pg.connect(SERVER.url.replace(pgserver.PASSWORD, "wrong"))
            self.assertEqual(len(tries), 1)

    def test_a_server_that_does_not_offer_it_after_all(self):
        """If someone in between hides that the server can tie the sign-in to the connection, the server notices."""
        if not (SERVER.mine and SERVER.tls):
            self.skipTest("this needs a server of our own, with TLS")
        real = pg.Connection._read

        def hiding(self):
            kind, data = real(self)
            return kind, data.replace(b"SCRAM-SHA-256-PLUS\0", b"") if kind == b"R" else data
        with mock.patch.object(pg.Connection, "_read", hiding), self.assertRaises(pg.PgError) as e:
            self.connect("")
        self.assertIn("channel binding", str(e.exception))

    @unittest.skipUnless(shutil.which("openssl"), "this makes certificates with openssl")
    def test_which_hash_a_certificate_was_signed_with(self):
        for key, sign, name in ((["rsa:2048"], ["-sha256"], "sha256"), (["rsa:2048"], ["-sha512"], "sha512"), (["rsa:2048"], ["-sha384", "-sigopt", "rsa_padding_mode:pss"], "sha384"),
                                (["ec", "-pkeyopt", "ec_paramgen_curve:prime256v1"], ["-sha256"], "sha256"), (["ec", "-pkeyopt", "ec_paramgen_curve:secp384r1"], ["-sha384"], "sha384"),
                                (["ed25519"], [], None)):
            with open(self.certificate("c.der", "-outform", "DER", "-newkey", *key, *sign), "rb") as f:
                self.assertEqual(pg.signature_hash(f.read()), name, (key, sign))
        self.assertIsNone(pg.signature_hash(b"\x30\x82"))


class ThePlan(PostgresCase):
    def serve(self, plan, url, **more):
        home = os.path.join(self.tmp, plan)
        env = dict(os.environ, PYTHONPATH=ROOT, REHEARSE_HOME=home, REHEARSE_PLUGINS="none")
        for k in ("REHEARSE_LICENSE_KEY", "GITHUB_ACTIONS"):  # GitHub runs these tests too
            env.pop(k, None)
        env.update(more)
        if plan != "free":
            import hashlib
            os.makedirs(home)
            with open(os.path.join(home, "key.json"), "w", encoding="utf-8") as f:
                json.dump({"key": "T", "mark": hashlib.sha256(b"rehearse key T").hexdigest()[:16], "plan": plan, "checked": time.time()}, f)
        r = subprocess.run([sys.executable, "-m", "rehearse", "serve", "--workspace", self.tmp, "--database", url, "--port", "0"], input="", env=env,
                           capture_output=True, text=True, timeout=60)
        return r.returncode, r.stderr

    def test_it_comes_with_every_paid_plan(self):
        code, said = self.serve("free", SERVER.url)
        self.assertEqual(code, 1, said)
        self.assertIn("Postgres comes with the Pro plan. Start its 14-day free trial at %s, then run `rehearse key`" % github.CHECKOUT["pro"], said)
        for plan in ("pro", "team", "enterprise"):
            code, said = self.serve(plan, SERVER.url)
            self.assertEqual((code, "comes with" in said), (0, False), said)
        event = os.path.join(self.tmp, "event.json")
        for private in (False, True):
            with open(event, "w", encoding="utf-8") as f:
                json.dump({"repository": {"private": private}}, f)
            code, said = self.serve("free", SERVER.url, GITHUB_ACTIONS="true", GITHUB_REPOSITORY="acme/shop", GITHUB_EVENT_PATH=event)
            self.assertEqual((code, "give this step your key" in said), (1, True), said)

    def test_rehearse_enterprise_uses_this_client_too(self):
        plugins.reset()
        self.addCleanup(plugins.reset)
        plugins.load().database(["postgres", "postgresql"], lambda *a: self.fail("the older client of Rehearse Enterprise 0.4 was used"))
        self.assertIs(plugins.database_factory(SERVER.url), postgres.PostgresBackend)
        self.assertIsInstance(self.session().db_backend, postgres.PostgresBackend)


class OnPullRequests(GitHubFlow):
    """The agent's job has the database's address and password. The changeset has the address, and the approval workflow the password."""

    def test_a_database_change_is_approved_on_a_pull_request(self):
        if not (SERVER and SERVER.url):
            self.skipTest("no Postgres to test with")
        table = "live_" + uuid.uuid4().hex[:8]
        db = pg.connect(SERVER.url)
        self.addCleanup(db.close)
        db.simple("CREATE TABLE %s (id serial PRIMARY KEY, status text, who text); INSERT INTO %s (status, who) VALUES ('open', 'Somebody Private')" % (table, table))
        self.addCleanup(db.simple, "DROP TABLE " + table)
        self.fake.private = True
        ws = os.path.join(self.tmp, "agent-pg")
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, ws)
        s = Session(home=os.path.join(self.tmp, "home"), workspace=ws, database=SERVER.url, start_review=False, watch_outside=False, log=lambda m: None)
        for name, args in (("sql", {"sql": "SELECT status, who FROM %s" % table}), ("sql", {"sql": "UPDATE %s SET status = 'refunded' WHERE id = 1" % table}),
                           ("sql", {"sql": "SELECT who, status FROM %s" % table})):
            out = s.call(name, args)
            self.assertFalse(out.get("isError"), out)
        ctx = github.Context(self.env(ws, "pull_request", {"pull_request": {"number": 7}}, REHEARSE_SESSION=s.dir))
        with mock.patch.dict(os.environ):
            os.environ.pop("PGPASSWORD", None)
            self.assertEqual(github.publish(ctx), 0)  # this step has no password, and says nothing about what it can't see
        body = self.fake.changeset_comment()["body"]
        for no in ("Something changed", "can't be reached", "Checked:", "Somebody Private"):
            self.assertNotIn(no, body)
        for folder, _, names in os.walk(os.path.join(ws, ".rehearse")):
            for name in names:
                with open(os.path.join(folder, name), "rb") as f:
                    kept = f.read()
                self.assertNotIn(pgserver.PASSWORD.encode(), kept, name)
                self.assertNotIn(b"Somebody Private", kept, name)  # what the agent read stays out of the repository
        for private, key, url, code, said in ((True, "", SERVER.url, 1, "has no licence key"), (False, "", SERVER.url, 1, "Postgres comes with the Pro plan"),
                                              (True, "pro-key", None, 1, "give the approval workflow this same URL with its password"), (True, "pro-key", SERVER.url, 0, "Applied #1")):
            self.fake.private = private
            self.assertEqual(self.say("/rehearse apply", key, url), code, self.fake.comments[7][-1]["body"])
            self.assertIn(said, self.fake.comments[7][-1]["body"].replace(github.QUIET, ""))
            self.assertEqual(db.query("SELECT status FROM %s" % table).rows, [["open" if code else "refunded"]])

    def test_a_run_that_was_cut_off_while_the_database_committed(self):
        """The next run asks the database what became of it."""
        if not (SERVER and SERVER.url):
            self.skipTest("no Postgres to test with")
        table = "cut_" + uuid.uuid4().hex[:8]
        db = pg.connect(SERVER.url)
        self.addCleanup(db.close)
        db.simple("CREATE TABLE %s (id serial PRIMARY KEY, status text)" % table)
        self.addCleanup(db.simple, "DROP TABLE " + table)
        ws = os.path.join(self.tmp, "agent-cut")
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, ws)
        s = Session(home=os.path.join(self.tmp, "home"), workspace=ws, database=SERVER.url, start_review=False, watch_outside=False, log=lambda m: None)
        new = json.loads(s.call("sql", {"sql": "INSERT INTO %s (status) VALUES ('open') RETURNING id" % table})["content"][0]["text"].split("\n")[0])["rows"][0][0]
        s.call("write_file", {"path": "made.txt", "content": "order %s\n" % new})
        self.assertEqual(github.publish(github.Context(self.env(ws, "pull_request", {"pull_request": {"number": 7}}, REHEARSE_SESSION=s.dir))), 0)
        real = pg.Connection.simple

        def killed(c, sql):
            said = real(c, sql)
            if sql == "COMMIT":
                c.sock.close()
                raise KeyboardInterrupt
            return said
        with mock.patch.object(pg.Connection, "simple", killed), self.assertRaises(KeyboardInterrupt):
            self.say("/rehearse apply", url=SERVER.url)
        with mock.patch.object(github, "_under_way", lambda cdir: False):  # later on
            self.assertEqual(self.say("/rehearse check", url=SERVER.url), 0)
            self.assertIn("✅", self.fake.changeset_comment()["body"])
            self.assertEqual(self.say("/rehearse apply", url=SERVER.url), 0, self.fake.comments[7][-1]["body"])
        rows = db.query("SELECT id, status FROM %s" % table).rows
        self.assertEqual([r[1] for r in rows], ["open"])
        self.assertEqual(git(self.tmp, "--git-dir", self.remote, "show", "feature:made.txt").strip(), "order %d" % rows[0][0])

    def say(self, text, key="pro-key", url=None, **env):
        """Alice comments this, and the approval workflow runs with this database."""
        self.fake.licences["pro-key"] = {github.BENEFITS["pro"]}
        c = self.fake.user_comment(7, "alice", text)
        ev = {"action": "created", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": c, "sender": {"login": "alice", "type": "User"}}
        run = os.path.join(self.tmp, "run-%d" % c["id"])
        with mock.patch.dict(os.environ, dict(env, REHEARSE_DATABASE=url or "")):
            return github.main("run", self.env(run, "issue_comment", ev, REHEARSE_WORKDIR=run, REHEARSE_LICENSE_KEY=key))

    def test_the_branch_cannot_send_the_password_elsewhere(self):
        """Whoever can push to the branch can name another server in it. The workflow connects to the one that it names itself."""
        if not (SERVER and SERVER.url):
            self.skipTest("no Postgres to test with")
        with socket.socket() as elsewhere:
            elsewhere.bind(("127.0.0.1", 0))
            elsewhere.listen()
            elsewhere.setblocking(False)
            other = "postgres://agent@127.0.0.1:%d/shop" % elsewhere.getsockname()[1]
            ws = os.path.join(self.tmp, "agent-else")
            git(self.tmp, "clone", "-q", "-b", "feature", self.remote, ws)
            s = Session(home=os.path.join(self.tmp, "home"), workspace=ws, database=SERVER.url, start_review=False, watch_outside=False, log=lambda m: None)
            self.assertFalse(s.call("sql", {"sql": "SELECT 1"}).get("isError"))
            s.call("write_file", {"path": "new.txt", "content": "x\n"})
            path = os.path.join(s.dir, "state.json")
            with open(path, encoding="utf-8") as f:
                state = json.load(f)
            state["database"] = other
            with open(path, "w", encoding="utf-8") as f:
                json.dump(state, f)
            with mock.patch.dict(os.environ, {"PGPASSWORD": "of-the-real-one"}):
                self.assertEqual(github.publish(github.Context(self.env(ws, "pull_request", {"pull_request": {"number": 7}}, REHEARSE_SESSION=s.dir))), 0)
            for text in ("/rehearse check", "/rehearse apply"):
                self.say(text, url=SERVER.url, PGPASSWORD="of-the-real-one")
            with self.assertRaises(BlockingIOError):  # nobody has knocked
                elsewhere.accept()
        self.assertIn("This query can't be run again now", self.fake.changeset_comment()["body"])


for name in [n for n in dir(GitHubFlow) if n.startswith("test_")]:
    if name not in OnPullRequests.__dict__:
        setattr(OnPullRequests, name, None)  # those run in test_github
del GitHubFlow

if __name__ == "__main__":
    unittest.main()
