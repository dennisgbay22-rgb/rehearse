"""Plugins: notices of what happens, other databases, a guard in front of the review page, options and commands."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

from helpers import DIRECT, ROOT

sys.path.insert(0, ROOT)

from rehearse import events, plugins  # noqa: E402
from rehearse.core import strip_password  # noqa: E402
from rehearse.session import Session, _sqlite_path  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


class PluginCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rehearse-plugins-")
        self.ws = os.path.join(self.tmp, "ws")
        os.makedirs(self.ws)
        with open(os.path.join(self.ws, "a.txt"), "w", newline="\n", encoding="utf-8") as f:
            f.write("one\n")
        self.env = dict(os.environ, REHEARSE_PLUGINS="dummy_plugin")
        os.environ["REHEARSE_PLUGINS"] = "dummy_plugin"
        os.environ.pop("DUMMY_GUARD", None)
        plugins.reset()
        import dummy_plugin
        self.dummy = dummy_plugin
        dummy_plugin.NOTICES.clear()
        dummy_plugin.FakeBackend.instances.clear()
        self.sessions = []

    def tearDown(self):
        for s in self.sessions:
            if s.review:
                s.review.close()
        events.forget(self.dummy.NOTICES.append)
        os.environ.pop("REHEARSE_PLUGINS", None)
        os.environ.pop("DUMMY_GUARD", None)
        plugins.reset()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def session(self, **kw):
        kw.setdefault("start_review", False)
        s = Session(home=os.path.join(self.tmp, "home"), workspace=self.ws, watch_outside=False,
                    log=lambda m: None, new=True, **kw)
        self.sessions.append(s)
        return s

    def notices(self, name):
        return [n for n in self.dummy.NOTICES if n.get("event") == name]


class Notices(PluginCase):
    def test_every_step_is_noticed_and_attributed(self):
        s = self.session()
        self.assertEqual(len(self.notices("dummy.session")), 1)
        self.assertEqual(self.notices("session.started")[0]["workspace"], s.root)
        s.call("write_file", {"path": "a.txt", "content": "two\n"})
        s.call("write_file", {"path": "b.txt", "content": "new\n"})
        staged = self.notices("change.staged")
        self.assertEqual([n["change"]["n"] for n in staged], [1, 2])
        self.assertEqual(staged[0]["actor"]["type"], "agent")
        self.assertEqual(staged[0]["change"]["title"], "Edit a.txt")
        s.apply(["u1"], actor=events.person("alice", via="test"))
        applied = self.notices("change.applied")
        self.assertEqual(applied[0]["change"]["n"], 1)
        self.assertEqual(applied[0]["actor"]["name"], "alice")
        self.assertEqual(self.notices("apply.started")[0]["changes"], [1])
        s.discard(["u2"])
        gone = self.notices("change.discarded")
        self.assertEqual(gone[0]["change"]["n"], 2)
        self.assertEqual(gone[0]["actor"]["type"], "person")  # this computer's user, without a sign-in
        self.assertNotIn("two", json.dumps(self.dummy.NOTICES))  # what files say is not in notices

    def test_a_failing_listener_changes_nothing(self):
        def broken(notice):
            raise RuntimeError("the audit trail is down")
        events.listen(broken)
        try:
            s = self.session()
            s.call("write_file", {"path": "a.txt", "content": "two\n"})
            self.assertEqual(s.apply(["u1"])["applied"], ["u1"])
        finally:
            events.forget(broken)

    def test_plugins_can_be_turned_off(self):
        os.environ["REHEARSE_PLUGINS"] = "none"
        plugins.reset()
        self.assertEqual(plugins.load().names, [])


class Databases(PluginCase):
    def test_a_plugin_database_takes_the_sql_tool(self):
        s = self.session(database="fake://agent:s3cret@db.internal/shop")
        self.assertEqual(s.state["database"], "fake://agent@db.internal/shop")
        backend = self.dummy.FakeBackend.instances[-1]
        self.assertIn("s3cret", backend.url)  # in memory only
        with open(os.path.join(s.dir, "state.json"), encoding="utf-8") as f:
            self.assertNotIn("s3cret", f.read())
        spec = next(t for t in s.tool_specs() if t["name"] == "sql")
        self.assertEqual(spec["description"], "Run SQL on the fake database.")
        out = s.call("sql", {"sql": "UPDATE t SET x = 1"})
        self.assertEqual(out["content"][0]["text"], "staged on the fake database")
        report = s.apply(["u1"])
        self.assertEqual(report["applied"], ["u1"])
        self.assertEqual(backend.committed, ["u1"])
        self.assertGreaterEqual(backend.resets, 1)

    def test_without_the_plugin_the_database_is_explained(self):
        os.environ["REHEARSE_PLUGINS"] = "none"
        plugins.reset()
        with self.assertRaises(SystemExit) as e:
            self.session(database="mysql://db.internal/shop")
        self.assertIn("mysql databases need a plugin. Built in: SQLite, with --sqlite PATH, and Postgres.", str(e.exception))

    def test_sqlite_urls_and_passwords(self):
        self.assertEqual(_sqlite_path("sqlite:///shop.db"), "shop.db")
        self.assertEqual(_sqlite_path("sqlite:////var/db/shop.db"), "/var/db/shop.db")
        self.assertEqual(_sqlite_path("shop.db"), "shop.db")
        self.assertEqual(strip_password("postgres://u:p@h:5432/d?sslmode=require&password=x"),
                         "postgres://u@h:5432/d?sslmode=require")
        db = os.path.join(self.ws, "shop.db")
        s = self.session(database="sqlite:///" + db.lstrip("/") if os.name == "nt" else "sqlite:///" + db)
        self.assertEqual(os.path.normcase(s.sqlite), os.path.normcase(db))
        self.assertIsNone(s.database)


class Guard(PluginCase):
    def call(self, s, path, body=None, user=None):
        headers = {"X-Rehearse-Key": s.review.key}
        if user:
            headers["X-Test-User"] = user
        data = json.dumps(body).encode() if body is not None else None
        if data:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (s.review.port, path), data=data, headers=headers)
        try:
            with DIRECT.open(req, timeout=10) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            return e.code, None

    def test_the_guard_decides_who_sees_and_who_applies(self):
        os.environ["DUMMY_GUARD"] = "1"
        s = self.session(start_review=True)
        s.call("write_file", {"path": "a.txt", "content": "two\n"})
        self.assertEqual(self.call(s, "/api/changes")[0], 401)
        code, data = self.call(s, "/api/changes", user="viewer")
        self.assertEqual(code, 200)
        self.assertEqual((data["viewer"]["name"], data["may_act"]), ("viewer", False))
        self.assertEqual(self.call(s, "/api/apply", {"ids": ["u1"]}, user="viewer")[0], 403)
        self.assertEqual(self.notices("review.denied")[-1]["actor"]["name"], "viewer")
        code, report = self.call(s, "/api/apply", {"ids": ["u1"]}, user="alice")
        self.assertEqual((code, report["applied"]), (200, ["u1"]))
        self.assertEqual(self.notices("change.applied")[-1]["actor"],
                         {"type": "person", "name": "alice", "via": "test sign-in"})


class Commandline(PluginCase):
    def run_cli(self, *args):
        env = dict(self.env, PYTHONPATH=os.pathsep.join([ROOT, HERE]))
        return subprocess.run([sys.executable, "-m", "rehearse"] + list(args), env=env, capture_output=True,
                              text=True, timeout=60)

    def test_plugins_add_options_and_commands(self):
        self.assertIn("--dummy-flag", self.run_cli("serve", "--help").stdout)
        self.assertIn("dummy ran with 5", self.run_cli("dummy", "--x", "5").stdout)
        self.assertIn("(with dummy_plugin)", self.run_cli("--version").stdout)


if __name__ == "__main__":
    unittest.main()
