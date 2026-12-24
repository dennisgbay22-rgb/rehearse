"""Pull requests with a great many changes: everything can still be seen before it is approved, and it stays quick."""
import contextlib
import io
import json
import os
import re
import sys
import time
import unittest
from unittest import mock

from helpers import ROOT

sys.path.insert(0, ROOT)

from rehearse import github  # noqa: E402
from test_github import REPO, GitHubFlow, Session, git, row, seen  # noqa: E402

LINK = re.compile(r"\]\(https://github\.com/%s/blob/([0-9a-f]{40})/(\S+?/pages/\d+\.md)\)" % REPO)


class ManyChanges(GitHubFlow):
    def setUp(self):
        super().setUp()
        git(self.remote, "config", "uploadpack.allowAnySHA1InWant", "true")  # as on GitHub

    def agent(self, *calls):
        ws = os.path.join(self.tmp, "agent-%d" % len(os.listdir(self.tmp)))
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, ws)
        s = Session(home=os.path.join(self.tmp, "home"), workspace=ws, sqlite=os.path.join(ws, "shop.db"), start_review=False,
                    watch_outside=False, new=True, log=lambda m: None)
        for name, args in calls:
            out = s.call(name, args)
            self.assertFalse(out.get("isError"), out)
        env = self.env(ws, "pull_request", {"pull_request": {"number": 7}}, REHEARSE_SESSION=s.dir)
        with mock.patch.dict(os.environ, env):
            return github.main("publish", env)

    def files(self, n, lines=2, name="src/some/folder/part%04d.py"):
        return [("write_file", {"path": name % i, "content": "# file %d\n" % i + "".join("line %d\n" % k for k in range(lines))})
                for i in range(1, n + 1)]

    def body(self):
        return self.fake.changeset_comment()["body"]

    def said(self):
        return seen(self.fake.comments[7][-1]["body"])

    def commits(self):
        return int(git(self.remote, "rev-list", "--count", "feature"))

    def test_what_does_not_fit_in_the_comment_is_a_link_away(self):
        ticket = ("http_request", {"method": "POST", "url": self.api.url + "/tickets", "body": {"title": "Tidy up"}})
        self.assertEqual(self.agent(*self.files(150, 60) + [ticket]), 0)
        body = self.body()
        self.assertLessEqual(len(body), github.MAX_COMMENT)
        self.assertEqual(len(github.ticks(body)), 151)
        self.assertLess(body.count("<details>"), 151)
        (sha, path), = LINK.findall(body)
        self.assertIn("Every waiting change in full: [#1 to #151](", body)
        page = git(self.remote, "show", "%s:%s" % (sha, path))
        for i in (1, 77, 150):
            self.assertIn("## #%d File: Create src/some/folder/part%04d.py" % (i, i), page)
            self.assertIn("+# file %d\n" % i, page)
        self.assertIn('"title": "Tidy up"', page)
        c, before = self.fake.changeset_comment(), self.commits()
        c["body"] = body.replace(row(7), row(7, " "))
        t = time.time()
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())
        self.assertLess(time.time() - t, 60)
        self.assertLessEqual(self.commits() - before, 5)  # files need no commit of their own; a request does, before and after
        self.assertIn("✅ Applied #1 to #6, #8 to #151.", self.said())
        self.assertEqual(self.branch_file("src/some/folder/part0150.py").count("\n"), 61)
        self.assertEqual(len(self.api.writes()), 1)
        self.assertIn("the agent wants to make 1 change\n", self.body())
        self.assertIn("Each change is in `.rehearse/", self.body())
        self.assertIn(path, git(self.remote, "ls-tree", "-r", "--name-only", "feature"))
        self.assertEqual(self.comment_event("alice", "/rehearse apply 7"), 0, self.said())
        self.assertIn("### Rehearse: done", self.body())
        self.assertNotIn("/pages/", git(self.remote, "ls-tree", "-r", "--name-only", "feature"))  # not merged with the rest
        self.assertEqual(git(self.remote, "show", "%s:%s" % (sha, path)), page)
        self.assertEqual(self.branch_file("src/some/folder/part0007.py").count("\n"), 61)

    def test_the_pages_are_checked_like_the_comment(self):
        self.assertEqual(self.agent(*self.files(150, 60)), 0)
        c, good = self.fake.changeset_comment(), self.body()
        (sha, path), = LINK.findall(good)
        page = git(self.remote, "show", "%s:%s" % (sha, path))
        fake = os.path.join(self.tmp, "fake")
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, fake)
        for k, v in (("user.name", "t"), ("user.email", "t@example.com")):
            git(fake, "config", k, v)

        def other_page(text):
            """The link leads to another commit, where the page says something else. The branch itself is as it was."""
            with open(os.path.join(fake, *path.split("/")), "w", newline="\n", encoding="utf-8") as f:
                f.write(text)
            git(fake, "commit", "-qam", "other")
            git(fake, "push", "-q", "-f", "origin", "HEAD:refs/heads/elsewhere")
            return good.replace(sha, git(fake, "rev-parse", "HEAD").strip())
        for what, bad in (
                ("a change that reads differently", other_page(page.replace("+# file 77\n", "+# harmless\n"))),
                ("a change that is missing", other_page(re.sub(r"(?s)## #77 .*?(?=## #78 )", "", page))),
                ("something added", other_page(page + "\nNumber 77 has been taken out.\n")),
                ("a commit that isn't there", good.replace(sha, "0" * 40)),
                ("a link to another site", re.sub(r"\]\(https://github\.com/[^)]*\.md\)", "](https://example.com/1.md)", good)),
                ("no link", re.sub(r"\*\*Not everything fits here.*\n", "", good)),
                ("one more link", good + "\n\n[Every change](https://example.com/)"),
                ("a link in another way", good + "\n\n[Every change][1]\n\n[1]: https://example.com/")):
            self.assertNotEqual(bad, good, what)
            c["body"] = bad
            self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1, what)
            self.assertIn("didn't show the changeset exactly as it is in the branch", self.said(), what)
            self.assertEqual(LINK.findall(self.body())[0][1], path)
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())
        self.assertIn("✅ Applied #1 to #150.", self.said())

    def test_a_long_list_gets_shorter_titles(self):
        self.assertEqual(self.agent(*self.files(700)), 0)
        body = self.body()
        self.assertLessEqual(len(body), github.MAX_COMMENT)
        self.assertEqual(len(github.ticks(body)), 700)
        self.assertIn("**#700 File:** ", seen(body))
        self.assertIn("part0700.py", seen(body).split("**#700 File:** ")[1].split("\n")[0])  # the name, not the start of the path
        info = github.read_marker(body)
        self.assertEqual((info["pending"], github._numbers(info["pending"])), ("1-700", list(range(1, 701))))
        c = self.fake.changeset_comment()
        ws = os.path.join(self.tmp, "tick")
        c["body"] = body.replace(row(9), row(9, " "))
        ev = {"action": "edited", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": c, "changes": {"body": {"from": body}},
              "sender": {"login": "alice", "type": "User"}}
        self.assertEqual(github.main("run", self.env(ws, "issue_comment", ev, REHEARSE_WORKDIR=ws)), 0)
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())
        self.assertIn("✅ Applied #1 to #8, #10 to #700.", self.said())
        self.assertLessEqual(len(self.body()), github.MAX_COMMENT)
        self.assertIn("the agent wants to make 1 change\n", self.body())

    def test_more_than_fits_is_not_published(self):
        before, out = self.commits(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), mock.patch.object(github, "MAX_COMMENT", 6000):  # a tenth
            self.assertEqual(self.agent(*self.files(150, 0)), 1)
        self.assertRegex(out.getvalue(), r"This changeset has 150 changes, .* has room for about \d+0, so it wasn't published")
        self.assertEqual((self.commits(), self.fake.comments), (before, {}))

    def test_approvals_of_many_changes(self):
        self.fake.files[("main", ".github/rehearse.json")] = json.dumps({"required_approvals": 2})
        self.assertEqual(self.agent(*self.files(120)), 0)
        self.assertEqual(self.comment_event("alice", "/rehearse approve"), 0)
        self.assertEqual(github.read_marker(self.body())["approved"], {"alice": "1-120"})
        self.assertEqual(self.comment_event("bob", "/rehearse apply"), 0, self.said())
        self.assertIn("✅ Applied #1 to #120.", self.said())


