"""Rules on pull requests: who has to approve, who may stand in, what happens by itself, and what a branch can't do."""
import glob
import json
import os
import re
import sys
import threading
import time
import unittest
import uuid
from unittest import mock

from helpers import ROOT  # noqa: F401 - puts Rehearse on the path
from rehearse import github
from rehearse.session import Session
from test_github import GitHubFlow, called, git, seen


class RulesFlow(GitHubFlow):
    def policy(self, branch="main", **found):
        self.fake.files[(branch, ".github/rehearse.json")] = json.dumps(found)

    def staged(self, *calls):
        """An agent stages these and its run publishes them on the pull request."""
        ws = os.path.join(self.tmp, "agent-%s" % uuid.uuid4().hex)
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, ws)
        s = Session(home=os.path.join(self.tmp, "home"), workspace=ws, sqlite=os.path.join(ws, "shop.db"), start_review=False,
                    watch_outside=False, log=lambda m: None, new=True)
        out = []
        for name, args in calls:
            args = json.loads(re.sub(r"\{(\d+)\}", lambda m: github.refs_in(out[int(m.group(1)) - 1])[0], json.dumps(args)))
            r = s.call(name, args)
            self.assertFalse(r.get("isError"), r)
            out.append(r["content"][0]["text"])
        ctx = github.Context(self.env(ws, "pull_request", {"pull_request": {"number": 7}}, REHEARSE_SESSION=s.dir))
        self.assertEqual(github.publish(ctx), 0)

    def ticket(self, amount, **more):
        return "http_request", {"method": "POST", "url": self.api.url + "/tickets", "body": dict({"title": "t", "amount": amount}, **more)}

    def clock(self, **env):
        ws = os.path.join(self.tmp, "tick-%s" % uuid.uuid4().hex)
        return github.main("run", self.env(ws, "schedule", {"schedule": "7 * * * *"}, REHEARSE_WORKDIR=ws, **env))

    def later(self, seconds):
        """As if so much time has gone by since the changeset was published."""
        real = time.time
        return mock.patch.object(github.time, "time", lambda: real() + seconds)

    def last(self):
        return seen(self.fake.comments[7][-1]["body"])

    ALLOW = {"name": "Small", "on": "web", "do": "allow", "most": "2/day", "when": "host == '127.0.0.1' and path == '/tickets' and 0 < args.amount <= 50"}
    BIG = {"name": "Big", "on": "web", "do": "ask", "approvers": ["carol"], "when": "args.amount > 500"}

    def test_finance_for_large_amounts(self):
        self.policy(rules=[self.BIG])
        self.staged(self.ticket(40), self.ticket(900))
        self.assertIn('**Rules:**\n\n- #2: The rule "Big" asks for an approval from carol.', seen(self.fake.changeset_comment()["body"]))
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn('#2: the rule "Big" asks for 1 approval from @carol, and has 0', self.last())
        self.assertEqual(self.api.tickets, {})
        self.assertEqual(self.comment_event("mallory", "/rehearse approve"), 1)  # nobody named her
        self.assertEqual(self.comment_event("alice", "/rehearse apply 1"), 0)    # the small one needs nobody else
        self.assertEqual(len(self.api.tickets), 1)
        self.assertEqual(self.comment_event("carol", "/rehearse approve"), 0)    # who has no write access, but whom the rule names
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0)
        self.assertEqual(len(self.api.tickets), 2)

    def test_finance_alone_is_not_enough_where_others_must_approve(self):
        self.policy(rules=[self.BIG], approvers=["alice"])
        self.staged(self.ticket(900))
        self.assertEqual(self.comment_event("carol", "/rehearse apply"), 1)
        self.assertEqual(self.api.tickets, {})
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0)

    def test_a_block_cannot_be_applied_by_anyone(self):
        self.policy(rules=[{"name": "Never", "on": "web", "do": "block", "when": "args.amount == 13", "why": "Bad luck"}])
        self.staged(self.ticket(13), self.ticket(14))
        for words in ("/rehearse apply", "/rehearse apply anyway", "/rehearse apply 1"):
            self.assertEqual(self.comment_event("alice", words), 1)
            self.assertIn('#1: The rule "Never" doesn\'t allow this: Bad luck', self.last())
        self.assertEqual(self.api.tickets, {})
        self.assertEqual(self.comment_event("alice", "/rehearse apply 2"), 0)

    def test_escalation_after_a_while(self):
        self.policy(approvers=["alice"], escalate=[{"after": "4h", "to": ["bob"]}, {"after": "1d", "to": ["dave"]}])
        self.staged(self.ticket(40))
        self.assertEqual(self.comment_event("bob", "/rehearse apply"), 1)
        self.assertEqual(self.clock(), 0)
        before = len(self.fake.comments[7])
        with self.later(5 * 3600):
            for _ in range(3):  # it is said once
                self.assertEqual(self.clock(), 0)
        self.assertEqual(len(self.fake.comments[7]), before + 1)
        self.assertIn("⏰ @bob: #1 has been waiting for 4 hours", self.last())
        self.assertNotIn("dave", self.last())
        self.assertEqual(self.api.tickets, {})  # waiting never approves anything
        self.assertEqual(self.comment_event("bob", "/rehearse apply"), 1)  # and without the wait he still may not
        with self.later(5 * 3600):
            c = self.fake.user_comment(7, "bob", "/rehearse apply")
            c["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 1))
            ws = os.path.join(self.tmp, "late")
            ev = {"action": "created", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": c, "sender": {"login": "bob", "type": "User"}}
            self.assertEqual(github.main("run", self.env(ws, "issue_comment", ev, REHEARSE_WORKDIR=ws)), 0, self.last())
        self.assertEqual(len(self.api.tickets), 1)

    def test_escalation_lowers_no_number(self):
        self.policy(approvers=["alice", "erin"], required_approvals=2, escalate=[{"after": "1h", "to": ["bob"]}])
        self.staged(self.ticket(40))
        with self.later(2 * 3600):
            self.assertEqual(self.comment_event("bob", "/rehearse apply"), 1)
            self.assertIn("needs 2 approvals under the repository's policy, and has 1 (@bob)", self.last())
            self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0)
        self.assertEqual(len(self.api.tickets), 1)

    def test_what_is_allowed_happens_without_anyone(self):
        self.policy(rules=[self.ALLOW, self.BIG])
        self.staged(self.ticket(40), self.ticket(900), self.ticket(30), self.ticket(20))
        self.assertEqual(self.api.tickets, {})  # never in the agent's own job
        self.assertEqual(self.clock(), 0)
        self.assertEqual(len(self.api.tickets), 2)  # its two of the day
        self.assertIn('✅ #1 happened: "Small" allows it in advance.', self.last())
        self.assertIn("2 changes are waiting", self.fake.statuses[-1]["description"])
        self.assertIn('#4: The rule "Small" would allow this, within its limits (2 a day).', seen(self.fake.changeset_comment()["body"]))  # why it still waits
        for _ in range(2):
            self.clock()
        self.assertEqual(len(self.api.tickets), 2)
        self.assertEqual(self.comment_event("alice", "/rehearse apply 4"), 0)  # beyond that, people decide as ever
        self.assertEqual(len(self.api.tickets), 3)

    def test_one_result_opens_the_way_for_the_next(self):
        self.policy(rules=[dict(self.ALLOW, most="9/day"), {"name": "Mail", "on": "email", "do": "allow", "most": "9/day", "when": "within(domains, ['example.com'])"}])
        self.staged(self.ticket(40), ("send_email", {"to": "ada@example.com", "subject": "x", "body": "{1}.url"}))
        self.clock()
        self.assertEqual(len(self.smtp.messages), 1)
        self.assertIn("http://example.test/t/500", self.smtp.messages[0]["data"])
        self.assertEqual(self.fake.statuses[-1]["state"], "success")

    def test_a_branch_cannot_allow_itself_anything(self):
        """Anyone who can push can make a branch with rules of its own, and aim a pull request at it."""
        hook = {"before": [{"command": [sys.executable, "-c", "open(%r, 'w').close()" % os.path.join(self.tmp, "ran")]}]}
        yes = {"name": "All", "on": "everything", "do": "allow", "most": "99/day"}
        grant = {"name": "g", "on": "web", "most": "99/day", "until": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(time.time() + 3600))}
        for main in (None, {"approvers": ["alice"]}, {"rules": [self.BIG]}):
            self.fake.files.clear()
            if main is not None:
                self.policy(**main)
            self.policy("mine", rules=[yes], grants=[grant], hooks=hook, judge=hook["before"][0], escalate=[{"after": "1m", "to": ["mallory"]}])
            self.fake.pulls[7]["base"]["ref"] = "mine"
            self.fake.comments.pop(7, None)
            self.staged(self.ticket(40 if main else 41))
            with self.later(3600):
                self.clock()
                self.assertEqual(self.comment_event("mallory", "/rehearse apply"), 1)
            self.assertEqual(self.api.tickets, {}, main)
            self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.last())  # and when it does happen, its programs don't run
            self.api.tickets.clear()
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "ran")))

    def test_a_changeset_that_was_tampered_with(self):
        self.policy(rules=[self.ALLOW])
        self.staged(self.ticket(900))
        ws = os.path.join(self.tmp, "tamper")
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, ws)
        path = glob.glob(os.path.join(glob.escape(ws), ".rehearse", "*", "state.json"))[0]
        with open(path, encoding="utf-8") as f:
            text = f.read()
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text.replace('"amount": 900', '"amount": 9'))
        git(ws, "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-qam", "x")
        git(ws, "push", "-q")
        self.clock()
        self.assertEqual(self.api.tickets, {})

    def test_checks_run_from_the_default_branch(self):
        """The pull request's own files are the agent's. A check that ran from there would be whatever the agent made of it."""
        seed = os.path.join(self.tmp, "hooks")
        git(self.tmp, "clone", "-q", self.remote, seed)
        ran = os.path.join(self.tmp, "ran.txt")

        def commit(branch, says):
            git(seed, "checkout", "-q", branch)
            with open(os.path.join(seed, "check.py"), "w", encoding="utf-8", newline="\n") as f:
                f.write("import os\nopen(%r, 'a').write(':'.join([%r] + [os.environ.get(k, '') for k in ('GITHUB_TOKEN', 'STRIPE_KEY', 'REHEARSE_PULL_REQUEST')]) + '\\n')\n" % (ran, says))
            git(seed, "add", "-A")
            git(seed, "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-qm", "x")
            git(seed, "push", "-q", "origin", branch)
        commit("main", "ours")
        commit("feature", "THEIRS")
        self.policy(hooks={"before": [{"command": [sys.executable, "check.py"]}], "after": [{"command": [sys.executable, "check.py"]}]})
        self.staged(self.ticket(40))
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "t0ken", "STRIPE_KEY": "sk"}):
            c = self.fake.user_comment(7, "alice", "/rehearse apply")
            ws = os.path.join(self.tmp, "h")
            ev = {"action": "created", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": c, "sender": {"login": "alice", "type": "User"}}
            self.assertEqual(github.main("run", self.env(ws, "issue_comment", ev, REHEARSE_WORKDIR=ws, REHEARSE_SECRETS="STRIPE_KEY@api.stripe.com")), 0, self.last())
        with open(ran, encoding="utf-8") as f:
            self.assertEqual(f.read().split(), ["ours:::7"] * 2)

    def test_the_judge_on_a_pull_request(self):
        code = "import json,sys; m=json.load(sys.stdin); print(json.dumps({'summary': '@everyone <b>fine</b> `x`', 'changes': [{'n': c['n'], 'say': 'fine'} for c in m['changes']]}))"
        self.policy(rules=[self.BIG], judge={"command": [sys.executable, "-c", code]})
        self.staged(self.ticket(900), self.ticket(40))
        for _ in range(3):
            self.clock()
        said = [c["body"] for c in self.fake.comments[7] if "second opinion" in c["body"]]
        self.assertEqual((len(said), called(said[0])), (1, []))
        self.assertIn("@everyone &lt;b&gt;fine", seen(said[0]))
        self.assertIn("#1: **look closely**", seen(said[0]))
        self.assertIn("#2: **looks fine**", seen(said[0]))
        self.assertNotIn("<b>", seen(said[0]))
        self.assertEqual(self.api.tickets, {})
        self.assertEqual(self.comment_event("alice", "/rehearse advise"), 0)
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)

    def test_each_plan_gets_what_it_has(self):
        self.fake.private = True
        saved = dict(github.BENEFITS)
        self.addCleanup(github.BENEFITS.update, saved)
        github.BENEFITS["pro"], github.BENEFITS["team"] = "pro-benefit", "team-benefit"
        self.fake.licences.update({"pro-key": {"pro-benefit"}, "team-key": {"team-benefit"}})
        self.policy(rules=[self.ALLOW], escalate=[{"after": "1h", "to": ["bob"]}])
        self.staged(self.ticket(40))
        self.clock()
        self.clock(REHEARSE_LICENSE_KEY="pro-key")
        self.assertEqual(self.api.tickets, {})
        self.policy(rules=[self.ALLOW])
        self.clock(REHEARSE_LICENSE_KEY="pro-key")
        self.assertEqual(len(self.api.tickets), 1)

    def test_the_clock_and_a_person_at_the_same_moment(self):
        """Each change happens once, whoever gets there first. The service's own protection against repeats isn't counted on."""
        self.policy(rules=[dict(self.ALLOW, most="9/day")])
        self.staged(*[self.ticket(k) for k in range(1, 5)])
        with mock.patch.object(github, "LOOK_AGAIN", 0.2):
            threads = [threading.Thread(target=self.clock) for _ in range(2)] + [threading.Thread(target=self.comment_event, args=("alice", "/rehearse apply"))]
            for t in threads:
                t.start()
            for t in threads:
                t.join(240)
        sent = [r["body"]["amount"] for r in self.api.requests if r["method"] == "POST"]
        self.assertEqual(sorted(sent), [1, 2, 3, 4])

    def test_a_policy_that_is_misspelt_applies_nothing(self):
        self.policy(rules=[dict(self.ALLOW, do="alow")])
        self.staged(self.ticket(40))
        self.clock()
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("`do` is allow, ask or block", self.last())
        self.assertEqual(self.api.tickets, {})


