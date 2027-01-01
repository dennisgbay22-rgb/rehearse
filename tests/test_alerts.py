"""Alerts in Slack, Microsoft Teams or a webhook: what is said, when, and that they never get in the way."""
import contextlib
import io
import json
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from unittest import mock

from helpers import ROOT, RehearseCase

sys.path.insert(0, ROOT)

from rehearse import alerts, events, github  # noqa: E402
from rehearse.core import NoLookupHTTPServer  # noqa: E402
from test_github import GitHubFlow  # noqa: E402


class Hooks:
    """Stand-ins for the services' webhook addresses."""

    def __init__(self, status=200):
        self.got, self.status, self.slow = [], status, 0
        hooks = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                time.sleep(hooks.slow)
                hooks.got.append((self.path.strip("/"), body))
                self.send_response(hooks.status)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

        self.httpd = NoLookupHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d/" % self.httpd.server_address[1]

    def env(self, **more):
        return dict({"REHEARSE_SLACK_WEBHOOK": self.url + "slack", "REHEARSE_TEAMS_WEBHOOK": self.url + "teams",
                     "REHEARSE_ALERT_WEBHOOK": self.url + "json"}, **more)

    def wait(self, n, seconds=10):
        until = time.time() + seconds
        while len(self.got) < n and time.time() < until:
            time.sleep(0.05)
        return self.got

    def plain(self):
        return [b for kind, b in self.got if kind == "json"]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Shapes(unittest.TestCase):
    alert = {"event": "waiting", "title": "Rehearse: 2 changes are waiting for your approval", "where": "acme/shop #7",
             "lines": ["#1 POST <https://api.example.com> & more", "#2 Edit notes.txt"], "how": "Run it.",
             "link": "https://github.com/acme/shop/pull/7"}

    def test_slack(self):
        said = alerts.slack(self.alert)
        self.assertEqual(said["text"], self.alert["title"])
        self.assertIn("• #1 POST &lt;https://api.example.com&gt; &amp; more", said["blocks"][0]["text"]["text"])
        self.assertEqual(said["blocks"][2]["text"]["text"], "*<https://github.com/acme/shop/pull/7|Review>*")
        self.assertNotIn("button", json.dumps(said))  # an incoming webhook can't answer one, and Slack says so to whoever presses it
        self.assertIn("Run it.", alerts.slack(dict(self.alert, link=None))["blocks"][1]["elements"][0]["text"])

    def test_teams(self):
        card = alerts.teams(self.alert)["attachments"][0]
        self.assertEqual(card["contentType"], "application/vnd.microsoft.card.adaptive")
        self.assertEqual(card["content"]["actions"], [{"type": "Action.OpenUrl", "title": "Review",
                                                       "url": self.alert["link"]}])
        self.assertTrue(all(b["wrap"] for b in card["content"]["body"]))
        card = alerts.teams(dict(self.alert, lines=["[Approve here](https://evil.test)"]))["attachments"][0]
        self.assertEqual(card["content"]["body"][1]["text"], "- [Approve here] (https://evil.test)")

    def test_a_long_list_still_fits(self):
        said = []
        a = alerts.Alerts([], where="here")
        self.addCleanup(a.close)
        with mock.patch.object(a._queue, "put", said.append):
            events.emit("apply.stopped", drift=["名" * 500] * 30)
        self.assertEqual((len(said[0]["lines"]), said[0]["lines"][-1]), (12, "and 19 more"))
        self.assertLess(len(json.dumps(alerts.teams(said[0]))), 28_000)  # what Teams takes at most
        self.assertLessEqual(len(alerts.slack(said[0])["blocks"][0]["text"]["text"]), 3000)  # and Slack, in a block

    def test_only_https_addresses(self):
        self.assertEqual(alerts.places({"REHEARSE_SLACK_WEBHOOK": " https://hooks.slack.com/x "}),
                         [("slack", "https://hooks.slack.com/x")])
        self.assertEqual(alerts.places({}), [])
        with self.assertRaises(SystemExit) as e:
            alerts.places({"REHEARSE_TEAMS_WEBHOOK": "http://example.com/secret-part"})
        self.assertNotIn("secret-part", str(e.exception))


