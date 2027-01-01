"""Every paid feature belongs to a plan: what each plan has, and how a computer or a repository shows which one it has."""
import io
import json
import os
import re
import stat
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

from helpers import ROOT, FakeAPI, RehearseCase

sys.path.insert(0, ROOT)

from rehearse import alerts, cli, github, plans  # noqa: E402
from test_github import FakeGitHub, GitHubFlow  # noqa: E402

PRO, TEAM, ENTERPRISE = (github.BENEFITS[p] for p in ("pro", "team", "enterprise"))


class WhatEachPlanHas(unittest.TestCase):
    def test_the_table(self):
        pro = "budgets postgres rules reading passkeys phone programs tests websites inside merge"
        everything = pro + " phones undo wait alerts policies engines grants escalation advice"
        for plan, has in (("free", ""), (None, ""), ("pro", pro), ("team", everything), ("enterprise", everything),
                          ("unverified", everything)):
            self.assertEqual([f for f in plans.NEEDS if plans.includes(plan, f)], [f for f in plans.NEEDS if f in has.split()], plan)

    def test_a_missing_feature_says_how_to_get_it(self):
        for feature, plan in plans.NEEDS.items():
            text = plans.missing(feature)
            self.assertIn("with the %s plan" % plan.capitalize(), text)
            self.assertIn(github.CHECKOUT.get(plan) or github.SITE, text)
            self.assertIn("rehearse key", text)
            self.assertNotIn("rehearse key", plans.missing(feature, on_github=True))


