"""Budgets across agents: what may really happen in a period, counted over every agent on a computer or repository."""
import functools
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest

from helpers import ROOT, RehearseCase

sys.path.insert(0, ROOT)

from rehearse import budgets, github  # noqa: E402
from test_github import GitHubFlow, git  # noqa: E402

RACER = """
import sys, time
sys.path.insert(0, sys.argv[1])
from rehearse import budgets
shared = budgets.for_computer(sys.argv[2])
while time.time() < float(sys.argv[3]):
    pass
try:
    shared.book({"email": 1}, "racer")
    print("got one")
except budgets.OverBudget:
    print("refused")
"""


class Counting(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="rehearse-budget-")
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)

    def shared(self, **limits):
        budgets.set_computer_limits(self.home, budgets.limits(limits))
        return budgets.for_computer(self.home)

    def test_writing_one(self):
        self.assertEqual(budgets.limits({"emails": "5/hour, 20/day", "db": "9/weeks"}),
                         [("email", 5, "hour"), ("email", 20, "day"), ("sql", 9, "week")])
        for bad in ({"email": "20"}, {"email": "many/day"}, {"email": "2/fortnight"}, {"fax": "2/day"}, ["email"]):
            with self.assertRaises(ValueError, msg=str(bad)):
                budgets.limits(bad)

    def test_the_period_moves_on(self):
        s, now = self.shared(email="2/day", web="1/hour"), time.time()
        s.book({"email": 1, "web": 1}, "a", now - 23 * 3600)
        s.book({"email": 1}, "b", now)
        with self.assertRaises(budgets.OverBudget) as e:
            s.book({"email": 1}, "c", now)
        self.assertAlmostEqual(e.exception.over[0]["room_at"], now + 3600, delta=1)
        self.assertIn("2 emails a day. 2 were used in the last day, and this needs 1 more. There's room again from",
                      budgets.explain(e.exception.over, "raise it"))
        s.book({"web": 1}, "d", now)  # the web request was over an hour ago
        s.book({"email": 1}, "c", now + 3601)
        self.assertEqual([u["used"] for u in s.usage(now + 3602)], [2, 0])

    def test_more_than_the_whole_budget_never_fits(self):
        with self.assertRaises(budgets.OverBudget) as e:
            self.shared(email="2/day").book({"email": 3}, "a")
        self.assertIsNone(e.exception.over[0]["room_at"])
        self.assertIn("is 2 emails a day, and this needs 3. Untick some", budgets.explain(e.exception.over, "raise it"))

    def test_what_did_not_happen_is_given_back(self):
        s = self.shared(email="3/day")
        booking = s.book({"email": 3, "web": 2}, "a")
        s.settle(booking, {"email": 1})
        self.assertEqual(s.usage()[0]["used"], 1)
        self.assertEqual([(e["kind"], e["n"]) for e in s.ledger.read()], [("email", 1)])

    def test_two_approvals_at_once_never_share_the_last_place(self):
        self.shared(email="3/day")
        start = str(time.time() + 1.5)
        racers = [subprocess.Popen([sys.executable, "-c", RACER, ROOT, self.home, start], stdout=subprocess.PIPE,
                                   text=True) for _ in range(8)]
        said = sorted(p.communicate(timeout=60)[0].strip() for p in racers)
        self.assertEqual(said, ["got one"] * 3 + ["refused"] * 5)

    def test_old_entries_are_forgotten(self):
        s, now = self.shared(email="100/month"), time.time()
        s.book({"email": 1}, "a", now - 40 * 24 * 3600)
        s.book({"email": 1}, "b", now)
        self.assertEqual([e["who"] for e in s.ledger.read()], ["b"])


