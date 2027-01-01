"""Who may approve on GitHub: people, teams and code owners, and what each approval counts for."""
import base64
import json
import os
import stat
import sys
import unittest

from helpers import ROOT

sys.path.insert(0, ROOT)

from rehearse import github  # noqa: E402
from rehearse.owners import owners_of, parse, read_codeowners  # noqa: E402
from test_github import GitHubFlow, git, row, seen  # noqa: E402

FILE = """
# Lines starting with '#' are comments.
*       @global-owner1 @global-owner2
*.js    @js-owner #This is an inline comment.
*.go docs@example.com
/build/logs/ @doctocat
docs/* docs@example.com @writer
apps/ @octocat
/docs/ @doctocat
/scripts/ @doctocat @octocat
**/logs @log-owner
/apps/ @octocat
/apps/github
some\\ folder/x.txt @spacey
/deep/**/end.txt @deep
"""


class CodeOwners(unittest.TestCase):
    def test_which_rule_decides(self):
        rules = parse(FILE)
        for path, owners in (
                ("README.md", ["@global-owner1", "@global-owner2"]), ("src/a/b.js", ["@js-owner"]), ("main.go", ["docs@example.com"]),
                ("build/logs/today/x.log", ["@log-owner"]), ("x/build/logs", ["@log-owner"]), ("docs/start.md", ["@doctocat"]),
                ("src/docs/start.md", ["@global-owner1", "@global-owner2"]), ("src/apps/a/b.py", ["@octocat"]), ("apps/github/ci.py", []),
                ("apps/githubby/ci.py", ["@octocat"]), ("scripts/run.sh", ["@doctocat", "@octocat"]), ("some folder/x.txt", ["@spacey"]),
                ("deep/end.txt", ["@deep"]), ("deep/a/b/end.txt", ["@deep"]), ("deep/a/b/end.txts", ["@global-owner1", "@global-owner2"])):
            self.assertEqual(owners_of(rules, path), owners, path)

    def test_a_star_after_a_slash_is_one_level(self):
        rules = parse("docs/* @writer\n")
        self.assertEqual([owners_of(rules, p) for p in ("docs/a.md", "docs/deep/a.md", "x/docs/a.md")], [["@writer"], [], []])
        self.assertEqual(owners_of(parse("*.md @w\n!keep.md @x\n"), "a.md"), ["@w"])


class VeryLarge(unittest.TestCase):
    def test_a_file_that_github_only_gives_as_a_blob(self):
        class GH:
            def request(self, method, path, body=None, ok404=False):
                return {"/repos/a/b/contents/.github/CODEOWNERS?ref=main": {"content": "", "encoding": "none", "size": 1200000, "sha": "abc"},
                        "/repos/a/b/git/blobs/abc": {"content": base64.b64encode(b"* @ada\n").decode()}}[path]
        self.assertEqual(owners_of(read_codeowners(GH(), "a/b", "main"), "x.py"), ["@ada"])