class OnAComputer(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.home = tempfile.mkdtemp(prefix="rehearse-plans-")
        self.polar = FakeGitHub()  # it stands in for Polar too
        self.addCleanup(self.polar.close)
        self.polar.licences = {"PRO-1": {PRO}, "TEAM-1": {TEAM}, "ENT-1": {ENTERPRISE}}
        patch = mock.patch.dict(os.environ, {"REHEARSE_HOME": self.home, "REHEARSE_LICENSE_URL": self.polar.url + "/v1/customer-portal/license-keys/validate"})
        patch.start()
        self.addCleanup(patch.stop)
        for k in ("REHEARSE_LICENSE_KEY", "REHEARSE_LICENSE", "REHEARSE_LICENSE_FILE", "GITHUB_ACTIONS"):  # GitHub runs these tests too
            os.environ.pop(k, None)

    def run_cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            try:
                code = cli.main(list(args))
            except SystemExit as e:
                return str(e.code), out.getvalue()
        return code, out.getvalue()

    def test_saving_showing_and_removing_a_key(self):
        self.assertEqual(plans.current(self.home), "free")
        self.assertIn("comes with Team", self.run_cli("key")[1])
        self.assertEqual(self.run_cli("key", "WRONG")[0], 1)
        self.assertEqual(plans.current(self.home), "free")
        for key, plan in (("PRO-1", "pro"), ("TEAM-1", "team"), ("ENT-1", "enterprise")):
            code, said = self.run_cli("key", key)
            self.assertEqual((code, plans.current(self.home)), (0, plan))
            self.assertIn("has the %s plan" % plans.called(plan), said)
            self.assertNotIn(key, self.run_cli("key")[1])  # never shown again
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.home, "key.json")).st_mode), 0o600)
        self.run_cli("status")
        self.assertEqual(os.environ["REHEARSE_LICENSE_KEY"], "ENT-1")  # where Rehearse Enterprise looks for it
        self.assertEqual(self.run_cli("key", "remove")[0], 0)
        self.assertNotIn("REHEARSE_LICENSE_KEY", os.environ)
        self.assertEqual(plans.current(self.home), "free")

    def test_a_key_in_the_environment_is_not_written_down(self):
        os.environ["REHEARSE_LICENSE_KEY"] = "TEAM-1"
        self.assertEqual(plans.current(self.home), "team")
        with open(os.path.join(self.home, "key.json"), encoding="utf-8") as f:
            self.assertNotIn("TEAM-1", f.read())

    def test_polar_is_asked_once_a_day_and_its_trouble_takes_nothing_away(self):
        self.run_cli("key", "TEAM-1")
        self.polar.polar_down = True
        self.assertEqual(plans.current(self.home), "team")
        path = os.path.join(self.home, "key.json")
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        saved["checked"] = time.time() - 3 * plans.DAY
        with open(path, "w", encoding="utf-8") as f:
            json.dump(saved, f)
        self.assertEqual(plans.current(self.home), "team")  # due, but Polar can't be reached
        self.polar.polar_down = False
        self.polar.licences.clear()  # the subscription ended
        self.assertEqual(plans.current(self.home), "free")
        os.environ["REHEARSE_LICENSE_KEY"] = "NEVER-SEEN"
        self.polar.polar_down = True
        self.assertEqual(plans.current(self.home), "unverified")
        self.assertTrue(plans.includes("unverified", "undo"))

    def test_starting_never_waits_for_the_answer(self):
        os.environ["REHEARSE_LICENSE_KEY"] = "PRO-1"
        self.assertEqual(plans.current(self.home, wait=False), "unverified")
        for _ in range(100):
            if plans.current(self.home, wait=False) == "pro":
                break
            time.sleep(0.05)
        self.assertEqual(plans.current(self.home, wait=False), "pro")

    def test_a_budget_for_every_agent_comes_with_pro(self):
        self.assertIn("comes with the Pro plan", self.run_cli("budget", "email=20/day")[0])
        self.assertIn("No budget across agents is set", self.run_cli("budget")[1])
        self.run_cli("key", "PRO-1")
        self.assertIn("0 of 20 emails in the last day", self.run_cli("budget", "email=20/day")[1])
        self.run_cli("key", "remove")
        self.assertIn("0 of 20 emails in the last day", self.run_cli("budget")[1])  # what is set keeps protecting
        self.assertEqual(self.run_cli("budget", "clear")[0], 0)
        with self.assertRaises(SystemExit) as e:
            cli.main(["serve", "--workspace", self.home, "--budget", "email=20/day"])
        self.assertIn("comes with the Pro plan", str(e.exception))

    def test_a_run_on_github_needs_a_key_like_any_computer(self):
        """Whether its repository is public or private."""
        event = os.path.join(self.home, "event.json")
        os.environ.update({"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "acme/shop", "GITHUB_API_URL": self.polar.url, "GITHUB_EVENT_PATH": event, "GITHUB_TOKEN": ""})
        for private in (False, True):
            with open(event, "w", encoding="utf-8") as f:
                json.dump({"repository": {"private": private}}, f)
            said = str(self.run_cli("budget", "email=20/day")[0])
            self.assertIn("then give this step your key in its env: REHEARSE_LICENSE_KEY: ${{ secrets.REHEARSE_LICENSE_KEY }}", said)
        os.environ["REHEARSE_LICENSE_KEY"] = "PRO-1"
        self.assertEqual(self.run_cli("budget", "email=20/day")[0], 0)

    def test_alerts_come_with_team(self):
        for key, sent in (("PRO-1", 0), ("TEAM-1", 1)):
            hook, logged = FakeAPI(), []
            self.addCleanup(hook.close)
            self.run_cli("key", key)
            a = alerts.Alerts([("json", hook.url + "/hook")], "here", plan=lambda: plans.current(self.home), log=logged.append)
            a.say("waiting", "1 change is waiting for your approval", ["#1 x"])
            a.close()
            self.assertEqual(len(hook.writes()), sent, key)
            self.assertEqual(any("Alerts come with the Team plan" in x for x in logged), not sent)


class UndoOnThePage(RehearseCase):
    plan = "free"

    def test_undo_comes_with_team(self):
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "x"}, undo="DELETE /tickets/{id}")
        self.assertEqual(self.apply()["applied"], ["u1"])
        self.assertEqual(self.changes()["undo_needs"], {"plan": "Team", "url": github.CHECKOUT["team"]})
        status, data = self.api_call("/api/undo", {"ids": ["u1"]}, raw=True)
        self.assertEqual(status, 500)
        self.assertIn("Undo comes with the Team plan", data.decode("utf-8"))
        self.assertEqual(len(self.api.tickets), 1)