class OnThisComputer(RehearseCase):
    """Two agents, each with its own Rehearse and workspace, and one budget between them."""

    def rehearse(self, *args):
        r = subprocess.run([sys.executable, "-m", "rehearse"] + list(args), env=self.env, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def approve_all(self):
        return self.api_call("/api/apply", {"ids": [u["id"] for u in self.api_call("/api/changes")["units"]
                                                    if u["status"] != "applied"], "accept": [], "force": []})

    def email(self, n):
        for k in range(n):
            self.ok("send_email", to="ada@example.com", subject="Hello %d" % k, body="Hi")

    def test_one_budget_for_every_agent(self):
        code, out = self.rehearse("budget", "email=2/day")
        self.assertEqual((code, "0 of 2 emails in the last day" in out), (0, True), out)
        self.email(1)
        self.assertEqual(len(self.approve_all()["applied"]), 1)

        self.stop()  # the first agent is done; a second one starts, somewhere else on the same computer
        self.ws = os.path.join(self.tmp, "ws2")
        os.makedirs(self.ws)
        shutil.copy(self.db, os.path.join(self.ws, "shop.db"))
        self.db = os.path.join(self.ws, "shop.db")
        self.start(["--new"])
        self.email(2)
        self.ok("write_file", path="done.txt", content="done\n")
        self.assertIn("Budget across agents: 1 of 2 emails in the last day.", self.api_call("/api/changes")["across"])
        report = self.approve_all()
        self.assertEqual(report["applied"], [])
        self.assertIn("The budget across all agents is 2 emails a day. 1 was used in the last day, and this needs 2 "
                      "more.", report["problems"]["budget"])
        self.assertEqual(len(self.smtp.messages), 1)  # nothing at all happened, not only the emails
        self.assertFalse(os.path.exists(os.path.join(self.ws, "done.txt")))

        ids = [u["id"] for u in self.api_call("/api/changes")["units"]]
        self.assertEqual(len(self.api_call("/api/apply", {"ids": ids[1:], "accept": [], "force": ids})["applied"]), 2)
        self.assertEqual(len(self.smtp.messages), 2)
        self.assertIn("2 of 2 emails", self.rehearse("budget")[1])
        self.assertIn("budget", self.api_call("/api/apply", {"ids": ids[:1], "accept": [], "force": ids})["problems"])

        self.assertIn("2 of 5 emails", self.rehearse("budget", "email=5/day", "web=9/hour")[1])
        self.assertEqual(len(self.api_call("/api/apply", {"ids": ids[:1], "accept": [], "force": []})["applied"]), 1)
        out = self.rehearse("budget", "email=off")[1]
        self.assertTrue("web requests" in out and "email" not in out, out)
        self.assertIn("No budget across agents is set", self.rehearse("budget", "clear")[1])

    def test_only_what_really_happened_counts(self):
        self.rehearse("budget", "email=2/day", "sql=3/day")
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "x"})
        t = self.token(json.dumps(self.api_call("/api/changes")["units"][0]["token"]))
        self.ok("send_email", to="ada@example.com", subject="No", body="x", when=t + ".id > 99999")
        self.ok("sql", sql="UPDATE orders SET status = 'a' WHERE id = 1")
        self.ok("sql", sql="UPDATE orders SET status = 'b' WHERE id = 2")
        self.ok("read_file", path="notes.txt")
        with open(os.path.join(self.ws, "notes.txt"), "a", encoding="utf-8") as f:
            f.write("someone else was here\n")
        self.assertTrue(self.approve_all()["problems"]["drift"])
        self.assertIn("0 of 2 emails in the last day, 0 of 3 database changes", self.rehearse("budget")[1].replace("\n  ", ", "))
        drift = [d["key"] for d in self.api_call("/api/check")["drift"]]
        ids = [u["id"] for u in self.api_call("/api/changes")["units"]]
        self.api_call("/api/apply", {"ids": ids, "accept": drift, "force": []})
        self.assertIn("0 of 2 emails in the last day, 2 of 3 database changes",  # the email's condition didn't hold
                      self.rehearse("budget")[1].replace("\n  ", ", "))

    def test_a_budget_that_cannot_be_read_stops_everything(self):
        with open(os.path.join(self.home, "budgets.json"), "w", encoding="utf-8") as f:
            f.write("{ not json")
        self.email(1)
        self.assertIn("Nothing can be applied until this is fixed", self.api_call("/api/changes")["across"])
        report = self.approve_all()
        self.assertIn("budgets.json can't be read", report["problems"]["budget"])
        self.assertEqual(self.smtp.messages, [])

    def test_wrong_budgets_are_explained(self):
        for bad in ("email=lots/day", "fax=2/day", "email=20"):
            code, out = self.rehearse("budget", bad)
            self.assertNotEqual(code, 0)
            self.assertIn("such as email=20/day", out)


class FromTheAgentsOwnSettings(RehearseCase):
    budget = ["email=1/day,email=9"]

    def test_the_same_option_takes_both_kinds(self):
        for k in range(2):
            self.ok("send_email", to="ada@example.com", subject="Hello %d" % k, body="Hi")
        ch = self.api_call("/api/changes")
        self.assertEqual(ch["budget"], {"email": {"used": 2, "limit": 9}})
        self.assertIn("0 of 1 email in the last day", ch["across"])
        ids = [u["id"] for u in ch["units"]]
        self.assertIn("budget", self.api_call("/api/apply", {"ids": ids, "accept": [], "force": []})["problems"])
        self.assertEqual(len(self.api_call("/api/apply", {"ids": ids[:1], "accept": [], "force": []})["applied"]), 1)