class OnPullRequests(GitHubFlow):
    def policy(self, owners=None, **policy):
        self.fake.files[("main", ".github/rehearse.json")] = json.dumps(policy)
        if owners is not None:
            self.fake.files[("main", ".github/CODEOWNERS")] = owners

    def said(self):
        return seen(self.fake.comments[7][-1]["body"])

    def with_token(self, login, body, **extra):
        c = self.fake.user_comment(7, login, body)
        ws = os.path.join(self.tmp, "run-%d" % c["id"])
        ev = {"action": "created", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": c, "sender": {"login": login, "type": "User"}}
        return github.main("run", self.env(ws, "issue_comment", ev, REHEARSE_WORKDIR=ws, **extra))

    def test_a_team_approves(self):
        self.policy(approvers=["alice", "@acme/Payments"])
        self.fake.teams = {"payments": {"pat": "active", "newcomer": "pending"}}
        self.publish()
        for login, code, says in (("mallory", 1, "only @alice, `@acme/Payments` can use Rehearse commands here"), ("newcomer", 1, "only @alice")):
            self.assertEqual(self.with_token(login, "/rehearse apply", REHEARSE_ORG_TOKEN="org-secret"), code)
            self.assertIn(says, self.said())
        self.assertEqual(self.api.writes(), [])
        self.assertEqual(self.with_token("Pat", "/rehearse apply", REHEARSE_ORG_TOKEN="org-secret"), 0, self.said())
        self.assertEqual(len(self.api.tickets), 1)

    def test_a_team_nobody_can_look_into(self):
        self.policy(approvers=["alice", "@acme/payments"])
        self.fake.teams = {"payments": {"pat": "active"}}
        self.publish()
        self.assertEqual(self.with_token("pat", "/rehearse apply"), 1)  # the run's own token can't see teams
        self.assertIn("Give the Rehearse step an `org-token`", self.said())
        self.addCleanup(setattr, github, "AGAIN", github.AGAIN)
        github.AGAIN = (0,)
        self.fake.trouble = [["GET", "/orgs/", "before", 2]]  # GitHub's own trouble is no reason to doubt the token
        self.assertEqual(self.comment_event("pat", "/rehearse apply"), 1)
        self.assertIn("That is a problem on GitHub's side", self.said())
        self.assertEqual(self.api.writes(), [])
        self.assertEqual(self.with_token("ALICE", "/rehearse apply"), 0, self.said())  # named people don't need it

    def test_code_owners_approve_their_own_files_and_nothing_else(self):
        self.policy("*.txt @carol\nunrelated.txt @dave\n*.db ops@example.com\n", approvers=["alice"], code_owners=True)
        self.publish()
        self.assertEqual(self.comment_event("carol", "/rehearse discard all"), 1)
        self.assertIn("@carol, only @alice can do that here", self.said())
        self.assertEqual(self.comment_event("carol", "/rehearse undo all"), 1)
        self.assertEqual(self.comment_event("mallory", "/rehearse approve"), 1)
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("- #3 `notes.txt`: @carol\n- #6 `unrelated.txt`: @dave", self.said())
        self.assertIn("**#3** still needs one of its code owners: @carol.", seen(self.fake.changeset_comment()["body"]))
        self.assertEqual((self.fake.statuses[-1]["state"], self.fake.statuses[-1]["description"]), ("pending", "Rehearse: 1 of 1 approvals, and code owners"))
        self.assertEqual(self.comment_event("carol", "/rehearse approve"), 0, self.said())
        self.assertEqual(self.comment_event("alice", "/rehearse apply 3"), 0, self.said())  # with what it uses
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertNotIn("notes.txt", self.said())
        self.assertIn("`unrelated.txt`: @dave", self.said())
        self.assertEqual(self.comment_event("dave", "/rehearse approve"), 0)
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())

    def test_another_branch_loosens_nothing(self):
        """A pull request can point at a branch that the agent made, with its own rules and its own CODEOWNERS."""
        self.policy("*.txt @carol\n", approvers=["alice", "@acme/payments"], code_owners=True)
        self.fake.teams = {"payments": {"pat": "active"}}
        self.fake.files[("side", ".github/rehearse.json")] = json.dumps({"approvers": ["alice", "mallory", "pat"], "code_owners": False})
        self.fake.files[("side", ".github/CODEOWNERS")] = "*.txt @dave\n"
        self.publish()
        self.fake.pulls[7]["base"]["ref"] = "side"
        self.assertEqual(self.with_token("mallory", "/rehearse apply", REHEARSE_ORG_TOKEN="org-secret"), 1)
        self.assertIn("mallory, only @alice, @mallory, @pat (who must also be one of @alice, `@acme/payments`) can", self.said())
        self.assertEqual(self.with_token("alice", "/rehearse apply", REHEARSE_ORG_TOKEN="org-secret"), 1)
        for line in ("- #6 `unrelated.txt`: @dave", "- #6 `unrelated.txt`: @carol"):
            self.assertIn(line, self.said())
        self.with_token("dave", "/rehearse approve", REHEARSE_ORG_TOKEN="org-secret")
        self.assertEqual(self.with_token("alice", "/rehearse apply", REHEARSE_ORG_TOKEN="org-secret"), 1)
        self.assertNotIn("@dave", self.said())
        self.assertEqual(self.api.writes(), [])
        self.with_token("carol", "/rehearse approve", REHEARSE_ORG_TOKEN="org-secret")
        self.assertEqual(self.with_token("pat", "/rehearse apply", REHEARSE_ORG_TOKEN="org-secret"), 0, self.said())

    def test_code_owners_without_a_file_that_names_them(self):
        self.policy(code_owners=True)
        self.publish()
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("has no CODEOWNERS file that says who they are", self.said())
        self.policy(code_owners="yes")
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("`code_owners` must be true or false", self.said())
        self.assertEqual(self.api.writes(), [])

    def test_an_owner_answers_for_what_was_ticked_then(self):
        self.policy("*.txt @carol\n", approvers=["alice"], code_owners=True)
        self.publish()
        c = self.fake.changeset_comment()
        c["body"] = c["body"].replace(row(6), row(6, " "))
        self.assertEqual(self.comment_event("carol", "/rehearse approve"), 0, self.said())
        c["body"] = c["body"].replace(row(6, " "), row(6))
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("- #6 `unrelated.txt`: @carol", self.said())
        self.assertNotIn("#3", self.said())
        self.assertEqual(self.comment_event("alice", "/rehearse apply 3"), 0, self.said())
        self.assertEqual(self.comment_event("carol", "/rehearse approve 6"), 0, self.said())
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())

    def test_an_owners_approval_does_not_count_towards_the_number(self):
        self.policy("*.txt @carol\nunrelated.txt @carol\n", approvers=["alice", "bob"], required_approvals=2, code_owners=True)
        self.publish()
        self.assertEqual(self.comment_event("carol", "/rehearse apply"), 1)  # it approves her files, and applies nothing
        self.assertEqual(self.api.writes(), [])
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("needs 2 approvals under the repository's policy, and has 1 (@alice)", self.said())
        self.comment_event("bob", "/rehearse approve")
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())

    # merging, and the check a repository can require

    def pull_request(self, action, key=None, **extra):
        key = {} if key is None else {"REHEARSE_LICENSE_KEY": key}
        pr = {"number": 7, "head": {"sha": "abc123", "ref": "feature"}, "base": {"ref": "main"}}
        pr.update(extra)
        ws = os.path.join(self.tmp, "pr-%d" % len(os.listdir(self.tmp)))
        return github.main("run", self.env(ws, "pull_request", {"action": action, "pull_request": pr}, REHEARSE_WORKDIR=ws, REHEARSE_APPLY_ON="comment,merge", **key))

    def test_a_check_for_every_pull_request(self):
        self.assertEqual(self.pull_request("opened"), 0)
        self.assertEqual(self.fake.statuses[-1], {"state": "success", "context": "rehearse", "description": "No agent changes are waiting", "sha": "abc123"})
        self.publish()
        self.assertEqual(self.pull_request("synchronize"), 0)
        self.assertEqual((self.fake.statuses[-1]["state"], self.fake.statuses[-1]["description"]), ("pending", "6 changes are waiting for approval"))
        self.comment_event("alice", "/rehearse apply")
        self.pull_request("synchronize")
        self.assertEqual(self.fake.statuses[-1]["state"], "success")

    def merge(self):
        ws = os.path.join(self.tmp, "merging")
        git(self.tmp, "clone", "-q", self.remote, ws)
        for k, v in (("user.name", "t"), ("user.email", "t@example.com")):
            git(ws, "config", k, v)
        git(ws, "merge", "-q", "--no-edit", "origin/feature")
        git(ws, "push", "-q", "origin", "main")
        git(ws, "push", "-q", "origin", "--delete", "feature")

    def test_applying_on_merge(self):
        self.publish()
        self.merge()
        self.assertEqual(self.pull_request("closed", merged=False), 0)
        self.assertEqual(self.api.writes(), [])
        self.assertEqual(self.pull_request("closed", merged=True, merged_by={"login": "mallory"}), 1)
        self.assertEqual(self.pull_request("closed", merged=True, merged_by={"login": "alice"}, merged_at="2026-01-01T00:00:00Z"), 1)
        self.assertIn("published after you wrote that", self.said())  # merged before the agent was done
        self.assertEqual(self.api.writes(), [])
        self.assertEqual(self.pull_request("closed", merged=True, merged_by={"login": "alice"}), 0, self.said())
        self.assertEqual(len(self.api.tickets), 1)
        self.assertEqual(git(self.remote, "show", "main:notes.txt"), "line one\nticket http://example.test/t/500\n")
        self.assertIn("Applied by @alice", self.fake.changeset_comment()["body"])
        self.assertEqual(self.pull_request("closed", merged=True, merged_by={"login": "alice"}), 1)  # once
        self.assertEqual(len(self.api.tickets), 1)

    def test_applying_on_merge_comes_with_pro(self):
        self.fake.licences = {"PRO-1": {github.BENEFITS["pro"]}}
        self.publish()
        self.merge()
        self.assertEqual(self.pull_request("closed", key="", merged=True, merged_by={"login": "alice"}), 1)
        self.assertIn("The merge is in, but nothing was applied. Applying on merge comes with the Pro plan. Start its 14-day free trial at %s. "
                      "Without it, approve with a comment before you merge." % github.CHECKOUT["pro"], self.said())
        self.assertEqual(self.api.writes(), [])
        self.assertEqual(self.pull_request("closed", key="PRO-1", merged=True, merged_by={"login": "alice"}), 0, self.said())
        self.assertEqual(len(self.api.tickets), 1)

    def test_a_merge_by_someone_whom_github_does_not_name(self):
        self.publish()
        self.merge()
        self.assertEqual(self.pull_request("closed", merged=True, merged_by=None), 0, self.said())
        self.assertIn("- Applied by a merge on ", self.fake.changeset_comment()["body"])  # and not "@a", who is someone on GitHub

    @unittest.skipIf(os.name == "nt", "the stand-in for a protected branch is a shell script")
    def test_merging_into_a_branch_the_run_may_not_write_to(self):
        self.publish()
        self.merge()
        hook = os.path.join(self.remote, "hooks", "pre-receive")
        with open(hook, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\necho 'protected branch' >&2\nexit 1\n")
        os.chmod(hook, os.stat(hook).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        self.assertEqual(self.pull_request("closed", merged=True, merged_by={"login": "alice"}), 1)
        self.assertIn("Rehearse can't write to `main`", self.said())
        self.assertEqual((self.api.writes(), self.smtp.messages), ([], []))


for name in [n for n in dir(GitHubFlow) if n.startswith("test_")]:
    if name not in OnPullRequests.__dict__:
        setattr(OnPullRequests, name, None)  # those run in test_github
del GitHubFlow

if __name__ == "__main__":
    unittest.main()