class Sending(unittest.TestCase):
    def alerts(self, hooks, **kw):
        a = alerts.Alerts([("json", hooks.url + "json")], where="here", quiet=0.2, **kw)
        self.addCleanup(hooks.close)
        self.addCleanup(a.close)
        return a

    def test_a_quiet_moment_after_the_last_change(self):
        hooks, waiting = Hooks(), []
        self.alerts(hooks, waiting=lambda: list(waiting))
        for n in range(1, 9):
            waiting.append({"n": n, "kind": "email", "title": "Email %d" % n})
            events.emit("change.staged", change=waiting[-1])
            time.sleep(0.05)
        self.assertEqual(hooks.got, [])  # still busy
        said = hooks.wait(1)[0][1]
        self.assertEqual(said["title"], "Rehearse: 8 changes are waiting for your approval")
        self.assertEqual(said["lines"], ["#%d Email %d" % (n, n) for n in range(1, 7)] + ["and 2 more"])
        events.emit("change.updated", change=waiting[0])  # the same list again says nothing new
        time.sleep(0.6)
        self.assertEqual(len(hooks.got), 1)

    def test_the_next_person_after_a_while(self):
        hooks, waiting = Hooks(), [{"n": 1, "kind": "email", "title": "One"}, {"n": 2, "kind": "email", "title": "Two"}]
        self.alerts(hooks, waiting=lambda: list(waiting), escalate=lambda: [(1, ["bob"]), (2, ["carol"])])
        events.emit("change.staged", change=waiting[0])
        hooks.wait(1)
        waiting.pop(0)  # the first is dealt with meanwhile
        said = hooks.wait(2)[1][1]
        self.assertEqual((said["title"], said["lines"]), ("Rehearse: Still waiting after 1 second", ["Now also for: bob", "Changes: #2"]))
        waiting.clear()
        time.sleep(1.5)
        self.assertEqual(len(hooks.got), 2)  # nothing waits any more, so carol isn't called

    def test_on_a_phone(self):
        hooks = Hooks()
        self.addCleanup(hooks.close)
        a = alerts.Alerts([("phone", hooks.url + "rehearse-7hq2xk9d")], where="here", link="https://github.com/a/b/pull/1")
        self.addCleanup(a.close)
        a.say("asked", "The agent is waiting", ["why"])
        path, said = hooks.wait(1)[0]
        self.assertEqual((path, said), ("", {"topic": "rehearse-7hq2xk9d", "title": "Rehearse: The agent is waiting", "message": "why\nhere",
                                             "priority": 4, "click": "https://github.com/a/b/pull/1"}))
        self.assertEqual(alerts.places({"REHEARSE_NTFY_TOPIC": "https://ntfy.sh/x-1"}), [("phone", "https://ntfy.sh/x-1")])
        for wrong in ("https://ntfy.sh", "https://ntfy.sh/", "http://ntfy.sh/x", "https://ntfy.sh/x?auth=1"):
            with self.assertRaises(SystemExit):
                alerts.places({"REHEARSE_NTFY_TOPIC": wrong})

    def test_a_phone_comes_with_pro_and_the_team_channels_with_team(self):
        for plan, kinds in (("free", set()), ("pro", {""}), ("team", {"", "json"})):
            hooks, said = Hooks(), []
            self.addCleanup(hooks.close)
            a = alerts.Alerts([("json", hooks.url + "json"), ("phone", hooks.url + "topic")], where="here", plan=lambda: plan, log=said.append)
            a.say("asked", "x", ["y"])
            a.close()
            self.assertEqual({k for k, _ in hooks.got}, kinds, plan)
            self.assertEqual(len(said), 2 - len(kinds), plan)

    def test_only_counts_when_asked(self):
        hooks = Hooks()
        waiting = [{"n": 1, "kind": "email", "title": "Email to ada@example.com"}, {"n": 2, "kind": "web", "title": "x"}]
        self.alerts(hooks, waiting=lambda: waiting, detail="counts")
        events.emit("change.staged", change=waiting[0])
        self.assertEqual(hooks.wait(1)[0][1]["lines"], ["1 web request, 1 email"])
        events.emit("change.failed", change=waiting[0], error="ada@example.com refused it")
        self.assertNotIn("ada", json.dumps(hooks.wait(2)[1][1]))

    def test_a_broken_or_slow_webhook_never_holds_up_the_work(self):
        hooks = Hooks(status=500)
        hooks.slow = 0.3
        a = self.alerts(hooks)
        t = time.time()
        events.emit("apply.requested", reason="need the id", changes=[3])
        self.assertLess(time.time() - t, 0.1)
        self.assertEqual(len(hooks.wait(2)), 2)  # tried twice, then left alone
        a.close()
        self.assertEqual(a.failed, 1)
        hooks.status, hooks.got[:] = 404, []
        b = self.alerts(hooks)
        events.emit("apply.requested", reason="again", changes=[3])
        b.close()
        self.assertEqual((len(hooks.got), b.failed), (1, 1))  # asking again won't help


    def test_one_that_goes_wrong_does_not_stop_the_next(self):
        """Whatever it is: the thread that sends them has to live on."""
        class Phones:
            told = []

            def tell(self, alert):
                self.told.append(alert["title"])
                if len(self.told) == 1:
                    raise PermissionError(13, "Access is denied", "phones.json")
        a = alerts.Alerts([("paired", Phones())], where="here")
        for n in range(3):
            a.say("asked", str(n), ["y"])
        a.close()
        self.assertEqual((Phones.told, a.failed), (["Rehearse: 0", "Rehearse: 1", "Rehearse: 2"], 1))


