"""The three frictions from the review of 0.1: typed tool schemas, branching on results the agent can't see yet,
and agents that change things around Rehearse. Plus secrets that only go where they belong."""
import json
import os
import subprocess
import sys
import threading
import time
import unittest

from helpers import ROOT, RehearseCase

sys.path.insert(0, ROOT)


class TypedSchemas(RehearseCase):
    def test_placeholders_fit_typed_fields_and_real_values_are_checked(self):
        tools = {t["name"]: t for t in self.client.list_tools()}
        number = tools["add_comment"]["inputSchema"]["properties"]["number"]
        self.assertIn({"type": "integer"}, number["anyOf"])
        self.assertIn("rehearse_when", tools["add_comment"]["inputSchema"]["properties"])
        self.assertNotIn("rehearse_when", tools["get_issue"]["inputSchema"]["properties"])
        i = self.token(self.ok("create_issue", title="Bug"))
        self.ok("add_comment", number=i + ".number", text="Fixed in the next release")
        self.ok("add_comment", number=i + ".html_url", text="this one is wrong")
        text, err = self.tool("add_comment", number=7)
        self.assertTrue(err)
        self.assertIn("needs text", text)
        report = self.apply()
        self.assertEqual(report["applied"], ["u1", "u2"])
        self.assertIn("must be integer, not string", report["stopped"]["error"])
        comments = self.upstream_calls("add_comment")
        self.assertEqual(comments, [{"tool": "add_comment", "args": {"number": 42, "text": "Fixed in the next release"}}])


class Conditions(RehearseCase):
    def test_actions_branch_on_real_results(self):
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "x"}))
        self.ok("send_email", to="big@example.com", subject="big", body="ticket %s.id" % t, when=t + ".id > 1000")
        self.ok("send_email", to="small@example.com", subject="small", body="ticket %s.id" % t, when=t + ".id <= 1000")
        f = self.token(self.ok("http_request", method="POST", url=self.api.url + "/fail", body={},
                               accept_status=[500]))
        self.ok("send_email", to="ops@example.com", subject="down", body="the service said %s._status" % f,
                when="%s._status == 500 and %s.id >= 500" % (f, t))
        big = self.changes()["units"][1]["token"]
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"about": big + ".message_id"})
        self.assertIn("can't be read", self.tool("send_email", to="a@b.c", subject="x", body="y",
                                                 when="%s.id >" % t)[0])
        self.assertIn("can only use these functions", self.tool("send_email", to="a@b.c", subject="x", body="y",
                                                  when="__import__('os') or %s" % t)[0])
        self.assertIn("is not a placeholder", self.tool("send_email", to="a@b.c", subject="x", body="y",
                                                         when="total > 1 and %s" % t)[0])
        report = self.apply()
        self.assertIsNone(report["stopped"], report)
        statuses = {u["n"]: u["status"] for u in self.changes()["units"]}
        self.assertEqual(statuses, {1: "applied", 2: "skipped", 3: "applied", 4: "applied", 5: "applied",
                                    6: "skipped"})
        self.assertEqual(sorted(m["to"][0] for m in self.smtp.messages), ["ops@example.com", "small@example.com"])
        self.assertIn("the service said 500", next(m for m in self.smtp.messages if m["to"] == ["ops@example.com"])["data"])
        self.assertEqual(len([r for r in self.api.writes() if r["path"] == "/tickets"]), 1)


