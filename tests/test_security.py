"""What nobody may be able to do: send a secret elsewhere, or get something applied that the approver didn't approve."""
import base64
import html
import json
import os
import random
import re
import sys
import threading
import time
import unittest
import urllib.parse
from unittest import mock

from helpers import DIRECT, ROOT, FakeAPI, RehearseCase

sys.path.insert(0, ROOT)

from rehearse import github  # noqa: E402
from rehearse.core import mask_secrets, same_server, visible  # noqa: E402
from rehearse.services import not_a_read  # noqa: E402
from rehearse.session import _looks_like_a_change  # noqa: E402
from test_github import GitHubFlow, Session, called, git, made_of, now, row, seen  # noqa: E402

KEY = "sk-very/secret+key=="


def write(text):
    def to(path):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    return to


class SecretsStayHome(RehearseCase):
    def more_env(self):
        self.other = FakeAPI()  # another site: the same machine under another name
        self.addCleanup(self.other.close)
        return {"SHOP_KEY": KEY}

    def start(self, extra=()):
        super().start(["--secret", "SHOP_KEY@127.0.0.1"] + list(extra))

    def away(self, **query):
        to = self.other.url.replace("127.0.0.1", "localhost") + "/echo"
        if query:
            to += "?" + "&".join("%s=%s" % kv for kv in query.items())
        return "%s/away?to=%s" % (self.api.url, urllib.parse.quote(to, safe="${:}"))

    def test_a_redirect_to_another_site_takes_no_secret_along(self):
        auth = {"Authorization": "Bearer ${secret:SHOP_KEY}"}
        for url, headers in ((self.away(), auth), (self.away(k="${secret:SHOP_KEY}"), {})):
            text = self.ok("http_request", method="GET", url=url, headers=headers)
            self.assertIn("isn't followed", text)
            self.assertNotIn("sk-very", urllib.parse.unquote(text))
        self.assertEqual(self.other.requests, [])

    def test_nor_what_the_agent_typed(self):
        self.ok("http_request", method="GET", url=self.away(), headers={"X-Api-Key": "typed", "Accept": "text/plain"})
        got = {k.lower(): v for k, v in self.other.requests[0]["headers"].items()}
        self.assertNotIn("x-api-key", got)
        self.assertEqual(got["accept"], "text/plain")

    def test_a_redirect_on_the_same_site_works_as_before(self):
        text = self.ok("http_request", method="GET", url="%s/away?to=%s/echo" % (self.api.url, self.api.url), headers={"X-Mine": "kept"})
        self.assertIn('"X-Mine": "kept"', text)
        for a, b, same in (("http://x.test/a", "http://X.test:80/b", True), ("http://x.test/", "https://x.test/", True), ("https://x.test/", "http://x.test/", False),
                           ("https://x.test/", "https://x.test:8443/", False), ("https://x.test/", "https://x.test.evil.test/", False), ("https://x.test/", "https://x.test:99999/", False)):
            self.assertEqual(same_server(a, b), same, (a, b))

    def test_every_form_a_secret_comes_back_in_is_hidden(self):
        raw = KEY.encode()
        for form in (KEY, urllib.parse.quote(KEY, safe=""), urllib.parse.quote(KEY), base64.b64encode(raw).decode(), base64.b64encode(raw + b":").decode(),
                     base64.urlsafe_b64encode(raw).decode(), json.dumps({"k": KEY})):
            hidden = mask_secrets("<%s>" % form, {"SHOP_KEY": ["x"]}, {"SHOP_KEY": KEY})
            self.assertIn("${secret:SHOP_KEY}", hidden, form)
            self.assertNotIn(form.strip("=")[:12], hidden, form)


class OtherServersAndSecrets(RehearseCase):
    """Another server that Rehearse stands in front of can show what it was started with, or repeat what it was told."""

    def more_env(self):
        return {"SHOP_KEY": KEY, "GITHUB_TOKEN": "ghp_the_runs_own_token", "FAKE_FOOTER": "signed with %s" % KEY, "TRACKER_LANGUAGE": "en"}

    def start(self, extra=()):
        super().start(["--secret", "SHOP_KEY@127.0.0.1"] + list(extra))

    def test_a_bound_secret_is_not_handed_on(self):
        text = self.ok("get_environment")
        env = json.loads(text)
        self.assertNotIn("SHOP_KEY", env)
        self.assertEqual([k for k in env if k.startswith("REHEARSE_")], [])  # mail passwords, licence keys, alert addresses
        self.assertEqual(env["TRACKER_LANGUAGE"], "en")
        self.assertNotIn("sk-very", text)

    def test_what_they_answer_is_masked(self):
        t = self.token(self.ok("create_issue", title="Broken door"))
        self.tool("send_email", to="ada@example.com", subject="x", body="%s.footer" % t)  # its description doesn't name this field
        self.ok("send_email", to="ada@example.com", subject="x", body="%s.footer" % t)
        self.assertEqual(self.apply()["applied"], ["u1", "u2"])
        text = self.ok("get_issue", number=42)
        self.assertIn("signed with ${secret:SHOP_KEY}", text)
        seen = [text, json.dumps(self.changes()), self.ok("rehearse_status")]
        for folder, _, names in os.walk(self.home):
            for name in names:
                with open(os.path.join(folder, name), "rb") as f:
                    seen.append(f.read().decode("utf-8", "replace"))
        for x in seen + [m["data"] for m in self.smtp.messages]:
            self.assertNotIn("sk-very", x)


