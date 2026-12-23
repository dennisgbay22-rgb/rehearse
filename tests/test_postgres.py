"""Postgres behind the sql tool, against a real Postgres: rehearsal, placeholders for new ids, drift, approval, and pull
requests. Skipped where there is no Postgres (see pgserver.py)."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest import mock

import pgserver
from helpers import ROOT, FakeAPI
from test_github import GitHubFlow, git

from rehearse import github, pg, plugins, postgres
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


class Client(PostgresCase):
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
        self.assertEqual([str(x) if type(x).__name__ == "Decimal" else x for x in row], [1, 2.5, "3.10", True, None, {"a": [1, "é"]}, "it's ü 名前", "\\x00ff", "{1,2}"])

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
            out = os.path.join(self.tmp, "c.der")
            made = subprocess.run(["openssl", "req", "-new", "-x509", "-nodes", "-days", "2", "-subj", "/CN=x", "-newkey"] + key + sign + [
                "-keyout", os.path.join(self.tmp, "k.pem"), "-outform", "DER", "-out", out], capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)
            with open(out, "rb") as f:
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
            import time
            os.makedirs(home)
            with open(os.path.join(home, "key.json"), "w", encoding="utf-8") as f:
                json.dump({"key": "T", "mark": hashlib.sha256(b"rehearse key T").hexdigest()[:16], "plan": plan, "checked": time.time()}, f)
        r = subprocess.run([sys.executable, "-m", "rehearse", "serve", "--workspace", self.tmp, "--database", url, "--port", "0"], input="", env=env,
                           capture_output=True, text=True, timeout=60)
        return r.returncode, r.stderr

    def test_it_comes_with_every_paid_plan(self):
        code, said = self.serve("free", SERVER.url)
        self.assertEqual(code, 1, said)
        self.assertIn("Postgres comes with the Pro plan. Start its 7-day free trial at %s, then run `rehearse key`" % github.CHECKOUT["pro"], said)
        for plan in ("pro", "team", "enterprise"):
            code, said = self.serve(plan, SERVER.url)
            self.assertEqual((code, "comes with" in said), (0, False), said)
        event = os.path.join(self.tmp, "event.json")
        for private in (False, True):
            with open(event, "w", encoding="utf-8") as f:
                json.dump({"repository": {"private": private}}, f)
            code, said = self.serve("free", SERVER.url, GITHUB_ACTIONS="true", GITHUB_REPOSITORY="acme/shop", GITHUB_EVENT_PATH=event)
            self.assertEqual((code, "give this step your key" in said), (int(private), private), said)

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
        db.simple("CREATE TABLE %s (id serial PRIMARY KEY, status text); INSERT INTO %s (status) VALUES ('open')" % (table, table))
        self.addCleanup(db.simple, "DROP TABLE " + table)
        self.fake.private = True
        ws = os.path.join(self.tmp, "agent-pg")
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, ws)
        s = Session(home=os.path.join(self.tmp, "home"), workspace=ws, database=SERVER.url, start_review=False, watch_outside=False, log=lambda m: None)
        for name, args in (("sql", {"sql": "SELECT status FROM %s" % table}), ("sql", {"sql": "UPDATE %s SET status = 'refunded' WHERE id = 1" % table})):
            out = s.call(name, args)
            self.assertFalse(out.get("isError"), out)
        ctx = github.Context(self.env(ws, "pull_request", {"pull_request": {"number": 7}}, REHEARSE_SESSION=s.dir))
        with mock.patch.dict(os.environ):
            os.environ.pop("PGPASSWORD", None)
            self.assertEqual(github.publish(ctx), 0)  # this step has no password, and says nothing about what it can't see
        body = self.fake.changeset_comment()["body"]
        for no in ("Something changed", "can't be reached", "Checked:"):
            self.assertNotIn(no, body)
        for folder, _, names in os.walk(os.path.join(ws, ".rehearse")):
            for name in names:
                with open(os.path.join(folder, name), "rb") as f:
                    self.assertNotIn(pgserver.PASSWORD.encode(), f.read(), name)
        self.fake.licences["pro-key"] = {github.BENEFITS["pro"]}
        for key, url, code, said in (("", SERVER.url, 1, "has no licence key"), ("pro-key", None, 1, "give the approval workflow this same URL with its password"),
                                     ("pro-key", SERVER.url, 0, "Applied #1")):
            self.assertEqual(self.say("/rehearse apply", key, url), code, self.fake.comments[7][-1]["body"])
            self.assertIn(said, self.fake.comments[7][-1]["body"])
            self.assertEqual(db.query("SELECT status FROM %s" % table).rows, [["open" if code else "refunded"]])

    def say(self, text, key="pro-key", url=None, **env):
        """Alice comments this, and the approval workflow runs with this database."""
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