class ApplyNow(RehearseCase):
    def _ask(self, out):
        out["text"] = self.client.call("rehearse_apply_now", {"changes": [1], "reason": "I need the ticket number"})

    def test_the_agent_can_ask_for_a_real_result_and_the_user_decides(self):
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "now"})
        out = {}
        th = threading.Thread(target=self._ask, args=(out,))
        th.start()
        for _ in range(100):
            reqs = self.changes()["requests"]
            if reqs:
                break
            time.sleep(0.05)
        self.assertEqual(reqs[0]["reason"], "I need the ticket number")
        self.assertEqual(reqs[0]["ns"], [1])
        report = self.api_call("/api/apply", {"ids": [], "request": reqs[0]["id"]})
        self.assertEqual(report["applied"], ["u1"])
        th.join(10)
        text = out["text"]["content"][0]["text"]
        self.assertIn("Real result", text)
        self.assertIn('"id": 500', text)
        self.assertEqual(self.changes()["requests"], [])

        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "later"})
        out2 = {}
        th = threading.Thread(target=lambda: out2.setdefault("text", self.client.call(
            "rehearse_apply_now", {"changes": [2], "reason": "please"})))
        th.start()
        for _ in range(100):
            reqs = self.changes()["requests"]
            if reqs:
                break
            time.sleep(0.05)
        self.assertEqual(self.api_call("/api/decline", {"request": reqs[0]["id"], "note": "not tonight"}), {"ok": True})
        th.join(10)
        self.assertIn("decided not to apply #2 now: not tonight", out2["text"]["content"][0]["text"])
        self.assertEqual(len(self.api.writes()), 1)


class Secrets(RehearseCase):
    def setUp(self):
        super().setUp()
        self.stop()
        self.env["API_TOKEN"] = "s3cr3t-value-123"
        self.start(["--new", "--secret", "API_TOKEN@127.0.0.1"])

    def test_secrets_go_only_where_they_belong_and_are_never_seen_or_kept(self):
        tools = {t["name"]: t for t in self.client.list_tools()}
        self.assertIn("${secret:API_TOKEN} for 127.0.0.1", tools["http_request"]["description"])
        out = self.ok("http_request", url=self.api.url + "/echo",
                      headers={"Authorization": "Bearer ${secret:API_TOKEN}"})
        self.assertIn("Bearer ${secret:API_TOKEN}", out)
        self.assertNotIn("s3cr3t-value-123", out)
        self.assertEqual(self.api.requests[-1]["headers"]["Authorization"], "Bearer s3cr3t-value-123")
        wrong = self.api.url.replace("127.0.0.1", "localhost")
        self.assertIn("can only be sent to 127.0.0.1", self.tool(
            "http_request", url=wrong + "/echo", headers={"X": "${secret:API_TOKEN}"})[0])
        self.assertIn("not a secret Rehearse can send", self.tool(
            "http_request", url=self.api.url + "/echo", headers={"X": "${secret:OTHER}"})[0])
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "with key"},
                headers={"Authorization": "Bearer ${secret:API_TOKEN}"})
        self.assertEqual(self.unit(1)["detail"]["headers"]["Authorization"], "Bearer ${secret:API_TOKEN}")
        self.assertEqual(self.api_call("/api/check")["drift"], [])
        self.assertEqual(self.apply()["applied"], ["u1"])
        self.assertEqual(self.api.writes()[0]["headers"]["Authorization"], "Bearer s3cr3t-value-123")
        sdir = os.path.join(self.home, "sessions", self.changes()["session"])
        for root, _, files in os.walk(sdir):
            for name in files:
                with open(os.path.join(root, name), "rb") as f:
                    self.assertNotIn(b"s3cr3t-value-123", f.read(), name)


class OutsideChanges(RehearseCase):
    def _baseline(self):
        sdir = os.path.join(self.home, "sessions", self.changes()["session"])
        for _ in range(200):
            if os.path.exists(os.path.join(sdir, "manifest.json")):
                return
            time.sleep(0.02)
        raise AssertionError("no baseline")

    def test_changes_made_around_rehearse_are_shown(self):
        self._baseline()
        time.sleep(0.01)
        with open(os.path.join(self.ws, "notes.txt"), "a", encoding="utf-8") as f:
            f.write("written by the agent's own tool\n")
        with open(os.path.join(self.ws, "new.py"), "w", encoding="utf-8") as f:
            f.write("print('hi')\n")
        self.ok("write_file", path="staged.txt", content="through Rehearse\n")
        self.assertIn("2 file(s) changed outside it", self.ok("rehearse_status"))
        outside = self.api_call("/api/check")["outside"]
        self.assertEqual(outside, [{"path": "new.py", "change": "added"}, {"path": "notes.txt", "change": "modified"}])
        self.ok("sql", sql="UPDATE orders SET status = 'x' WHERE id = 1")
        self.assertEqual(self.apply()["applied"], ["u1", "u2"])
        self.assertEqual(self.api_call("/api/check")["outside"], [])