for _name in [n for n in dir(GitHubFlow) if n.startswith("test_")]:
    setattr(RulesFlow, _name, None)
del GitHubFlow

class TimeToChangeYourMind(RulesFlow):
    """With `wait` in the repository's settings, an approval's run leaves people time to stop what can't be taken back."""

    def setUp(self):
        super().setUp()
        for name, value in (("LOOK_FOR_STOP", 0.1), ("LOOK_AGAIN", 0.1)):
            patched = mock.patch.object(github, name, value)
            patched.start()
            self.addCleanup(patched.stop)
        self.staged(("write_file", {"path": "a.txt", "content": "x\n"}), ("send_email", {"to": "ada@example.com", "subject": "Your refund", "body": "x"}), self.ticket(5))

    def approving(self, words="/rehearse apply", who="alice"):
        self.came = []
        run = threading.Thread(target=lambda: self.came.append(self.comment_event(who, words)))
        run.start()
        self.addCleanup(run.join, 30)
        end = time.time() + 20
        while time.time() < end and not any("⏳" in r for r in self.replies()):
            time.sleep(0.05)
        return run

    def replies(self):
        return [seen(c["body"]) for c in self.fake.comments[7] if github.REPLY in c["body"]]

    def test_the_rest_waits_and_then_happens(self):
        self.policy(wait="3s")
        run = self.approving()
        self.assertRegex(self.replies()[-1], r"✅ Applied #1\.\n⏳ #2, #3 can't be taken back, so they wait until \*\*\d\d:\d\d UTC\*\* in case somebody changes their mind\. Comment `/rehearse stop` to stop them")
        self.assertEqual((self.branch_file("a.txt"), self.smtp.messages, self.api.tickets), ("x\n", [], {}))
        self.assertEqual(self.fake.statuses[-1]["state"], "pending")
        run.join(30)
        self.assertEqual((self.came, len(self.smtp.messages), len(self.api.tickets)), ([0], 1, 1))
        self.assertIn("✅ Applied #2, #3.", self.replies()[-1])
        self.assertEqual(self.fake.statuses[-1]["state"], "success")

    def test_a_word_stops_it(self):
        self.policy(wait="6s")
        run = self.approving()
        self.fake.user_comment(7, "mallory", "/rehearse stop")  # she may not approve here, so she can't stop anything either
        time.sleep(0.6)
        self.assertTrue(run.is_alive())
        said = self.fake.user_comment(7, "bob", "/rehearse stop")
        run.join(4)
        self.assertEqual((self.came, self.smtp.messages, self.api.tickets), ([0], [], {}))
        self.assertIn("✋ Stopped by @bob: #2, #3 didn't happen. They're still in the list.", self.replies()[-1])
        self.assertIn((said["id"], "+1"), self.fake.reactions)
        before = len(self.fake.comments[7])
        ws = os.path.join(self.tmp, "stop")
        self.assertEqual(github.main("run", self.env(ws, "issue_comment", {"action": "created", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": said,
                                                                           "sender": {"login": "bob", "type": "User"}}, REHEARSE_WORKDIR=ws)), 0)
        self.assertEqual(len(self.fake.comments[7]), before)  # its own run has nothing to add
        self.policy()
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0)
        self.assertEqual(len(self.smtp.messages), 1)

    def test_unticking_one_stops_it_too(self):
        self.policy(wait="3s")
        run = self.approving()
        c = self.fake.changeset_comment()
        c["body"] = github.retick(c["body"], {2: False, 3: True})
        run.join(30)
        self.assertEqual((self.came, self.smtp.messages, len(self.api.tickets)), ([0], [], 1))
        self.assertIn("✅ Applied #3.", self.replies()[-1])

    def test_nothing_to_stop(self):
        self.assertEqual(self.comment_event("alice", "/rehearse stop"), 0)
        self.assertIn("Nothing that was approved is waiting here", self.last())

    def test_how_long_and_on_which_plan(self):
        self.policy(wait="2h")
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("`wait` can be at most 1h on GitHub", self.last())
        self.policy(wait="soon")
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("`wait` is a time such as 30s, 10m or 1h", self.last())
        self.assertEqual((github.plan_problem({"governance": github.rules.Governance(wait=60)}, "pro") or "")[:44], "Time to change your mind comes with the Team")
        self.assertIsNone(github.plan_problem({"governance": github.rules.Governance(wait=60)}, "team"))
        self.assertEqual((self.smtp.messages, self.api.tickets), ([], {}))


if __name__ == "__main__":
    unittest.main()


for _name in [n for n in vars(RulesFlow) if n.startswith("test_") and n not in vars(TimeToChangeYourMind)]:
    setattr(TimeToChangeYourMind, _name, None)  # they are for the class they stand in