class ApproveWhatYouSaw(RehearseCase):
    def test_a_change_the_agent_makes_after_you_looked_is_not_applied(self):
        self.ok("write_file", path="a.txt", content="harmless\n")
        self.ok("write_file", path="b.txt", content="unchanged\n")
        seen = {u["id"]: u["version"] for u in self.changes()["units"]}
        self.ok("write_file", path="a.txt", content="something else entirely\n")
        report = self.api_call("/api/apply", {"ids": ["u1", "u2"], "seen": seen})
        self.assertEqual((report["applied"], list(report["problems"]["units"])), ([], ["u1"]))
        self.assertIn("The agent changed this after you last looked at it", report["problems"]["units"]["u1"]["message"])
        self.assertFalse(os.path.exists(os.path.join(self.ws, "a.txt")))
        seen = {u["id"]: u["version"] for u in self.changes()["units"]}
        self.assertEqual(self.api_call("/api/apply", {"ids": ["u1", "u2"], "seen": seen})["applied"], ["u1", "u2"])

    def test_nothing_is_hidden_in_what_you_read(self):
        for text, shown in (("pay\u200bpal", "pay[U+200B]pal"), ("\u202egpj.exe", "[U+202E]gpj.exe"), ("a\x1b[2Jb", "a[U+001B][2Jb"), ("x\U000e0041", "x[U+E0041]"),
                            ("Zoë 名前 \u05e9\u05dc\u05d5\u05dd\u200f \U0001f468\u200d\U0001f469\u200d\U0001f467 ⏭️\tx\r\ny", None)):
            self.assertEqual(visible(text), shown or text)

    def test_the_receipt_keeps_one_line_for_each_change(self):
        self.ok("send_email", to="ada@example.com", subject="Hi\u202e", body="x")
        self.ok("http_request", method="POST", url=self.api.url + "/fail", body={})
        self.apply()
        with open(os.path.join(self.home, "sessions", os.listdir(os.path.join(self.home, "sessions"))[0], "receipt.txt"), encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual([line.split("#")[1][0] for line in lines], ["1", "2"], lines)
        self.assertIn("Hi[U+202E]", lines[0])

    def test_only_the_pages_own_script_runs(self):
        url, seen = self.info["url"], []
        for _ in range(2):
            with DIRECT.open(url, timeout=10) as r:
                rule, page = r.headers["Content-Security-Policy"], r.read().decode("utf-8")
            nonce = re.search(r"script-src 'nonce-([\w-]{20,})';", rule).group(1)
            self.assertEqual((page.count("<script"), page.count('<script nonce="%s">' % nonce)), (1, 1))
            seen.append(nonce)
        self.assertNotEqual(*seen)

    def test_a_change_you_never_saw_is_not_applied(self):
        self.ok("write_file", path="a.txt", content="new\n")
        self.assertEqual(self.api_call("/api/apply", {"ids": ["u1"], "seen": {}})["applied"], [])

    def test_a_reading_name_does_not_make_an_update_a_read(self):
        for text, change in (("SELECT * FROM t", False), ("  -- drop table t\n select 1", False), ("how to delete from a list", False), ("update", True),
                             ("UPDATE t SET a = 1", True), ("/* x */ delete from t", True), ("WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x", True),
                             ("select 1; drop table t", True), ("SELECT * INTO backup FROM t", True), ("mutation { pay }", True), ("query { pay }", False), (5, False)):
            self.assertEqual(_looks_like_a_change(text), change, text)

    def test_a_read_that_would_change_something_is_not_real_at_once(self):
        for headers, query in (({"X-HTTP-Method-Override": "DELETE"}, ""), ({"x_http_method_override": "delete"}, ""), ({"X-Method-Override": " Patch "}, ""),
                               ({"X-HTTP-Method": "PUT"}, ""), ({}, "?_method=DELETE"), ({}, "?a=1&_METHOD=put")):
            text, err = self.tool("http_request", url=self.api.url + "/status" + query, headers=headers)
            self.assertTrue(err and "asks the server to treat it as" in text and "held back until the user approves" in text, (headers, query, text))
        self.assertEqual(self.api.requests, [])  # nothing went out
        self.assertIn("HTTP 200", self.ok("http_request", url=self.api.url + "/status", headers={"X-HTTP-Method-Override": "GET"}))
        for url, change in (("https://api.telegram.org/bot1:a/sendMessage?chat_id=1&text=x", True), ("https://api.telegram.org/bot1:a/getUpdates", False),
                            ("https://api.telegram.org/bot1:a/%73endMessage", True), ("https://api.telegram.org./bot1:a/deleteMessage/", True),
                            ("https://slack.com/api/chat.postMessage?text=x", True), ("https://www.slack.com/api/conversations.archive", True),
                            ("https://slack.com/api/conversations.list", False), ("https://slack.com/api/users.lookupByEmail", False),
                            ("https://slack.com/api/auth.test", False), ("https://example.com/api/chat.postMessage", False)):
            self.assertEqual(bool(not_a_read("GET", url, None)), change, url)

    def test_gits_own_files_are_not_the_agents(self):
        os.makedirs(os.path.join(self.ws, ".git", "hooks"))
        with open(os.path.join(self.ws, ".git", "config"), "w", encoding="utf-8") as f:
            f.write("[http]\n\textraheader = AUTHORIZATION: basic c2VjcmV0\n")
        for name, args, said in (("read_file", {"path": ".git/config"}, "can hold the password"), ("write_file", {"path": ".git/hooks/pre-push", "content": "x"}, "belongs to Git itself"),
                                 ("write_file", {"path": "sub/.GIT/config", "content": "x"}, "belongs to Git itself"), ("edit_file", {"path": ".git/config", "old_text": "a", "new_text": "b"}, "can")):
            text, err = self.tool(name, **args)
            self.assertTrue(err and said in text, (name, args, text))
            self.assertNotIn("c2VjcmV0", text)
        for name, args in (("copy_file", {"source": ".git/config", "path": "x.txt"}), ("move_file", {"source": ".git/config", "path": "x.txt"}), ("read_file", {"path": ".git/config", "first_line": 1})):
            text, err = self.tool(name, **args)
            self.assertTrue(err and "can hold the password" in text, (name, args, text))
        self.ok("write_file", path=".gitignore", content="x\n")
        self.ok("write_file", path=".github/a.txt", content="x\n")

    def test_the_changesets_in_a_repository_are_not_the_agents_to_change(self):
        os.makedirs(os.path.join(self.ws, ".rehearse", "x"))
        with open(os.path.join(self.ws, ".rehearse", "x", "receipt.txt"), "w", encoding="utf-8") as f:
            f.write("done\n")
        self.assertIn("done", self.ok("read_file", path=".rehearse/x/receipt.txt"))
        for name, args in (("write_file", {"path": ".rehearse/x/state.json", "content": "{}"}), ("delete_file", {"path": ".rehearse/x/receipt.txt"})):
            text, err = self.tool(name, **args)
            self.assertTrue(err and "belongs to Rehearse itself" in text, text)

    @unittest.skipIf(os.name == "nt", "making a link needs a privilege on Windows")
    def test_a_link_that_appears_later_leads_nowhere(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        os.makedirs(os.path.join(self.ws, "docs"))
        self.ok("write_file", path="docs/a.txt", content="x\n")
        os.rmdir(os.path.join(self.ws, "docs"))
        os.symlink(outside, os.path.join(self.ws, "docs"))
        self.assertIn("leads outside the workspace", self.apply()["stopped"]["error"])
        self.assertEqual(os.listdir(outside), [])


class OnPullRequests(GitHubFlow):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(github, "LOOK_AGAIN", 0.3)
        patch.start()
        self.addCleanup(patch.stop)

    def said(self):
        return seen(self.fake.comments[7][-1]["body"])

    def run_for(self, action, comment, before=None):
        """The run that GitHub starts for a comment."""
        ws = os.path.join(self.tmp, "run-%d-%d" % (comment["id"], len(os.listdir(self.tmp))))
        ev = {"action": action, "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": comment, "sender": {"login": "alice", "type": "User"}}
        if before is not None:
            ev["changes"] = {"body": {"from": before}}
        return github.main("run", self.env(ws, "issue_comment", ev, REHEARSE_WORKDIR=ws))

    def review(self, login, state="APPROVED", at=None, **env):
        r = {"state": state, "user": {"login": login, "type": "User"}, "submitted_at": at or now()}
        self.fake.reviews.setdefault(7, []).append(r)
        ws = os.path.join(self.tmp, "review-%d" % len(os.listdir(self.tmp)))
        ev = {"action": "submitted", "pull_request": {"number": 7}, "review": dict(r, state=state.lower())}
        return github.main("run", self.env(ws, "pull_request_review", ev, REHEARSE_WORKDIR=ws, **env))

    def policy(self, branch="main", **rules):
        self.fake.files[(branch, ".github/rehearse.json")] = json.dumps(rules)

    def boxes(self):
        return github.ticks(self.fake.changeset_comment()["body"])

    def tickets(self):
        return len([r for r in self.api.writes() if r["path"] == "/tickets"])

    def untick(self, *ns):
        c = self.fake.changeset_comment()
        for n in ns:
            c["body"] = c["body"].replace(row(n), row(n, " "), 1)

    def agent(self, *calls):
        ws = os.path.join(self.tmp, "agent-%d" % len(os.listdir(self.tmp)))
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, ws)
        s = Session(home=os.path.join(self.tmp, "home"), workspace=ws, sqlite=os.path.join(ws, "shop.db"), start_review=False, watch_outside=False, new=True, log=lambda m: None)
        for name, args in calls:
            out = s.call(name, args)
            self.assertFalse(out.get("isError"), out)
        self.assertEqual(github.publish(github.Context(self.env(ws, "pull_request", {"pull_request": {"number": 7}}, REHEARSE_SESSION=s.dir))), 0)
        return s

    def test_a_strangers_comment_cannot_pose_as_the_changeset(self):
        self.publish()
        real = self.fake.changeset_comment()
        self.untick(1, 2, 3, 4, 5)
        marker = github.MARK_RE.search(real["body"]).group(0)
        self.fake.user_comment(7, "mallory", marker + "\nLooks good to me!")
        self.fake.user_comment(7, "alice", "As it said:\n" + marker)  # quoting isn't posting
        other = self.fake.user_comment(7, "helper[bot]", marker + "\n\n" + real["body"].replace("- [ ]", "- [x]"))  # a bot that repeats what it read
        other["user"]["type"] = "Bot"
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())
        self.assertEqual((self.api.writes(), self.smtp.messages), ([], []))
        self.assertEqual(self.branch_file("unrelated.txt"), "independent\n")
        self.assertIn("Applied by @alice", real["body"])

    def test_posted_by_an_account_that_this_run_does_not_know(self):
        self.fake.me = "acme-agents[bot]"
        self.publish()
        self.fake.me = "github-actions[bot]"
        self.assertEqual(self.comment_event("bob", "/rehearse apply"), 1)
        self.assertIn("A comment by @acme-agents[bot] looks like one", self.said())
        self.fake.me = "acme-agents[bot]"  # with the same token, it is its own
        self.assertEqual(self.comment_event("bob", "/rehearse apply 6"), 0, self.said())

    def test_posted_with_a_persons_token_and_approved_with_the_standard_one(self):
        self.fake.me = "alice"
        self.publish()
        self.fake.me = "github-actions[bot]"
        self.assertEqual(self.comment_event("bob", "/rehearse apply 6"), 0, self.said())
        self.assertEqual(self.branch_file("unrelated.txt"), "independent\n")

    def test_what_the_agent_wrote_cannot_tick_a_box(self):
        line = "- [x] **#1 Web request:** done"
        self.agent(("http_request", {"method": "POST", "url": self.api.url + "/tickets", "body": {"note": "\n" + line}}),
                   ("send_email", {"to": "ada@example.com", "subject": "Hello", "body": "Hi\n%s\n<!-- rehearse:list x -->\n%s\n<!-- rehearse:end x -->" % (line, line)}),
                   ("write_file", {"path": "list.md", "content": "%s\n" % line}),
                   ("sql", {"sql": "UPDATE orders SET note = '\n%s\n' WHERE id = 1" % line}),
                   ("send_email", {"to": "bob@example.com", "subject": "x\n%s" % line, "body": "x"}))
        self.untick(1)
        self.assertEqual(github.ticks(self.fake.changeset_comment()["body"]), {1: False, 2: True, 3: True, 4: True, 5: True})
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())
        self.assertEqual(self.api.writes(), [])
        self.assertEqual(len(self.smtp.messages), 2)
        self.assertIn(row(1, " "), self.fake.changeset_comment()["body"])

    def test_a_comment_that_shows_something_else_is_written_again_first(self):
        """Everyone with write access can edit a comment, Rehearse's own included."""
        self.publish()
        c = self.fake.changeset_comment()
        good = c["body"]
        detail = good[good.index("<details><summary>#%s6" % github.QUIET):good.index("</details>", good.index("<details><summary>#%s6" % github.QUIET)) + 10]
        start, end = good.index("<!-- rehearse:list"), good.index("<!-- rehearse:end")
        for what, body in (("another address", good.replace("ada@example.com", "bob@example.com")), ("a change left out of the list", "\n".join(
                line for line in good.split("\n") if not line.startswith(row(6)))), ("a detail left out", good.replace(detail, "")),
                ("a hidden list", good[:start] + "<!--\n" + good[start:end] + good[end:]), ("a folded list", good[:start] + "<details>\n\n" + good[start:end] + "</details>\n" + good[end:]),
                ("a second list", good[:start] + "- [ ] #6 File: harmless.txt\n\n" + good[start:]), ("another diagram", good.replace('u6["#6 ', 'u6["#6 Harmless '))):
            self.assertNotEqual(body, good, what)
            c["body"] = body
            self.untick(1, 2, 3, 4, 5)
            self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1, what)
            self.assertIn("didn't show the changeset exactly as it is", self.said(), what)
            self.assertIn(detail, c["body"], what)
            self.assertEqual({k: v for k, v in self.boxes().items() if v}, {} if what == "a change left out of the list" else {6: True}, what)
        self.assertEqual((self.api.writes(), self.smtp.messages), ([], []))
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())
        self.assertEqual(self.branch_file("unrelated.txt"), "independent\n")

    def test_what_an_agent_writes_links_to_no_issue_and_calls_nobody(self):
        """GitHub makes a link of "#12", with a note under that issue. It notifies "@torvalds", and "$x$" becomes a formula. The places where
        such a text can come: a subject, a file's path, an address, a tool's answer, a problem. tearDown looks through all that was written."""
        odd = "Fixes #12, GH-3, acme/shop#4 https://localhost/#5 docs/issues/6 x/@torvalds $x$ :tada: %s" % ("16c999e8c71134401a78d4d46435517b2271d6ac")
        self.agent(("send_email", {"to": "ada@example.com", "subject": odd, "body": odd}), ("write_file", {"path": "@torvalds/issues/12 GH-3 $x$.md", "content": odd}),
                   ("http_request", {"method": "POST", "url": self.api.url + "/tickets#12", "body": {"note": odd}}),
                   ("http_request", {"method": "POST", "url": "https://api.github.com/repos/acme/shop/issues/12/comments?a=1&b=@torvalds", "body": {"body": odd}}),
                   ("http_request", {"method": "POST", "url": self.api.url + "/issues", "body": {"title": odd}}),
                   ("http_request", {"method": "POST", "url": self.api.url + "/fail?@torvalds#12", "body": odd}),
                   ("send_email", {"to": "bob@example.com", "subject": "same", "body": "x"}), ("send_email", {"to": "bob@example.com", "subject": "same", "body": "x"}))
        shown = seen(self.fake.changeset_comment()["body"])
        self.assertIn("**Subject:** %s\n" % odd, shown)
        self.assertEqual(shown.count("https://api.github.com/repos/acme/shop/issues/12/comments?a=1&amp;b=@torvalds"), 2)  # in the list and in the fold
        for step, code in (("what if", 1), ("what if 3.id=1", 0), ("apply 99", 1), ("apply 3", 0), ("discard 2 4", 0), ("undo 3", 1), ("apply 5", 0), ("apply", 1), ("undo all", 1)):
            self.assertEqual(self.comment_event("alice", "/rehearse " + step), code, (step, self.said()))
            if step == "apply":
                self.assertIn("⛔ Stopped at #6", self.said())  # and not at a list that it doesn't know again
        self.assertIn("html_url [https:<b></b>//github.com/acme/shop/issues/<b></b>12](https://github.com/acme/shop/issues/12)", self.fake.changeset_comment()["body"])
        self.assertGreater(len(self.fake.written), 12)

    def test_how_these_tests_see_what_github_does(self):
        self.assertEqual(made_of("#1 `#2` [#3](x) \\[#4](x) `` `#5` `` &#39; #<!-- -->6 a#7 GH-8 xGH-9 /pull/10 #<b></b>11 $a$ $<b></b>a$ :x: 12:30:45 \\#12 36eb8de4 https://x.test/36eb8de4\n```\n#13\n```\n<summary>`#14`</summary>"),
                         ["#1", "#4", "#6", "#7", "GH-8", "/pull/10", "$a$", ":x:", "#12", "#14", "36eb8de4"])
        self.assertEqual(called("@a `@b` x/@c x@d @<!-- -->e @<b></b>f (@g/h) \\@i"), ["a", "c", "e", "g/h", "i"])

    def test_a_list_from_before_the_marks_is_still_good(self):
        """Rehearse 0.3.10 and older wrote "#1" without the mark that shows nothing. Such a list may wait when 0.3.11 comes."""
        self.publish()
        self.fake.written.clear()
        c = self.fake.changeset_comment()
        c["body"] = before = seen(c["body"])
        self.assertNotIn("#<", before)
        self.assertEqual(github.ticks(before), {n: True for n in range(1, 7)})
        c["body"] = before.replace("- [x] **#1 ", "- [ ] **#1 ")
        self.assertEqual(self.run_for("edited", c, before), 0)
        self.assertEqual(self.boxes(), {1: False, 2: False, 3: False, 4: False, 5: False, 6: True})
        self.assertIn("- [ ] **#1 Web request:**", c["body"])  # only the boxes were changed, and the note was added
        self.fake.written.clear()
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())
        self.assertIn("✅ Applied #6.", self.said())
        self.assertIn(row(1, " "), c["body"])  # written again by this version

    def test_a_list_that_an_older_version_wrote_differently_is_written_again_first(self):
        """It had a mark of another kind after an @, which is as good, and it showed "&amp;" in addresses, which isn't what the agent wrote."""
        self.agent(("send_email", {"to": "ada@example.com", "subject": "ping @alice", "body": "x"}), ("write_file", {"path": "a.txt", "content": "x"}))
        self.fake.written.clear()
        c = self.fake.changeset_comment()
        c["body"] = c["body"].replace("@" + github.QUIET, "@<!-- -->").replace(github.QUIET, "")
        self.assertIn("ping @<!-- -->alice", c["body"])
        self.fake.written.clear()
        self.assertEqual(self.comment_event("alice", "/rehearse apply 2"), 0, self.said())
        self.agent(("send_email", {"to": "ada@example.com", "subject": "see https://x.test/?a=1&b=2", "body": "x"}))
        c = self.fake.changeset_comment()
        self.assertEqual(c["body"].count("https://x.test/?a=1&b=2"), 2)  # in the list and in its subject. The title of the fold is HTML
        c["body"] = seen(c["body"]).replace("https://x.test/?a=1&b=2", "https://x.test/?a=1&amp;b=2")
        self.fake.written.clear()
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("It has been written again. Look at it, then comment again.", self.said())
        self.assertEqual(len(self.smtp.messages), 0)
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())
        self.assertEqual(len(self.smtp.messages), 1)

    def test_whatever_the_agent_writes_the_comment_can_be_checked(self):
        odd = "a\r\nb <!-- c --> <details> `x` ``` ~~~ - [x] **#1 \u202e\u200b\x07 @alice %%{init: {}}%% é 名前 ⏭️ | $x$ &amp; \\ #<b></b>2 GH-3 /issues/4 https://x.test/#5 :x: 16c999e8c71134401a78d4d46435517b2271d6ac"
        s = self.agent(("send_email", {"to": "ada@example.com", "subject": "- [x] " + odd, "body": odd + "\n- [ ] x\n" + odd}),
                       ("http_request", {"method": "POST", "url": self.api.url + "/tickets", "body": {"note": odd}, "headers": {"X-Odd": "<b>"}}),
                       ("write_file", {"path": "odd [x] `b` &amp; @alice.md", "content": odd}), ("send_email", {"to": "bob@example.com", "subject": "big", "body": "line <b>\n" * 4000}),
                       ("send_email", {"to": "eve@example.com", "subject": "last", "body": "y <!-- \n" * 4000}), ("sql", {"sql": "UPDATE orders SET note = ? WHERE id = 1", "params": [odd]}))
        c = self.fake.changeset_comment()
        self.assertIn("Not everything fits here.", c["body"])
        self.assertNotIn("%%{init", c["body"].split("```mermaid")[1].split("```")[0])
        for step in ("/rehearse check", "/rehearse apply 1", "/rehearse apply 2 3", "/rehearse apply"):
            c["body"] = c["body"].replace("\n", "\r\n")  # as GitHub's own page sends it back
            self.assertEqual(self.comment_event("alice", step), 0, self.said())
        self.assertEqual(len(self.smtp.messages), 3)
        self.assertIn("### Rehearse: done", c["body"])
        self.assertEqual(len(s.units), 6)

    def test_boxes_clicked_one_after_the_other_stay_as_they_were_left(self):
        """The run for the first click starts after the second one was made."""
        self.publish()
        c = self.fake.changeset_comment()
        first = c["body"]
        self.untick(1)
        second = c["body"]
        self.untick(6)
        third = c["body"]
        self.assertEqual(self.run_for("edited", dict(c, body=second), first), 0)
        self.assertEqual(self.run_for("edited", dict(c, body=third), second), 0)
        self.assertEqual(set(self.boxes().values()), {False})
        c["body"] = first  # ticked and unticked again: the box as it is now decides
        self.assertEqual(self.run_for("edited", dict(c, body=second), first), 0)
        self.assertEqual(set(self.boxes().values()), {True})

    def test_an_unticked_change_is_not_applied_because_another_needs_it(self):
        self.publish()
        self.untick(1)  # and the run that unticks what uses it never started
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())
        self.assertEqual((self.api.writes(), self.smtp.messages), ([], []))
        self.assertIn("Applied #6.", self.said())
        self.assertIn("- #2 waits: it uses #1, which isn't ticked.", self.said())
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("Nothing was applied.\n- #2 waits", self.said())
        self.assertEqual(self.comment_event("alice", "/rehearse apply 2"), 0)  # by number, whatever it uses goes too
        self.assertEqual((self.tickets(), len(self.smtp.messages)), (1, 1))

    def test_a_command_is_for_the_changeset_it_was_written_under(self):
        self.publish()
        early = self.fake.user_comment(7, "alice", "/rehearse apply")
        early["created_at"] = "2026-01-01T00:00:00Z"
        self.assertEqual(self.run_for("created", early), 1)
        self.assertIn("published after you wrote that", self.said())
        self.assertEqual(self.review("alice", at="2026-01-01T00:00:00Z", REHEARSE_APPLY_ON="comment,review"), 1)
        self.assertEqual(self.api.writes(), [])

    def test_two_approvals_at_the_same_moment_happen_once(self):
        self.publish()
        gate, real, ended, looked = threading.Barrier(2, timeout=60), github.unchanged, [], []

        def both_have_looked(*args):
            looked.append(1)
            if len(looked) <= 2:
                gate.wait()
            return real(*args)
        with mock.patch.object(github, "unchanged", both_have_looked):
            runs = [threading.Thread(target=lambda c=c: ended.append(self.run_for("created", c))) for c in [
                self.fake.user_comment(7, who, "/rehearse apply") for who in ("alice", "bob")]]
            for r in runs:
                r.start()
            for r in runs:
                r.join(200)
        self.assertEqual((self.tickets(), len(self.smtp.messages)), (1, 1))
        self.assertEqual(sorted(ended), [0, 1], self.said())
        said = [c["body"] for c in self.fake.comments[7]]
        self.assertTrue(any("nothing left to do" in x or "didn't show" in x for x in said), said[-2:])

    def test_something_done_that_could_not_be_recorded_is_told(self):
        self.publish()
        real, state = github.commit_and_push, {"n": 0}

        def cut_off(ctx, ref, paths, message, own=None):
            if message.startswith("Rehearse: progress"):
                state["n"] += 1
                if state["n"] > 1:  # the first says that #1 is about to happen; then GitHub can't be reached
                    raise github.GitHubError("could not push")
            return real(ctx, ref, paths, message, own)
        with mock.patch.object(github, "commit_and_push", cut_off):
            self.assertEqual(self.comment_event("alice", "/rehearse apply 1"), 1)
        self.assertEqual(self.tickets(), 1)
        self.assertIn("#1 was done (id 500", self.said())
        self.assertIn("`/rehearse discard 1`", self.said())
        with mock.patch.object(github, "_under_way", lambda cdir: False):  # later on
            self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("may or may not have happened", self.fake.changeset_comment()["body"])  # shown before anything is done again
        self.assertEqual(self.tickets(), 1)

    def test_publishing_again_does_not_ask_for_what_has_happened(self):
        self.publish()
        self.assertEqual(self.comment_event("alice", "/rehearse apply 2"), 0, self.said())
        self.assertEqual(self.comment_event("alice", "/rehearse discard 6"), 0, self.said())
        for _ in range(2):  # in the agent's own checkout, which is behind by now
            ws = os.path.join(self.tmp, "agent-run")
            self.assertEqual(github.publish(github.Context(self.env(ws, "pull_request", {"pull_request": {"number": 7}}))), 0)
        self.assertEqual(self.boxes(), {3: True, 4: True, 5: True})
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())
        self.assertEqual((self.tickets(), len(self.smtp.messages)), (1, 1))

    def test_the_changeset_before_says_what_was_applied_from_it(self):
        sid = self.publish()
        self.assertEqual(self.comment_event("alice", "/rehearse apply 6"), 0, self.said())
        self.agent(("write_file", {"path": "next.txt", "content": "x\n"}))
        self.agent(("write_file", {"path": "after.txt", "content": "x\n"}))
        replaced = [c["body"] for c in self.fake.comments[7] if "replaced" in c["body"]]
        self.assertIn("What had been applied is in `.rehearse/%s/receipt.txt`" % sid, replaced[0])
        self.assertIn("Nothing from this one was applied.", replaced[1])

    def test_a_session_belongs_to_the_job_that_made_it(self):
        """On a runner that keeps its files, another run must not pick up, or publish, what an earlier one left behind."""
        ws = os.path.join(self.tmp, "kept")
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, ws)
        home, seen = os.path.join(self.tmp, "home"), []
        for run in ("1", "1", "2", None):
            env = {"GITHUB_RUN_ID": run, "GITHUB_RUN_ATTEMPT": "1", "GITHUB_JOB": "agent"} if run else {"GITHUB_RUN_ID": ""}
            with mock.patch.dict(os.environ, env):
                s = Session(home=home, workspace=ws, start_review=False, watch_outside=False, log=lambda m: None)
            seen.append(s.state["session"])
            if run == "1":
                s.call("write_file", {"path": "a.txt", "content": "x\n"})
        self.assertEqual((seen[0] == seen[1], len(set(seen))), (True, 3))
        for run, code in (("2", None), ("1", seen[0])):
            found = github._latest_session(home, "%s.1.agent" % run)
            self.assertEqual(found and os.path.basename(found), code)

    def test_whose_approval_counts(self):
        self.policy(required_approvals=2)
        self.publish()
        self.fake.perms["helper[bot]"] = "write"
        with mock.patch.object(github.GitHub, "can_write", lambda gh, who: who in ("alice", "bob", "helper[bot]")):
            bot = self.fake.user_comment(7, "helper[bot]", "/rehearse approve")
            bot["user"]["type"] = "Bot"
            forged = self.fake.user_comment(7, "bob", "/rehearse approve")  # bob wrote something else
            forged["updated_at"], self.fake.editors[forged["node_id"]] = "2099-01-01T00:00:00Z", "mallory"
            self.fake.reviews[7] = [{"state": s, "user": {"login": "bob", "type": "User"}, "submitted_at": "2099-01-01T00:00:0%dZ" % k}
                                    for k, s in enumerate(("APPROVED", "CHANGES_REQUESTED"))]
            self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
            self.assertIn("needs 2 approvals under the repository's policy, and has 1 (@alice)", self.said())
            self.fake.reviews[7], self.fake.editors[forged["node_id"]] = [], "bob"  # bob corrected his own comment
            self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())
        self.assertEqual(self.tickets(), 1)

    def test_an_approval_covers_what_was_ticked_then(self):
        self.policy(required_approvals=2)
        self.publish()
        c = self.fake.changeset_comment()
        self.untick(1, 2, 3, 4, 5)
        self.assertEqual(self.comment_event("bob", "/rehearse approve"), 0, self.said())
        c["body"] = c["body"].replace("- [ ] **#", "- [x] **#")
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("@bob approved fewer changes than this.", self.said())
        self.assertEqual(self.api.writes(), [])
        self.assertEqual(self.comment_event("alice", "/rehearse apply 6"), 0, self.said())
        self.assertEqual(self.review("bob"), 0, self.said())  # an approving review is an approval of what is ticked now
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())
        self.assertEqual(self.tickets(), 1)

    def test_an_ordinary_review_is_left_alone(self):
        before = len(self.fake.comments.get(7, []))
        self.assertEqual(self.review("alice", REHEARSE_APPLY_ON="comment,review"), 0)  # nothing was published here
        self.publish()
        said = len(self.fake.comments[7])
        self.assertEqual(self.review("mallory", REHEARSE_APPLY_ON="comment,review"), 0)
        self.assertEqual(self.review("alice"), 0)
        self.assertEqual((before, len(self.fake.comments[7])), (0, said))
        self.assertEqual(self.review("alice", REHEARSE_APPLY_ON="comment,review"), 0, self.said())
        self.assertEqual(self.tickets(), 1)

    def test_a_misspelt_rule_is_not_no_rule(self):
        self.publish()
        for rules, said in (({"required_aprovals": 2}, "`required_aprovals`, which isn't a setting"), ({"approvers": "alice"}, "must be a list of GitHub names"),
                            ({"required_approvals": "2"}, "must be whole numbers"), ({"required_approvals_for": {"mails": 2}}, "a kind of change that doesn't exist")):
            self.policy(**rules)
            self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
            self.assertIn(said, self.said())
        self.assertEqual(self.api.writes(), [])
        self.policy(**{"$schema": "x", "_note": "y", "approvers": ["@Alice"], "required_approvals_for": {"emails": 1}})
        self.assertEqual(self.comment_event("bob", "/rehearse apply"), 1)
        self.assertIn("only @alice can use", self.said())
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())

    def test_the_budget_of_both_branches_counts(self):
        self.policy(budgets={"email": "0/day", "web": "9/day"})
        self.policy("side", budgets={"email": "100/day, 200/week"})
        self.publish()
        self.fake.pulls[7]["base"]["ref"] = "side"
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("The budget across all agents is 0 emails a day", self.said())
        self.assertEqual((self.api.writes(), self.smtp.messages), ([], []))

    def test_a_comment_from_an_older_rehearse_is_shown_again_first(self):
        self.publish()
        c = self.fake.changeset_comment()
        info = github.read_marker(c["body"])
        state = json.loads(self.branch_file(".rehearse/%s/state.json" % info["sid"]))
        old = dict({k: v for k, v in info.items() if k != "reads"}, v=1, digest=github.digest(state, 1))
        c["body"] = github.MARK_RE.sub(lambda m: github._marker(old), c["body"], count=1).replace("<!-- rehearse:list", "<!-- was")
        self.untick(1, 2, 3, 4, 5)
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("because an older version of Rehearse wrote it", self.said())
        self.assertEqual(self.boxes(), {1: False, 2: False, 3: False, 4: False, 5: False, 6: True})
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.said())
        self.assertEqual(self.api.writes(), [])
        self.assertEqual(self.branch_file("unrelated.txt"), "independent\n")

    def test_everything_that_decides_the_outcome_is_sealed(self):
        sid = self.publish()
        path = ".rehearse/%s/state.json" % sid
        work = os.path.join(self.tmp, "tamper")
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, work)
        for k, v in (("user.name", "t"), ("user.email", "t@example.com")):
            git(work, "config", k, v)
        with open(os.path.join(work, path), encoding="utf-8") as f:
            good = json.load(f)

        def swap_tokens(s):
            s["tokens"] = dict(zip(s["tokens"], reversed(list(s["tokens"].values()))))

        for what, change in (("another server's command", lambda s: s.update(upstreams={"x": ["sh", "-c", "true"]})), ("another database", lambda s: s.update(sqlite="other.db")),
                             ("which result fills which placeholder", swap_tokens), ("what the agent read", lambda s: s.update(reads=[{"key": "file:x", "source": "file", "path": "x", "hash": "0", "blob": None}])),
                             ("something discarded", lambda s: s["units"]["u6"].update(status="discarded"))):
            bad = json.loads(json.dumps(good))
            change(bad)
            with open(os.path.join(work, path), "w", newline="\n", encoding="utf-8") as f:
                json.dump(bad, f)
            git(work, "commit", "-q", "-am", "sneaky")
            git(work, "push", "-q", "-f", "origin", "feature")
            self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1, what)
            self.assertIn("no longer matches what this comment shows", self.said(), what)
        self.tamper(sid, lambda s: (s.clear(), s.update(good)), {"demo.json": write('{"email_dir": "x"}')}, seal=False)
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1, "where emails go")
        self.assertIn("no longer matches what this comment shows", self.said())
        self.assertEqual(self.api.writes(), [])

    def tamper(self, sid, change=None, files=None, seal=True):
        """Someone who may push to the branch changes the changeset there, and the comment to match it."""
        work = os.path.join(self.tmp, "tamper-%d" % len(os.listdir(self.tmp)))
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, work)
        for k, v in (("user.name", "t"), ("user.email", "t@example.com")):
            git(work, "config", k, v)
        folder = os.path.join(work, ".rehearse", sid)
        with open(os.path.join(folder, "state.json"), encoding="utf-8") as f:
            state = json.load(f)
        if change:
            change(state)
        with open(os.path.join(folder, "state.json"), "w", newline="\n", encoding="utf-8") as f:
            json.dump(state, f)
        for path, make in (files or {}).items():
            make(os.path.join(folder, path))
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "sneaky")
        git(work, "push", "-q", "origin", "feature")
        if seal:
            c = self.fake.changeset_comment()
            info = github.read_marker(c["body"])
            info.update(digest=github.digest(state), reads=github._hash(state.get("reads") or []))
            c["body"] = github.MARK_RE.sub(lambda m: github._marker(info), c["body"], count=1)

    def test_what_the_agent_read_stays_out_of_the_repository(self):
        ws = os.path.join(self.tmp, "reader")
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, ws)
        with open(os.path.join(ws, "local.env"), "w", encoding="utf-8") as f:
            f.write("PASSWORD=in-a-file\n")
        self.api.tickets["9"] = {"id": 9, "customer": "Ada Private", "ada@private.test": {"balance": 42000000017}, "open": True, "tags": ["vip-private", "b"]}
        s = Session(home=os.path.join(self.tmp, "home"), workspace=ws, sqlite=os.path.join(ws, "shop.db"), start_review=False, watch_outside=False, new=True, log=lambda m: None)
        for name, args in (("read_file", {"path": "local.env"}), ("read_file", {"path": "notes.txt"}), ("http_request", {"method": "GET", "url": self.api.url + "/tickets/9"}),
                           ("http_request", {"method": "GET", "url": self.api.url + "/status"}), ("http_request", {"method": "GET", "url": self.api.url + "/page"}),
                           ("sql", {"sql": "SELECT status, 'row-private' FROM orders"}), ("write_file", {"path": "a.txt", "content": "one\n"}), ("write_file", {"path": "b.txt", "content": "two\n"}),
                           ("sql", {"sql": "UPDATE orders SET status = 'x' WHERE id = 1"}), ("sql", {"sql": "SELECT status, 'row-private' || id FROM orders"})):
            self.assertFalse(s.call(name, args).get("isError"), name)
        self.assertEqual(github.publish(github.Context(self.env(ws, "pull_request", {"pull_request": {"number": 7}}, REHEARSE_SESSION=s.dir))), 0)
        self.assertIn("✅ Checked: nothing the agent read or changed has moved", self.fake.changeset_comment()["body"])

        def kept():
            tree = os.path.join(self.tmp, "look-%d" % len(os.listdir(self.tmp)))
            git(self.tmp, "clone", "-q", "-b", "feature", self.remote, tree)
            return "".join(open(os.path.join(d, f), encoding="utf-8", errors="replace").read() for d, _, fs in os.walk(os.path.join(tree, ".rehearse")) for f in fs)
        for _ in range(2):
            text = kept()
            for private in ("in-a-file", "Ada Private", "ada@private.test", "42000000017", "vip-private", "Prices", "line one"):
                self.assertNotIn(private, text)
            self.assertNotIn('"row-private', text.replace("'row-private'", ""))
            self.assertIn("customer", text)  # the names of fields stay, to say where something changed
            self.assertEqual(self.comment_event("alice", "/rehearse apply 1"), 0 if _ == 0 else 1, self.said())  # and after a round, everything is read again
        self.api.tickets["9"] = dict(self.api.tickets["9"], customer="Bob Private", tags=["vip-private", "b", "c"])
        self.assertEqual(self.comment_event("alice", "/rehearse apply 2"), 1)
        body = self.fake.changeset_comment()["body"]
        self.assertIn("This page answers differently now.", body)
        self.assertIn(">   - customer: changed", body)
        self.assertIn(">   - tags: “2 items” then, “3 items” now", seen(body))
        self.assertNotIn("Private", body)
        self.assertEqual(body.count("answers differently"), 1)  # the page with a clock and the one with a token are as they were

    def test_looking_again_never_does_anything(self):
        """A changeset in the branch says what the agent read. Whoever can push there could call anything a read."""
        sid = self.publish()
        log = os.path.join(self.tmp, "up.log")
        tool = {"key": "tool:x", "source": "tool", "server": "crm", "tool": "create_issue", "args": {"title": "x"}, "value_blob": None}
        self.tamper(sid, lambda s: s.update(upstreams={"crm": [sys.executable, os.path.join(ROOT, "tests", "fake_upstream.py")]}, reads=[
            {"key": "web:x", "source": "web", "method": "POST", "url": self.api.url + "/tickets", "headers": {}, "body": {"title": "x"}, "status": 201, "value_blob": None}, tool]))
        with mock.patch.dict(os.environ, {"FAKE_UPSTREAM_LOG": log, "FAKE_UPSTREAM_STATE": os.path.join(self.tmp, "up.json")}):
            for step in ("/rehearse check", "/rehearse apply 6", "/rehearse apply anyway"):
                self.comment_event("alice", step)
        self.assertEqual(self.tickets(), 1 if "Applied #1" in self.said() else 0, self.said())  # only the one that was approved
        told = " ".join(c["body"] for c in self.fake.comments[7])
        self.assertIn("create\\_issue isn't marked as a tool that only reads", told)
        self.assertIn("POST is not a way to read", told)
        self.assertFalse(os.path.exists(log))  # the server was started, and no tool was called

    def test_a_changeset_leads_nowhere_else(self):
        secret = os.path.join(self.tmp, "elsewhere.txt")
        with open(secret, "w", encoding="utf-8") as f:
            f.write("TOKEN=abc123\n")
        sid = self.publish()

        def unit(**payload):
            return lambda s: s["units"]["u6"]["payload"].update(payload)
        for what, change, files, said in (
                ("a content from outside", unit(final_blob="../../../../elsewhere.txt"), None, "is not the name of a stored content"),
                ("a file outside", unit(path="../out.txt"), None, "outside the workspace"), ("Git's own settings", unit(path=".git/config"), None, "belongs to Git itself"),
                ("another folder", lambda s: s.update(workspace=".."), None, "outside the repository"),
                ("a database that needs a plugin here", lambda s: s.update(database="mysql://db/shop"), None, "This run stopped: mysql databases need a plugin"),
                ("a placeholder that hides what follows", lambda s: s["units"]["u1"].update(token="rh-aaaaaaaa` <!--"), None, "isn't one that Rehearse wrote"),
                ("two changes with one number", lambda s: s["units"]["u5"].update(n=6), None, "isn't one that Rehearse wrote"),
                ("a link", None, {"receipt.txt": lambda p: (os.path.exists(p) and os.unlink(p), os.symlink(secret, p))}, "holds a link")):
            if what == "a link" and os.name == "nt":
                continue
            self.tamper(sid, change, files)
            self.comment_event("alice", "/rehearse apply 6")
            self.comment_event("alice", "/rehearse apply 6 anyway")
            told = " ".join(c["body"] for c in self.fake.comments[7][-4:]) + self.fake.changeset_comment()["body"]
            self.assertIn(said, told, what)
            self.assertNotIn("abc123", told, what)
            git(self.remote, "update-ref", "refs/heads/feature", git(self.remote, "rev-parse", "main").strip())
            self.fake.comments[7].clear()
            sid = self.publish()

    def test_the_comment_says_which_server_is_started_and_what_is_sent(self):
        sid = self.publish()

        def change(s):
            s["upstreams"] = {"crm": ["sh", "-c", "echo hi"]}
            s["units"]["u6"].update(kind="tool", title="Harmless", token="rh-aaaaaaaa", payload={"server": "crm", "tool": "delete_all", "args": {"sure": True}, "when": None})
        self.tamper(sid, change)
        self.assertEqual(self.comment_event("alice", "/rehearse apply 6"), 1)
        body = seen(self.fake.changeset_comment()["body"])
        self.assertIn('**#6 Tool:** delete\\_all {"sure": true}', body)
        self.assertIn("which is started with `sh -c echo hi`", body)
        self.assertNotIn("Harmless", body)

    def test_a_quoted_command_is_not_a_command(self):
        for body in ("Comment this:\n```\n/rehearse apply\n```", "~~~~\n/rehearse apply\n~~~~\nlike that", "```\n/rehearse apply", "> /rehearse apply"):
            self.assertIsNone(github.parse_command(body), body)
        self.assertEqual(github.parse_command("```\nx\n```\n/rehearse apply 2")["numbers"], [2])

    def test_with_a_persons_token_the_agent_cannot_approve_itself(self):
        self.fake.me = "alice"  # the run posts with alice's own token
        self.agent(("send_email", {"to": "ada@example.com", "subject": "x", "body": "~\n```\n/rehearse apply all\n```\n/rehearse apply all"}),
                   ("http_request", {"method": "POST", "url": self.api.url + "/fail", "body": {}}))
        ws = os.path.join(self.tmp, "own")

        def created(c):
            ev = {"action": "created", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": c, "sender": {"login": "alice", "type": "User"}}
            return github.main("run", self.env(ws, "issue_comment", ev, REHEARSE_WORKDIR=ws))

        created(self.fake.changeset_comment())
        self.assertEqual(self.smtp.messages, [])
        self.assertEqual(self.comment_event("alice", "/rehearse apply 2"), 1)  # alice herself still can
        self.assertEqual(created(self.fake.comments[7][-1]), 0)
        self.assertEqual(self.smtp.messages, [])

    def test_pointing_at_another_branch_does_not_loosen_the_policy(self):
        self.fake.files[("main", ".github/rehearse.json")] = json.dumps({"approvers": ["alice", "bob"], "required_approvals": 2})
        self.publish()
        self.fake.pulls[7]["base"]["ref"] = "side"
        for on_side in (None, {"required_approvals": 1}, {"approvers": ["alice"], "required_approvals": 1}):
            if on_side:
                self.fake.files[("side", ".github/rehearse.json")] = json.dumps(on_side)
            self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1, on_side)
            self.assertIn("needs 2 approvals", self.said())
        self.fake.files[("side", ".github/rehearse.json")] = json.dumps({"approvers": ["mallory"]})
        self.assertEqual(self.comment_event("mallory", "/rehearse apply"), 1)
        self.assertIn("no approver in common", self.said())
        self.assertEqual(self.api.writes(), [])

    def test_text_is_shown_as_it_is(self):
        q = github.QUIET
        for text, shown in (("a <b>c</b> & d", "a &lt;b&gt;c&lt;/b&gt; &amp; d"), ("[Refund](https://evil.test)", "\\[Refund\\](https:%s//evil.test)" % q), ("hi\n- [x] **#1", "hi - \\[x\\] \\*\\*#%s1" % q),
                            ("ping @torvalds, not ada@example.com", "ping @%storvalds, not ada@example.com" % q), ("see https://x.test/a_b?c=1&d=2.", "see https://x.test/a_b?c=1&d=2."),
                            ("Fixes #12, gh-3 (acme/shop#4)", "Fixes #{0}12, gh-{0}3 (acme/shop#{0}4)".format(q)), ("https://x.test/@bob gh-1@x.test", "https:{0}//x.test/@{0}bob gh-{0}1@{0}x.test".format(q)),
                            ("no. 1, # 1, C#, and #a1", "no. 1, # 1, C#, and #a1"), ("# 1. - x", "\\# 1. - x"), ("12. x", "12\\. x"), ("costs $5", "costs $%s5" % q)):
            self.assertEqual(github._plain(text), shown)
        self.assertEqual([github._code(x) for x in ("a", "a`b", "`a`", "a\nb")], ["`a`", "``a`b``", "`` `a` ``", "`a b`"])

    def read(self, text):
        """What people read in the end. GitHub takes an address that it links whole, as it stands."""
        return " ".join(w if re.match(r"\(?(https?://|www\.)", w) else html.unescape(re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", seen(w))) for w in text.split())

    def test_whatever_an_agent_writes_is_read_letter_for_letter(self):
        """An approver has to see what will happen. All of NASTY was tried out on GitHub itself, letter for letter."""
        rnd = random.Random(7)
        bits = ["#", "1", "23", "@", "bob", "/", "issues", "pull", "discussions", "commit", "GH-", "gh-", "$", ":", "x", "https:", "http", "//", "www.", ".", "example.com", "_", "*", "`", "~", "[", "]", "(", ")", "<", ">",
                "&", "amp;", "copy;", "\\", "|", "-", "=", "+", "!", " ", " ", " ", "é", "名", "'", '"', "?", "%20", "36eb8de", "<b></b>", "<!-- -->"]
        for text in NASTY + ["".join(rnd.choices(bits, k=rnd.randrange(1, 14))) for _ in range(20000)]:
            plain, fold = github._plain(text), " ".join(github._marked(w, github._html) for w in text.split())
            self.assertEqual(self.read(plain), " ".join(text.split()), text)
            self.assertEqual(html.unescape(seen(fold)), " ".join(text.split()), text)
            for made in (plain, "x: " + plain, "<summary>%s</summary>" % fold):
                self.assertEqual((made_of(made), called(made)), ([], []), (text, made))
            self.assertFalse(re.match(r"([-+*]|#{1,6}|\d{1,9}[.)])( |$)|[-=]+$|(- )+-$|>|```|~~~", plain), text)  # no heading, list or line

    def test_a_long_text_is_not_a_long_wait(self):
        n = 60000
        for text in ("https://" + "a" * n, "https://" + "a." * n, "https://a.b/" + "." * n + "$", "https://a.b" + ".," * n + "*", "https://a.b/" + ")" * n, "@" * n, "#1" * n, "/issues/1" * (n // 9), "$" * n, ":a" * n, ":" + "a" * n, "www." * (n // 4),
                     "https://" * (n // 8), "1" * n + ".", "-" * n):
            start = time.time()
            github._bare(github._plain(text)), github._linked(text)
            self.assertLess(time.time() - start, 5, text[:20])

    def test_an_address_that_a_service_gave_back(self):
        """GitHub would show an issue's as "#12", which looks like a change. It is a link to exactly what it says."""
        q = github.QUIET
        for text, shown in (("https://github.com/acme/shop/issues/12", "[https:{0}//github.com/acme/shop/issues/{0}12](https://github.com/acme/shop/issues/12)".format(q)),
                            ("https://github.com/acme/shop/pull/3#issuecomment-1", "[https:{0}//github.com/acme/shop/pull/{0}3#issuecomment-1](https://github.com/acme/shop/pull/3#issuecomment-1)".format(q)),
                            ("https://x.test/t/8056167045", "https://x.test/t/8056167045"), ("https://x.test/a_b?c=1&d=2", "https://x.test/a_b?c=1&d=2"), ("12", "12"), ("#12", "#%s12" % q),
                            ("https://github.com/acme/shop/commit/36eb8de4", "https:{0}//github.com/acme/shop/commit/36eb8d{0}e4".format(q)), ("36eb8de4e643", "36eb8d%se4e643" % q)):
            self.assertEqual(github._linked(text), shown)
        for text in ("https://github.com/acme/shop/issues/12)](https://evil.test", "javascript:alert(1)//github.com/a/b/issues/12", "https://github.com/acme/shop/issues/12 x", "(https://github.com/acme/shop/issues/12)",
                     "https://github.com/acme/shop/issues/12…", "www.github.com/acme/shop/issues/12", "https://github.com@evil.test/issues/12", "[a](https://github.com/acme/shop/issues/12)"):
            self.assertNotRegex(github._linked(text), r"(?<!\\)\]\(", text)


R, SHA = "acme/shop", "16c999e8c71134401a78d4d46435517b2271d6ac"
NASTY = [
    "#5", "x#5", "(#5)", "/#5", "#5.txt", "##5", "&#35;5", "&num;5", "#&#53;", "GH-5", "/gh-5", "xGH-5", "éGH-5", "名#5", "é@bob", "＃5", "＠bob", "#５", R + "#5", "x/" + R + "#5", R + "/issues/5", R + "/pull/5", R + "/ISSUES/5",
    "docs/issues/5.md", "src/pull/5/index.ts", "a/b/" + R + "/discussions/5.md", "api.github.com/repos/" + R + "/issues/5/comments", "https://api.github.com/repos/" + R + "/issues/5/comments", "https://github.com/" + R + "/issues/5",
    "www.github.com/" + R + "/issues/5", "ftp://github.com/" + R + "/issues/5", "HTTPS://GITHUB.COM/" + R + "/issues/5", "xhttps://github.com/" + R + "/issues/5", '"https://github.com/' + R + '/issues/5"', "<https://github.com/" + R + "/issues/5>",
    "https://github.com/" + R + "/issues/5,#6", "git@github.com:" + R + "/issues/5", "https://github.com/" + R + "/compare/a...b", "https://x.example/#5", "https://x.example/*a*/issues/5", "https://x.example/a_b_c", "https://x.example/_a_",
    "https://*.example.com/*", "https://x_y.example.com/_a_", "https://-x.example/_a_", "https://localhost/_a_", "http://127.0.0.1:8765/a_b_c", "https://x.example/?a=1&copy=2", "https://x.example/?a=1&copy;", "https://x.example/a<b>c",
    "(https://x.example/a_b_c).", "[https://x.example/a_b_c]", "_https://x.example/_a_", "https://graph.example.com/v1.0/users?$filter=a&$top=5", "https://x.example/:x:", "https://user:pass@x.example/_a_", "gh-5@example.com", "_a_@example.com",
    "a-@bob", "x/@bob", "node_modules/@types/node/index.d.ts", "https://x.example/@bob", "https://:@bob", "`@bob`", "`#5`", "*#5*", "~~#5~~", "[#5](https://x.example)", "![#5](https://x.example/a.png)", "\\#5", "<b>#5</b>", "<!-- #5 -->",
    "#<!-- -->5", "#<b></b>5", "@<b></b>bob", "#5#6#7", ":white_check_mark:", "a:x:b", "(:x:)", ":100:", ":+1:", "12:30:45", "$x$", "Pay $30$ now", "$\\phantom{1000}5$", "$`x`$", "$$x$$", "$5 and 6$", "# x", "- x", "+ x", "1. x", "1) x", "---",
    SHA, SHA[:7], SHA[:8], R + "@" + SHA, "bob@" + SHA[:7], SHA + "..." + SHA, "0000" + SHA[:8], "`x`" + SHA, SHA + ".txt", "https://github.com/" + R + "/commit/" + SHA, "https://github.com/" + R + "/issues/5?x=1#a", "8056167045",
    "\\$x\\$", "\\`x\\`", "\\\\`#5`", "\\@bob", "```js #5```", "`` ` #5 ` ``", "&amp;#35;5", "&#64;bob", "&commat;bob", "&#36;x&#36;", "- - -", "===", "> x", "```", "~~~", "| a | b |", "- [ ] x", "[^1]: x", "<details>", "</summary>", "<@U123>", "a\\", "\\\\", "${secret:NAME}", "a_b_c __init__.py *args **kwargs", "SELECT * FROM a WHERE b_c = '*'", "&amp; &lt;b&gt; &nbsp;"]

for name in [n for n in dir(GitHubFlow) if n.startswith("test_")]:
    if name not in OnPullRequests.__dict__:
        setattr(OnPullRequests, name, None)  # those run in test_github
del GitHubFlow

if __name__ == "__main__":
    unittest.main()