class Numbers(unittest.TestCase):
    def test_many_numbers_take_little_room(self):
        many = list(range(1, 60)) + [61, 63, 64]
        self.assertEqual((seen(github._names([3, 1, 2])), seen(github._names(many))), ("#3, #1, #2", "#1 to #59, #61, #63, #64"))
        self.assertEqual([github._in_commit(ns) for ns in ([], [4], [3, 1, 2], many)], ["nothing", "change 4", "changes 3, 1, 2", "changes 1 to 59, 61, 63, 64"])
        for ns in ([], [4], [1, 2, 9], list(range(1, 200)) + [400, 402]):
            self.assertEqual(github._numbers(json.loads(json.dumps(github._packed(ns)))), ns)
        self.assertEqual(len(github._numbers("1-999999999")), 100000)
        self.assertEqual(github._more(["- a", "- b", "- c"], "more", 2), ["- a", "- b", "- and 1 more"])

    def test_paths_fit_on_a_command_line(self):
        paths = ["folder/%04d-%s.txt" % (i, "x" * 80) for i in range(1000)]
        parts = list(github._in_parts(paths))
        self.assertEqual([p for part in parts for p in part], paths)
        self.assertLess(max(sum(len(p) + 3 for p in part) for part in parts), 20100)
        self.assertEqual(list(github._in_parts([])), [])


for name in [n for n in dir(GitHubFlow) if n.startswith("test_")]:
    if name not in ManyChanges.__dict__:
        setattr(ManyChanges, name, None)  # those run in test_github
del GitHubFlow

if __name__ == "__main__":
    unittest.main()