class WithAnAgent(RehearseCase):
    def more_env(self):
        self.hooks = Hooks()
        self.addCleanup(self.hooks.close)
        return self.hooks.env(REHEARSE_ALERT_AFTER="0.4", SHOP_KEY="sk-very-secret")

    def start(self, extra=()):
        super().start(["--secret", "SHOP_KEY@127.0.0.1"] + list(extra))

    def test_the_whole_day(self):
        self.ok("send_email", to="ada@example.com", subject="Refund", body="The private part")
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", headers={"X-Key": "${secret:SHOP_KEY}"},
                body={"title": "x"})
        got = self.hooks.wait(3)
        self.assertEqual(sorted(kind for kind, _ in got), ["json", "slack", "teams"])
        said = self.hooks.plain()[0]
        self.assertEqual((said["event"], said["title"]), ("waiting", "Rehearse: 2 changes are waiting for your approval"))
        self.assertTrue(said["where"].startswith("ws on "), said["where"])
        self.ok("read_file", path="notes.txt")
        with open(os.path.join(self.ws, "notes.txt"), "a", encoding="utf-8") as f:
            f.write("moved\n")
        self.assertTrue(self.apply()["problems"])
        self.hooks.wait(6)
        self.assertEqual(self.hooks.plain()[1]["title"], "Rehearse: Nothing was applied: something changed since the rehearsal")
        for never in ("The private part", "sk-very-secret", self.info["key"]):
            self.assertNotIn(never, json.dumps(self.hooks.got))

    def test_an_agent_that_leaves_at_once_still_tells(self):
        self.stop()
        self.env["REHEARSE_ALERT_AFTER"] = "600"
        self.start()
        self.ok("write_file", path="a.txt", content="x\n")
        self.stop()
        self.assertEqual(self.hooks.wait(3)[-1][1].get("title", "Rehearse: 1 change is waiting for your approval"),
                         "Rehearse: 1 change is waiting for your approval")
        self.assertEqual(len(self.hooks.got), 3)


    def test_in_a_run_on_github_only_the_step_that_publishes_tells(self):
        """The agent's own Rehearse has no review page there that anyone could open."""
        self.stop()
        self.env.update(GITHUB_RUN_ID="1", GITHUB_RUN_ATTEMPT="1", GITHUB_JOB="agent")
        self.start()
        self.ok("write_file", path="a.txt", content="x\n")
        self.stop()
        time.sleep(0.5)
        self.assertEqual(self.hooks.got, [])


class OnGitHub(GitHubFlow):
    def setUp(self):
        super().setUp()
        self.hooks = Hooks()
        self.addCleanup(self.hooks.close)
        p = mock.patch.dict(os.environ, self.hooks.env())
        p.start()
        self.addCleanup(p.stop)

    def test_a_link_to_the_pull_request(self):
        tell = alerts.start(where="acme/shop")
        self.publish()
        tell.close()
        said = self.hooks.plain()[-1]
        self.assertEqual((said["where"], said["link"]), ("acme/shop #7", "https://github.com/acme/shop/pull/7"))
        self.assertRegex(said["title"], r"^Rehearse: \d+ changes are waiting for your approval$")
        self.hooks.got[:] = []
        self.fake.files[("main", ".github/rehearse.json")] = json.dumps({"budgets": {"email": "0/day"}})
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertEqual(self.hooks.plain()[-1]["title"], "Rehearse: Nothing was applied: the budget is used up")

    def test_on_a_private_repository_the_step_that_posts_needs_the_key_too(self):
        self.fake.private = True
        self.fake.licences["team-key"] = {github.BENEFITS["team"]}
        for key, alerted in (("", 0), ("team-key", 1)):
            ws, s = self.work()
            env = self.env(ws, "pull_request", {"pull_request": {"number": 7}}, REHEARSE_SESSION=s.dir, REHEARSE_LICENSE_KEY=key)
            said = io.StringIO()
            with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
                self.assertEqual(github.main("publish", env), 0)
            self.assertEqual(len(self.hooks.plain()), alerted)
            self.assertEqual("give this step your key too, in `license-key`" in said.getvalue(), not key, said.getvalue())


for name in [n for n in dir(GitHubFlow) if n.startswith("test_")]:
    if name not in OnGitHub.__dict__:
        setattr(OnGitHub, name, None)  # those run in test_github
del GitHubFlow

if __name__ == "__main__":
    unittest.main()