class OnGitHub(GitHubFlow):
    """Every pull request of a repository shares its budget. The other pull requests here are other clones."""

    def policy(self, **policy):
        self.fake.files[("main", ".github/rehearse.json")] = json.dumps(policy)

    def another_pull_request(self, name="other"):
        clone = os.path.join(self.tmp, name)
        git(self.tmp, "clone", "-q", self.remote, clone)
        git(clone, "config", "user.name", "x")
        git(clone, "config", "user.email", "x@example.com")

        ctx = types.SimpleNamespace(token=None, remote=self.remote, root=clone, server="https://github.com")
        return budgets.RepositoryLedger(functools.partial(github._git, ctx))

    def test_text_reaches_git_as_it_is(self):  # Windows would turn \n into \r\n, and file names would gain a \r
        ledger = self.another_pull_request()
        self.assertEqual(ledger.git("hash-object", "--stdin", input="é\n").stdout,
                         "%s\n" % hashlib.sha1(b"blob 3\0" + "é\n".encode("utf-8")).hexdigest())

    def test_the_repositorys_budget(self):
        self.policy(budgets={"email": "2/day"})
        other = budgets.Shared(budgets.limits({"email": "2/day"}), self.another_pull_request())
        other.book({"email": 2}, "bob, another pull request")
        self.publish()  # one ticket, two emails (one with a condition that won't hold), files and a database change
        self.assertIn("**Budget across agents:** 2 of 2 emails in the last day.", self.fake.changeset_comment()["body"])
        for how in ("/rehearse apply", "/rehearse apply anyway"):
            self.assertEqual(self.comment_event("alice", how), 1)
            said = self.fake.comments[7][-1]["body"]
            self.assertIn("Nothing was applied. The budget across all agents is 2 emails a day. 2 were used in the "
                          "last day, and this needs 2 more.", said)
            self.assertIn("UTC", said)
            self.assertIn("raise the budget in `.github/rehearse.json`", said)
        self.assertEqual((self.api.writes(), self.smtp.messages), ([], []))

        self.policy(budgets={"email": "4/day"})
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.fake.comments[7][-1]["body"])
        self.assertEqual(len(self.smtp.messages), 1)
        self.assertIn("3 of 4 emails", self.fake.changeset_comment()["body"])  # the second email was skipped
        entries = other.ledger.read()
        self.assertEqual(sum(e["n"] for e in entries if e["kind"] == "email"), 3)
        self.assertTrue(any(e["who"].startswith("alice, ") for e in entries), entries)

    def test_two_pull_requests_at_once_never_share_the_last_place(self):
        limits = budgets.limits({"email": "1/day"})
        a = budgets.Shared(limits, self.another_pull_request("a"))
        ledger = self.another_pull_request("b")
        first, real = [], ledger.git

        def git_with_a_rival(*args, **kw):
            if args[0] == "push" and not first:  # the other approval gets in after this one looked, before it pushed
                first.append(a.book({"email": 1}, "a"))
            return real(*args, **kw)
        ledger.git = git_with_a_rival
        with self.assertRaises(budgets.OverBudget):
            budgets.Shared(limits, ledger).book({"email": 1}, "b")
        self.assertEqual([e["who"] for e in a.ledger.read()], ["a"])

    def test_a_budget_comes_with_every_paid_plan_and_approval_rules_with_team(self):
        self.fake.private = True
        self.fake.licences["RH-PRO-KEY"] = {github.BENEFITS["pro"]}
        self.policy(budgets={"email": "5/day"})
        self.publish()
        self.assertEqual(self.apply_with("pro", REHEARSE_LICENSE_KEY="RH-PRO-KEY"), 0, self.fake.comments[7][-1]["body"])
        self.assertEqual(len(self.smtp.messages), 1)

    def test_a_budget_that_makes_no_sense_applies_nothing(self):
        self.policy(budgets={"email": "plenty"})
        self.publish()
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("`budgets` in `.github/rehearse.json` can't be used, so nothing was applied",
                      self.fake.comments[7][-1]["body"])
        self.assertEqual(self.api.writes(), [])


for name in [n for n in dir(GitHubFlow) if n.startswith("test_")]:
    if name not in OnGitHub.__dict__:
        setattr(OnGitHub, name, None)  # those run in test_github
del GitHubFlow

if __name__ == "__main__":
    unittest.main()