class OnPullRequests(GitHubFlow):
    def as_plan(self, key, body, login="alice"):
        c = self.fake.user_comment(7, login, body)
        ws = os.path.join(self.tmp, "run-%d" % c["id"])
        ev = {"action": "created", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": c, "sender": {"login": login, "type": "User"}}
        return github.main("run", self.env(ws, "issue_comment", ev, REHEARSE_WORKDIR=ws, REHEARSE_LICENSE_KEY=key))

    def said(self):
        return self.fake.comments[7][-1]["body"]

    def test_what_pro_and_team_can_do_in_a_private_repository(self):
        self.fake.private = True
        self.fake.licences = {"PRO-1": {PRO}, "TEAM-1": {TEAM}}
        self.publish()
        self.assertEqual(self.as_plan("", "/rehearse apply 6"), 1)
        self.assertEqual(self.as_plan("PRO-1", "/rehearse apply 6"), 0, self.said())
        self.assertEqual(self.as_plan("PRO-1", "/rehearse what if 1.id=5"), 0, self.said())
        self.assertEqual(self.as_plan("PRO-1", "/rehearse undo 6"), 1)
        self.assertIn("Undo comes with the Team plan. Start its 14-day free trial at %s." % github.CHECKOUT["team"], self.said())
        self.assertEqual(self.branch_file("unrelated.txt"), "independent\n")
        self.assertEqual(self.as_plan("", "/rehearse undo 6"), 1)
        self.fake.files[("main", ".github/rehearse.json")] = json.dumps({"code_owners": True})
        self.fake.files[("main", ".github/CODEOWNERS")] = "* @alice\n"
        self.assertEqual(self.as_plan("PRO-1", "/rehearse apply"), 1)
        self.assertIn("needs the Team plan", self.said())
        self.fake.files.clear()
        self.assertEqual(self.as_plan("TEAM-1", "/rehearse undo 6"), 0, self.said())

    def test_a_public_repository_has_the_free_plan_without_a_key(self):
        self.fake.licences = {"TEAM-1": {TEAM}}
        self.publish()
        self.assertEqual(self.as_plan("", "/rehearse apply 6"), 0, self.said())
        self.assertNotIn("plan", self.said())
        self.assertEqual(self.as_plan("", "/rehearse undo 6"), 1)
        self.assertIn("Undo comes with the Team plan. Start its 14-day free trial at %s." % github.CHECKOUT["team"], self.said())
        self.assertEqual(self.branch_file("unrelated.txt"), "independent\n")
        self.assertEqual(self.as_plan("TEAM-1", "/rehearse undo 6"), 0, self.said())
        self.assertEqual(self.as_plan("", "/rehearse apply 1"), 0, self.said())  # and what is free goes on

    def test_what_a_plan_adds_needs_a_key_on_a_public_repository_too(self):
        """Nothing is applied without what the repository's own settings ask for, and the answer says which plan has it."""
        self.fake.licences = {"TEAM-1": {TEAM}}
        self.publish()
        self.fake.files[("main", ".github/CODEOWNERS")] = "* @alice\n"
        for policy, plan in (({"budgets": {"email": "20/day"}}, "Pro"), ({"rules": [{"name": "asks", "on": "web", "do": "ask"}]}, "Pro"), ({"hooks": {"before": [{"command": ["true"]}]}}, "Pro"),
                             ({"required_approvals": 1}, "Team"), ({"code_owners": True}, "Team"), ({"wait": "1m"}, "Team"),
                             ({"escalate": [{"after": "1h", "to": ["bob"]}]}, "Team"), ({"judge": {"command": ["true"]}}, "Team")):
            with self.subTest(policy=policy):
                self.fake.files[("main", ".github/rehearse.json")] = json.dumps(policy)
                self.assertEqual(self.as_plan("", "/rehearse apply 6"), 1, self.said())
                self.assertRegex(self.said(), r"with the %s plan|needs the %s plan" % (plan, plan))
                self.assertIn(github.CHECKOUT[plan.lower()], self.said())
        self.assertRaises(subprocess.CalledProcessError, self.branch_file, "unrelated.txt")
        self.assertEqual(self.api.writes(), [])

    def test_a_key_that_ended_says_how_what_is_free_goes_on(self):
        self.fake.licences = {}
        self.publish()
        self.assertEqual(self.as_plan("OLD-1", "/rehearse apply 6"), 1)
        self.assertIn("a licence key that isn't valid", self.said())
        self.assertIn("once that secret is deleted", self.said())
        self.assertEqual(self.as_plan("", "/rehearse apply 6"), 0, self.said())

    def test_a_company_is_told_that_it_needs_a_plan(self):
        """GitHub says whether a person or an organization owns a repository. Only an organization can be a company."""
        self.fake.licences = {"PRO-1": {PRO}}
        self.publish()
        for owner, key, n, told in (("User", "", 6, False), ("Organization", "PRO-1", 1, False), ("Organization", "", 3, True)):
            self.fake.owner = owner
            self.assertEqual(self.as_plan(key, "/rehearse apply %d" % n), 0, self.said())
            self.assertEqual("Companies [need a plan](%s#pricing)" % github.SITE in self.said(), told, self.said())


class TheWords(unittest.TestCase):
    @unittest.skipUnless(os.path.exists(os.path.join(ROOT, "README.md")), "these tests run beside an installed copy, which has no README")
    def test_the_readme_says_the_same(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as f:
            rows = {m.group(1).strip(): [bool(c.strip()) for c in m.group(2).split("|")[:4]] for m in re.finditer(r"^\| ([^|]+)\|(.+)\|$", f.read(), re.M)}
        for name, feature in (("Budgets across agents", "budgets"), ("Postgres", "postgres"), ("Undo", "undo"), ("Alerts in Slack", "alerts"), ("Approval policies", "policies"),
                              ("Approve from your phone", "phone"), ("More than one phone", "phones"), ("Rules", "rules"), ("Your company's own policies", "engines"),
                              ("Limits on what your agent may read", "reading"), ("Approve with your fingerprint", "passkeys"), ("Escalation, grants", "escalation"), ("Escalation, grants", "grants"),
                              ("Escalation, grants", "advice")):
            row = next(v for k, v in rows.items() if k.startswith(name))
            self.assertEqual(row, [plans.includes(p, feature) for p in plans.ORDER], name)

    @unittest.skipUnless(os.path.exists(os.path.join(ROOT, "docs", "index.html")), "these tests run beside an installed copy, which has no website")
    def test_the_website_lights_up_the_same(self):
        with open(os.path.join(ROOT, "docs", "index.html"), encoding="utf-8") as f:
            page = f.read()
        lamps = re.findall(r'<li data-from="(\w+)"(?: data-feature="(\w+)")?>(.*?)</li>', page)
        for plan, feature, text in lamps:
            self.assertIn(plan, plans.ORDER)
            self.assertEqual(re.findall("<em>(.*?)</em>", text), [] if plan == "free" else [{"enterprise": "Production"}.get(plan, plan.capitalize())], text)
            if feature:
                self.assertEqual(plan, plans.NEEDS[feature], text)
        self.assertEqual(set(plans.NEEDS) - {f for _, f, _ in lamps}, {"websites"})  # stands beside the programs
        for there in re.findall(r'<li data-from.*?<a href="#([\w-]+)"', page):
            self.assertIn('id="%s"' % there, page)


for name in [n for n in dir(GitHubFlow) if n.startswith("test_")]:
    if name not in OnPullRequests.__dict__:
        setattr(OnPullRequests, name, None)  # those run in test_github
del GitHubFlow

if __name__ == "__main__":
    unittest.main()