class Setup(unittest.TestCase):
    def test_setup_writes_the_configs_and_keeps_what_was_there(self):
        import tempfile
        tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(tmp, ".claude"))
        with open(os.path.join(tmp, ".claude", "settings.json"), "w", encoding="utf-8") as f:
            json.dump({"permissions": {"deny": ["Read(./.env)"]}, "model": "opus"}, f)
        env = dict(os.environ, PYTHONPATH=ROOT, HOME=tmp)
        env.pop("GITHUB_ACTIONS", None)  # GitHub runs these tests too, and a public repository's runs have everything for free
        run = lambda *a: subprocess.run([sys.executable, "-m", "rehearse", "setup"] + list(a), env=env,
                                        capture_output=True, text=True, check=True).stdout
        out = run("claude-code", "--dir", tmp, "--sqlite", "app.db")
        self.assertIn("approve the rehearse server", out)
        with open(os.path.join(tmp, ".mcp.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["mcpServers"]["rehearse"],
                             {"type": "stdio", "command": "rehearse", "args": ["serve", "--sqlite", "app.db"]})
        with open(os.path.join(tmp, ".claude", "settings.json"), encoding="utf-8") as f:
            st = json.load(f)
        self.assertEqual(st["model"], "opus")
        self.assertEqual(st["permissions"]["deny"], ["Read(./.env)", "Edit", "Write", "MultiEdit", "NotebookEdit",
                                                     "Bash"])
        self.assertEqual(st["permissions"]["allow"], ["mcp__rehearse"])
        run("claude-code", "--dir", tmp)
        with open(os.path.join(tmp, ".claude", "settings.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["permissions"]["deny"].count("Bash"), 1)
        with open(os.path.join(tmp, "shop.json"), "w", encoding="utf-8") as f:
            json.dump({"openapi": "3.0.3", "paths": {}}, f)
        run("claude-code", "--dir", tmp, "--api", "https://shop.test=shop.json")
        with open(os.path.join(tmp, ".mcp.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["mcpServers"]["rehearse"]["args"], ["serve", "--api", "https://shop.test=shop.json"])
        run("cursor", "--dir", tmp, "--sqlite", "app.db", "--api", "https://shop.test=shop.json")
        with open(os.path.join(tmp, ".cursor", "mcp.json"), encoding="utf-8") as f:  # Cursor and Claude Desktop start it anywhere
            self.assertEqual(json.load(f)["mcpServers"]["rehearse"]["args"][3:], [
                "--api", "https://shop.test=" + os.path.join(tmp, "shop.json"), "--sqlite", os.path.join(tmp, "app.db")])
        for wrong, says in ((["--budget", "email=20/day"], "comes with the Pro plan"), (["--database", "postgres://db/shop"], "Postgres comes with the Pro plan"),
                            (["--budget", "email=lots"], "--budget takes KIND=N"),
                            (["--secret", "KEY"], "KEY"), (["--api", "gone.json"], "can't read"), (["--undo", "gone.json"], "undo rules")):
            r = subprocess.run([sys.executable, "-m", "rehearse", "setup", "cursor", "--dir", os.path.join(tmp, ".claude")] + wrong,
                               env=dict(env, REHEARSE_HOME=os.path.join(tmp, "home")), capture_output=True, text=True)
            self.assertEqual(r.returncode, 1, wrong)
            self.assertIn(says, r.stderr)
            self.assertFalse(os.path.exists(os.path.join(tmp, ".claude", ".cursor")), wrong)
        if sys.platform.startswith("linux"):
            run("claude-desktop", "--dir", tmp)
            with open(os.path.join(tmp, ".config", "Claude", "claude_desktop_config.json"), encoding="utf-8") as f:
                entry = json.load(f)["mcpServers"]["rehearse"]
            self.assertEqual(entry["args"][:4], ["-m", "rehearse", "serve", "--workspace"])


if __name__ == "__main__":
    unittest.main()
