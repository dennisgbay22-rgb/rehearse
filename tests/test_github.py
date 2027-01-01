"""Rehearse on GitHub, end to end, against a stand-in GitHub API, a stand-in Polar and a real git remote."""
import base64
import html
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler
from unittest import mock

from helpers import ROOT, FakeAPI, FakeSMTP

sys.path.insert(0, ROOT)

from rehearse import github, plugins, services  # noqa: E402
from rehearse.core import NoLookupHTTPServer  # noqa: E402
from rehearse.session import Session  # noqa: E402

REPO = "acme/shop"


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def seen(text):
    """A comment as people see it: the marks in it show nothing."""
    return text.replace(github.QUIET, "")


def row(n, box="x"):
    """How a change's line in the list begins, in the comment's own text."""
    return "- [%s] **#%s%d " % (box, github.QUIET, n)


PEOPLE = {"alice", "bob", "carol", "dave", "mallory", "newcomer", "pat", "acme-agents"}  # who takes part in these tests


def on_github(body):
    """A comment's text as GitHub goes through it to make something of what it finds. Code, links and the texts of links are left alone,
    except in the title of a fold, where they are only text. A tag keeps what stands on its two sides apart. A comment may not."""
    text = github.FENCED_RE.sub("", body)
    fold = re.compile(r"<summary>.*?</summary>", re.S)
    folds, text = fold.findall(text), fold.sub("", text)
    text = re.sub(r"(?<![`\\])(`+)(?!`).+?(?<!`)\1(?!`)|(?<!\\)\[[^\]\n]*\]\([^)\s]*\)", "", text, flags=re.S)
    text = re.sub(r"(?:https?://|www\.)(?!\S*/(?:issues|pull|discussions|commit|compare)/)[^\s<]+", "", text)
    text = "\n".join([re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", text)] + folds)
    return html.unescape(re.sub(r"</?[a-z][^>]*>", "\0", re.sub(r"<!--.*?-->", "", text, flags=re.S)))


def made_of(body):
    """What GitHub would make something else of: a link to an issue, with a note under that issue, a commit's first seven characters, a
    formula or an emoji. This was tried out on GitHub itself on 25 December 2026."""
    text = on_github(body)
    return re.findall(r"#\d+|(?<![A-Za-z0-9_])gh-\d+|/(?:issues|pull|discussions)/\d+|\$[^$\0\n]+\$|(?<![A-Za-z0-9_]):(?:[+-]1|\d{3,4}|[a-z]\w*):", text, re.I) + \
        re.findall(r"(?<![A-Za-z0-9_])[0-9a-f]{7,40}(?![A-Za-z0-9_])", text)


def called(body):
    """The people and teams that GitHub would notify."""
    return re.findall(r"(?<![A-Za-z0-9_])@([A-Za-z0-9][\w-]*(?:/[\w-]+)?)", on_github(body), re.A)


class FakeGitHub:
    def __init__(self):
        self.private = False
        self.pulls, self.comments, self.reviews = {}, {}, {}
        self.written = []  # every text that Rehearse gave it to show
        self.perms = {"alice": "write", "bob": "write", "mallory": "read"}
        self.statuses, self.reactions, self.files = [], [], {}
        self.teams = {}  # {team: {person: state}}
        self.licences, self.polar_down = {"the-public-one's-key": {github.BENEFITS["team"]}}, False
        self.owner = "User"  # or "Organization"
        self.runs_may_open = False  # pull requests: off in GitHub's settings until someone allows it
        self.next_id = 100
        self.me = "github-actions[bot]"  # the account behind the run's token
        self.editors = {}  # who edited which comment last, by its node id
        self.trouble = []  # its own problems: [method, address, "before" or "after" it did what it was asked, how many times]
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _trouble(self, when):
                for t in fake.trouble:
                    if t[0] == self.command and re.search(t[1], self.path) and t[2] == when and t[3]:
                        t[3] -= 1
                        self._send(502, "<html>Unicorn!</html>")
                        return True
                return False

            def _send(self, code, obj=None):
                if code < 300 and self._trouble("after"):
                    return
                data = obj.encode() if isinstance(obj, str) else json.dumps(obj if obj is not None else {}).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _body(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                return json.loads(raw or b"{}")

            def do_GET(self):
                if self._trouble("before"):
                    return None
                u = urllib.parse.urlsplit(self.path)
                q = urllib.parse.parse_qs(u.query)
                p = u.path.split("/")
                with fake.lock:
                    if u.path == "/repos/%s" % REPO:
                        return self._send(200, {"private": fake.private, "default_branch": "main"})
                    if len(p) == 5 and p[4] == "pulls":
                        return self._send(200, list(fake.pulls.values()) if q.get("page") == ["1"] else [])
                    if len(p) == 6 and p[4] == "pulls":
                        return self._send(200, fake.pulls[int(p[5])])
                    if len(p) == 7 and p[4:6] == ["issues", "comments"]:
                        one = [c for cs in fake.comments.values() for c in cs if c["id"] == int(p[6])]
                        return self._send(200, one[0]) if one else self._send(404, {"message": "Not Found"})
                    if len(p) == 7 and p[4] == "issues" and p[6] == "comments":
                        allc = fake.comments.get(int(p[5]), [])
                        page, per = int(q.get("page", ["1"])[0]), int(q.get("per_page", ["30"])[0])
                        return self._send(200, allc[(page - 1) * per:page * per])
                    if len(p) == 7 and p[4] == "collaborators":
                        perm = fake.perms.get(p[5], "none")
                        return self._send(200, {"permission": perm, "role_name": perm})
                    if len(p) == 7 and p[4] == "pulls" and p[6] == "reviews":
                        return self._send(200, fake.reviews.get(int(p[5]), []))
                    if p[1:2] == ["orgs"] and p[3:4] == ["teams"]:  # only a token of the organization sees teams
                        team = fake.teams.get(p[4]) if self.headers.get("Authorization") == "Bearer org-secret" else None
                        if team is None or len(p) == 7 and p[6].lower() not in team:
                            return self._send(404, {"message": "Not Found"})
                        return self._send(200, {"state": team[p[6].lower()]} if len(p) == 7 else {"slug": p[4]})
                    if p[4:5] == ["contents"]:
                        key = (q.get("ref", [""])[0], "/".join(p[5:]))
                        if key in fake.files:
                            return self._send(200, {"content": base64.b64encode(fake.files[key].encode()).decode(),
                                                    "encoding": "base64"})
                        return self._send(404, {"message": "Not Found"})
                return self._send(404, {"message": "Not Found"})

            def do_POST(self):
                u = urllib.parse.urlsplit(self.path)
                p = u.path.split("/")
                body = self._body()
                if self._trouble("before"):
                    return None
                if p[4:5] == ["issues"] and len(body.get("body") or "") > 65536:
                    return self._send(422, {"message": "Validation Failed: body is too long (maximum is 65536 characters)"})
                with fake.lock:
                    if u.path == "/v1/customer-portal/license-keys/validate":
                        if fake.polar_down:
                            return self._send(503, {"error": "down"})
                        benefits = fake.licences.get(body.get("key"))
                        if benefits is not None and body.get("organization_id") == github.POLAR_ORG and (
                                not body.get("benefit_id") or body["benefit_id"] in benefits):
                            return self._send(200, {"status": "granted"})
                        return self._send(404, {"error": "ResourceNotFound"})
                    if u.path == "/graphql":
                        who = fake.editors.get(body["variables"]["id"])
                        return self._send(200, {"data": {"node": {"lastEditedAt": who and now(), "editor": who and {"login": who}}}})
                    if len(p) == 7 and p[4] == "issues" and p[6] == "comments":
                        fake.next_id += 1
                        c = {"id": fake.next_id, "node_id": "IC_%d" % fake.next_id, "body": body["body"], "created_at": now(), "updated_at": now(),
                             "user": {"login": fake.me, "type": "Bot" if fake.me.endswith("[bot]") else "User"},
                             "html_url": "https://github.com/%s/pull/%s#c%d" % (REPO, p[5], fake.next_id)}
                        fake.comments.setdefault(int(p[5]), []).append(c)
                        fake.written.append(body["body"])
                        return self._send(201, c)
                    if len(p) == 8 and p[7] == "reactions":
                        fake.reactions.append((int(p[6]), body["content"]))
                        for c in (c for cs in fake.comments.values() for c in cs if c["id"] == int(p[6])):
                            c.setdefault("reactions", {})[body["content"]] = c.get("reactions", {}).get(body["content"], 0) + 1
                        return self._send(201, {"content": body["content"], "user": {"login": fake.me}})
                    if len(p) == 5 and p[4] == "pulls":
                        if not fake.runs_may_open:
                            return self._send(403, {"message": "GitHub Actions is not permitted to create or approve pull requests."})
                        fake.pulls[8] = {"number": 8, "title": body["title"], "body": body["body"], "base": {"ref": body["base"], "repo": {"full_name": REPO}},
                                         "head": {"ref": body["head"], "sha": "x", "repo": {"full_name": REPO}}}
                        return self._send(201, fake.pulls[8])
                    if p[4:5] == ["statuses"]:
                        fake.statuses.append(dict(body, sha=p[5]))
                        return self._send(201, {})
                return self._send(404, {"message": "Not Found"})

            def do_PATCH(self):
                p = urllib.parse.urlsplit(self.path).path.split("/")
                body = self._body()
                if self._trouble("before"):
                    return None
                if len(body.get("body") or "") > 65536:
                    return self._send(422, {"message": "Validation Failed: body is too long (maximum is 65536 characters)"})
                with fake.lock:
                    for cs in fake.comments.values():
                        for c in cs:
                            if c["id"] == int(p[6]):
                                c["body"] = body["body"]
                                fake.written.append(body["body"])
                                return self._send(200, c)
                return self._send(404, {})

        self.httpd = NoLookupHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def user_comment(self, n, login, body):
        with self.lock:
            self.next_id += 1
            c = {"id": self.next_id, "node_id": "IC_%d" % self.next_id, "body": body, "created_at": now(), "updated_at": now(),
                 "user": {"login": login, "type": "User"}, "html_url": "x"}
            self.comments.setdefault(n, []).append(c)
            return c

    def changeset_comment(self, n=7):
        return next(c for c in self.comments.get(n, []) if github.read_marker(c["body"]))

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def git(cwd, *args):
    return subprocess.run(["git"] + list(args), cwd=cwd, check=True, capture_output=True, encoding="utf-8",
                          errors="replace").stdout


class GitHubFlow(unittest.TestCase):
    def setUp(self):
        self.env_patch = mock.patch.dict(os.environ, {  # line endings stay as written, as on Linux and macOS
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.autocrlf", "GIT_CONFIG_VALUE_0": "false"})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        for k in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_JOB"):  # the run of these tests isn't the run in them
            os.environ.pop(k, None)
        self.tmp = tempfile.mkdtemp(prefix="rehearse-gh-12-")  # GitHub would link that, too, where a message names a folder
        self.fake, self.api, self.smtp = FakeGitHub(), FakeAPI(), FakeSMTP()
        self.remote = os.path.join(self.tmp, "remote.git")
        git(self.tmp, "init", "-q", "--bare", "-b", "main", self.remote)
        seed = os.path.join(self.tmp, "seed")
        git(self.tmp, "clone", "-q", self.remote, seed)
        for k, v in (("user.name", "t"), ("user.email", "t@example.com")):
            git(seed, "config", k, v)
        with open(os.path.join(seed, "notes.txt"), "w", newline="\n", encoding="utf-8") as f:
            f.write("line one\n")
        conn = sqlite3.connect(os.path.join(seed, "shop.db"))
        conn.executescript("CREATE TABLE orders (id INTEGER PRIMARY KEY, status TEXT, note TEXT);"
                           "INSERT INTO orders VALUES (1, 'open', NULL);")
        conn.commit()
        conn.close()
        git(seed, "add", "-A")
        git(seed, "commit", "-q", "-m", "seed")
        git(seed, "push", "-q", "origin", "main")
        git(seed, "checkout", "-q", "-b", "feature")
        git(seed, "push", "-q", "origin", "feature")
        self.fake.pulls[7] = {"number": 7, "head": {"ref": "feature", "sha": "x", "repo": {"full_name": REPO}},
                              "base": {"ref": "main", "repo": {"full_name": REPO}}}
        os.environ.update({
            "REHEARSE_SMTP_HOST": "127.0.0.1", "REHEARSE_SMTP_PORT": str(self.smtp.port),
            "REHEARSE_SMTP_SECURITY": "none", "REHEARSE_SMTP_FROM": "agent@example.com"})
        os.environ.pop("REHEARSE_EMAIL_DIR", None)

    def tearDown(self):
        self.fake.close()
        self.api.close()
        self.smtp.close()
        said = re.findall(r"#\d+", git(self.remote, "log", "--all", "--format=%B"))
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.assertEqual((sorted({x for text in self.fake.written for x in made_of(text)}), sorted(set(said))), ([], []),
                         "GitHub would make something else of these, in comments and in commits")
        self.assertLessEqual({x.lower() for text in self.fake.written for x in called(text)}, PEOPLE, "GitHub would notify strangers")

    def env(self, workspace, event_name, event, **extra):
        path = os.path.join(self.tmp, "event-%s.json" % uuid.uuid4().hex)  # two runs can start within one tick of the clock
        event = dict(event, repository={"private": self.fake.private, "default_branch": "main", "owner": {"login": "acme", "type": self.fake.owner}})
        with open(path, "w", encoding="utf-8") as f:
            json.dump(event, f)
        env = {"GITHUB_REPOSITORY": REPO, "GITHUB_TOKEN": "t", "GITHUB_WORKSPACE": workspace,
               "GITHUB_API_URL": self.fake.url, "REHEARSE_GIT_REMOTE": self.remote, "GITHUB_EVENT_NAME": event_name,
               "GITHUB_EVENT_PATH": path, "REHEARSE_HOME": os.path.join(self.tmp, "home"),
               "REHEARSE_LICENSE_URL": self.fake.url + "/v1/customer-portal/license-keys/validate"}
        if not self.fake.private:  # most tests are about what Team can do; those about keys say which
            env["REHEARSE_LICENSE_KEY"] = "the-public-one's-key"
        env.update(extra)
        return env

    def work(self, branch="feature"):
        """An agent works through Rehearse in a checkout of this branch. Returns the checkout and the session."""
        ws = os.path.join(self.tmp, "agent-run")
        if os.path.exists(ws):
            ws += "-%d" % len(os.listdir(self.tmp))
        git(self.tmp, "clone", "-q", "-b", branch, self.remote, ws)
        s = Session(home=os.path.join(self.tmp, "home"), workspace=ws, sqlite=os.path.join(ws, "shop.db"),
                    start_review=False, watch_outside=False, log=lambda m: None)
        t = s.call("http_request", {"method": "POST", "url": self.api.url + "/tickets", "body": {"title": "Refund"}})
        t = github.refs_in(t["content"][0]["text"])[0]
        s.call("send_email", {"to": "ada@example.com", "subject": "Your refund", "body": "Follow it: %s.url" % t})
        s.call("edit_file", {"path": "notes.txt", "old_text": "line one\n", "new_text": "line one\nticket %s.url\n" % t})
        s.call("sql", {"sql": "UPDATE orders SET status = 'refunded', note = ? WHERE id = 1", "params": [t + ".url"]})
        s.call("send_email", {"to": "boss@example.com", "subject": "Big one", "body": "x", "when": t + ".id > 9999"})
        s.call("write_file", {"path": "unrelated.txt", "content": "independent\n"})
        return ws, s

    def publish(self):
        """An agent works on the pull request's branch, and its run publishes there."""
        ws, s = self.work()
        ctx = github.Context(self.env(ws, "pull_request", {"pull_request": {"number": 7}}, REHEARSE_SESSION=s.dir))
        self.assertEqual(github.publish(ctx), 0)
        return s.state["session"]

    def head(self, branch="feature"):
        return git(self.remote, "rev-parse", branch).strip()

    def opened(self, n, action="opened"):
        """The approval workflow's run for a pull request that was opened, or got a new commit."""
        pr = self.fake.pulls[n]
        ws = os.path.join(self.tmp, "opened-%s" % uuid.uuid4().hex)
        return github.main("run", self.env(ws, "pull_request", {"action": action, "pull_request": pr}, REHEARSE_WORKDIR=ws))

    def comment_event(self, login, body, workspace=None):
        c = self.fake.user_comment(7, login, body)
        ws = workspace or os.path.join(self.tmp, "run-%d" % c["id"])
        ev = {"action": "created", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": c,
              "sender": {"login": login, "type": "User"}}
        return github.main("run", self.env(ws, "issue_comment", ev, REHEARSE_WORKDIR=ws))

    def branch_file(self, path):
        return git(self.remote, "show", "feature:" + path)

    def test_the_demo_agent_publishes_and_a_later_run_applies_it(self):
        """As on this repository's demo pull request: the agent's run and the approval are separate processes."""
        from rehearse.demo import make_world
        seed = os.path.join(self.tmp, "demo-seed")  # the demo's world is part of the repository, as here
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, seed)
        for k, v in (("user.name", "t"), ("user.email", "t@example.com")):
            git(seed, "config", k, v)
        make_world(os.path.join(seed, "demo"))
        git(seed, "add", "-A")
        git(seed, "commit", "-q", "-m", "demo world")
        git(seed, "push", "-q", "origin", "feature")
        ws = os.path.join(self.tmp, "demo-agent")
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, ws)
        env = dict(os.environ, PYTHONPATH=ROOT, **self.env(ws, "pull_request", {"pull_request": {"number": 7}}))
        r = subprocess.run([sys.executable, "-m", "rehearse", "github", "demo-agent"], cwd=ws, env=env,
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("\u2705 Checked", self.fake.changeset_comment()["body"])
        c = self.fake.user_comment(7, "alice", "/rehearse apply")
        run_ws = os.path.join(self.tmp, "demo-apply")
        ev = {"action": "created", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": c,
              "sender": {"login": "alice", "type": "User"}}
        env = dict(os.environ, PYTHONPATH=ROOT, **self.env(run_ws, "issue_comment", ev, REHEARSE_WORKDIR=run_ws))
        r = subprocess.run([sys.executable, "-m", "rehearse", "github", "run"], cwd=self.tmp, env=env,
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + self.fake.changeset_comment()["body"][:2500])
        body = self.fake.changeset_comment()["body"]
        self.assertIn("### Rehearse: done", body)
        self.assertIn("did not hold", body)  # the manager's email: the refund was under the limit
        notes = self.branch_file("demo/workspace/notes.md")
        self.assertIn("refunded $40.00 for order 1042 (refund re_7001, ticket http://127.0.0.1:8765/tickets/101)",
                      notes)
        self.assertNotIn("arrived damaged", notes)
        self.assertEqual(self.fake.statuses[-1]["state"], "success")

    def test_publish_then_apply_from_a_comment(self):
        sid = self.publish()
        body = seen(self.fake.changeset_comment()["body"])
        self.assertIn("### Rehearse: the agent wants to make 6 changes", body)
        self.assertIn("```mermaid", body)
        self.assertIn("- [x] **#1 Web request:** POST", body)
        self.assertIn("(uses #1)", body)
        self.assertIn("✅ Checked: nothing the agent read or changed has moved", body)
        state = json.loads(self.branch_file(".rehearse/%s/state.json" % sid))
        self.assertEqual(state["workspace"], ".")
        self.assertEqual(state["sqlite"], "shop.db")
        self.assertEqual(self.fake.statuses[-1]["state"], "pending")
        self.assertEqual(self.api.writes(), [])

        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0)
        self.assertEqual(len([r for r in self.api.writes() if r["path"] == "/tickets"]), 1)
        self.assertEqual([m["to"] for m in self.smtp.messages], [["ada@example.com"]])
        self.assertIn("Follow it: http://example.test/t/500", self.smtp.messages[0]["data"])
        self.assertEqual(self.branch_file("notes.txt"), "line one\nticket http://example.test/t/500\n")
        self.assertEqual(self.branch_file("unrelated.txt"), "independent\n")
        db = os.path.join(self.tmp, "check.db")
        with open(db, "wb") as f:
            f.write(subprocess.run(["git", "show", "feature:shop.db"], cwd=self.remote, capture_output=True).stdout)
        conn = sqlite3.connect(db)
        self.assertEqual(conn.execute("SELECT status, note FROM orders").fetchall(),
                         [("refunded", "http://example.test/t/500")])
        conn.close()
        body = seen(self.fake.changeset_comment()["body"])
        self.assertIn("### Rehearse: done", body)
        self.assertIn("✅ **#1 Web request:**", body)
        self.assertIn("⏭️ **#5 Email:**", body)
        self.assertIn("Applied by @alice", body)
        replies = [seen(c["body"]) for c in self.fake.comments[7] if c["user"]["type"] == "Bot" and not github.read_marker(c["body"])]
        self.assertIn("✅ Applied #1, #2, #3, #4, #6.", replies[-1])
        self.assertIn("⏭️ Skipped #5", replies[-1])
        self.assertEqual(self.fake.statuses[-1]["state"], "success")
        receipt = self.branch_file(".rehearse/%s/receipt.txt" % sid)
        self.assertIn("applied", receipt)
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)  # nothing left: said so, nothing redone
        self.assertEqual(len([r for r in self.api.writes() if r["path"] == "/tickets"]), 1)

    def test_the_first_comment_says_only_what_the_agents_job_can_know(self):
        """The agent's job has none of the approval workflow's keys, secrets and settings. That is right, and not a change."""
        self.fake.private = True
        self.fake.licences["good-key"] = {github.BENEFITS["team"]}
        mail = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("REHEARSE_SMTP_")}
        issues = os.path.join(self.tmp, "issues.json")
        with open(issues, "w", encoding="utf-8") as f:
            json.dump({"issues": {"42": {"id": 9042, "number": 42, "title": "Broken door"}}, "comments": []}, f)
        there = {"SHOP_KEY": "sk-not-in-the-agents-job", "FAKE_UPSTREAM_STATE": issues}

        def agent(folder, then=lambda ws: None):
            ws = os.path.join(self.tmp, folder)
            git(self.tmp, "clone", "-q", "-b", "feature", self.remote, ws)
            with mock.patch.dict(os.environ, there):
                s = Session(home=os.path.join(self.tmp, "home"), workspace=ws, start_review=False, watch_outside=False, log=lambda m: None,
                            secret_hosts={"SHOP_KEY": ["127.0.0.1"]}, upstreams={"crm": [sys.executable, os.path.join(ROOT, "tests", "fake_upstream.py")]})
                for name, args in (("http_request", {"method": "GET", "url": self.api.url + "/status", "headers": {"Authorization": "Bearer ${secret:SHOP_KEY}"}}),
                                   ("get_issue", {"number": 42}), ("read_file", {"path": "notes.txt"}),
                                   ("send_email", {"to": "ada@example.com", "subject": "Hi", "body": "x"}), ("write_file", {"path": "new.txt", "content": "x\n"})):
                    res = s.call(name, args)
                    self.assertFalse(res.get("isError"), res)
            then(ws)
            self.assertEqual(github.publish(github.Context(self.env(ws, "pull_request", {"pull_request": {"number": 7}}, REHEARSE_SESSION=s.dir))), 0)
            return [c for c in self.fake.comments[7] if github.read_marker(c["body"])][-1]["body"]

        body = agent("job")
        for no in ("Something changed", "Before these can be applied", "Checked:", "licence"):
            self.assertNotIn(no, body)
        c = self.fake.user_comment(7, "alice", "/rehearse check")
        ev = {"action": "created", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": c, "sender": {"login": "alice", "type": "User"}}
        ws = os.path.join(self.tmp, "approval")
        with mock.patch.dict(os.environ, dict(there, **mail)):
            self.assertEqual(github.main("run", self.env(ws, "issue_comment", ev, REHEARSE_WORKDIR=ws, REHEARSE_LICENSE_KEY="good-key",
                                                         REHEARSE_SECRETS="SHOP_KEY@127.0.0.1", REHEARSE_READ_TOOLS="get_issue")), 0)
        self.assertIn("\u2705 Checked: nothing the agent read or changed has moved", self.fake.changeset_comment()["body"])

        def edit(ws):
            with open(os.path.join(ws, "notes.txt"), "a", encoding="utf-8", newline="\n") as f:
                f.write("a colleague's line\n")
        body = agent("job-2", edit)  # what this job can see is still said
        self.assertIn("notes.txt has changed since the agent read it", body)
        self.assertEqual(body.count(">\n> - "), 1, body)

    def test_a_run_that_may_not_open_a_pull_request(self):
        """GitHub's own setting for new repositories. The run says where to open one, and opening it brings the changeset."""
        ws, s = self.work("main")
        sid, summary = s.state["session"], os.path.join(self.tmp, "summary.md")
        self.assertEqual(github.main("publish", self.env(ws, "workflow_dispatch", {}, REHEARSE_SESSION=s.dir, GITHUB_STEP_SUMMARY=summary)), 1)
        with open(summary, encoding="utf-8") as f:
            said = f.read()
        self.assertIn("GitHub Actions is not permitted to create or approve pull requests)", said)
        self.assertIn("https://github.com/%s/compare/main...rehearse/%s?expand=1&title=Rehearse%%3A%%206%%20changes%%20from" % (REPO, sid), said)
        self.assertEqual(self.fake.comments, {})

        def pull(n, ref, repo=REPO):
            self.fake.pulls[n] = {"number": n, "body": "", "head": {"ref": ref, "sha": "sha-%d" % n, "repo": {"full_name": repo}},
                                  "base": {"ref": "main", "repo": {"full_name": REPO}}}
        pull(8, "rehearse/" + sid)
        self.assertEqual(self.opened(8), 0)
        self.assertEqual(self.opened(8, "synchronize"), 0)
        body, = [c["body"] for c in self.fake.comments[8]]  # posted once
        self.assertIn("### Rehearse: the agent wants to make 6 changes", body)
        self.assertIn("\u2705 Checked", body)
        self.assertEqual({x["state"] for x in self.fake.statuses}, {"pending"})
        c = self.fake.user_comment(8, "alice", "/rehearse apply")
        ev = {"action": "created", "issue": {"number": 8, "pull_request": {"url": "x"}}, "comment": c, "sender": {"login": "alice", "type": "User"}}
        ws = os.path.join(self.tmp, "approval")
        self.assertEqual(github.main("run", self.env(ws, "issue_comment", ev, REHEARSE_WORKDIR=ws)), 0, self.fake.comments[8][-1]["body"])
        self.assertEqual(self.tickets(), 1)
        self.assertIn("ticket http://", git(self.remote, "show", "rehearse/%s:notes.txt" % sid))
        for n, ref, repo in ((9, "rehearse/" + sid, "evil/shop"), (10, "rehearse/20990101-000000-abcd", REPO), (11, "feature", REPO), (12, "rehearse/" + sid, REPO)):
            if n == 10:
                git(self.remote, "branch", ref, "main")  # there is no changeset in it
            pull(n, ref, repo)
            self.assertEqual(self.opened(n), 0)
            self.assertNotIn(n, self.fake.comments)  # a fork's, an empty one, another branch, and one where everything is done
            self.assertEqual((self.fake.statuses[-1]["sha"], self.fake.statuses[-1]["state"]), ("sha-%d" % n, "success"))

    def test_a_run_that_opens_the_pull_request(self):
        self.fake.runs_may_open = True
        ws, s = self.work("main")
        self.assertEqual(github.main("publish", self.env(ws, "workflow_dispatch", {}, REHEARSE_SESSION=s.dir)), 0)
        self.assertEqual(self.fake.pulls[8]["title"], "Rehearse: 6 changes from an agent run")
        self.assertIn("the agent wants to make 6 changes", self.fake.changeset_comment(8)["body"])
        posted = self.fake.comments.pop(8)  # with a person's token, GitHub starts the approval workflow before the run has commented
        self.assertEqual(self.opened(8), 0)
        self.assertNotIn(8, self.fake.comments)
        self.fake.comments[8] = posted
        self.assertEqual(self.opened(8, "synchronize"), 0)
        self.assertEqual(len(self.fake.comments[8]), 1)

    def test_the_check_is_on_every_commit_that_rehearse_adds(self):
        """GitHub ties a check to one commit. A repository can require this one before merging."""
        rule = services.planned({"method": "POST", "url": self.api.url + "/tickets"}, "DELETE /tickets/{id}")
        with mock.patch.dict(services.SERVICES, {"127.0.0.1": ("Test", [rule])}):
            self.publish()
            for say, state, words in (("discard 6", "pending", "5 changes are waiting for approval"), ("apply 1", "pending", "Rehearse: 1 applied, 4 waiting"),
                                      ("discard all", "success", "No agent changes are waiting"), ("undo all", "success", "No agent changes are waiting")):
                before = self.head()
                self.assertEqual(self.comment_event("alice", "/rehearse " + say), 0, self.fake.comments[7][-1]["body"])
                last = self.fake.statuses[-1]
                self.assertNotEqual(self.head(), before, say)
                self.assertEqual((last["sha"], last["state"], last["description"]), (self.head(), state, words), say)

    def test_unticking_in_the_comment_cascades_and_holds_back(self):
        self.publish()
        c = self.fake.changeset_comment()
        before = c["body"]
        c["body"] = before.replace(row(1), row(1, " "))
        ev = {"action": "edited", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": c,
              "changes": {"body": {"from": before}}, "sender": {"login": "alice", "type": "User"}}
        self.assertEqual(github.run(github.Context(self.env(self.tmp, "issue_comment", ev))), 0)
        body = self.fake.changeset_comment()["body"]
        self.assertEqual({k: v for k, v in github.ticks(body).items()},
                         {1: False, 2: False, 3: False, 4: False, 5: False, 6: True})
        self.assertIn("Unticking #1 also unticked #2, #3, #4, #5, which use its result.", seen(body))
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0)
        self.assertEqual(self.api.writes(), [])
        self.assertEqual(self.branch_file("unrelated.txt"), "independent\n")
        self.assertIn(row(1, " "), self.fake.changeset_comment()["body"])

    def test_who_may_apply(self):
        self.publish()
        self.assertEqual(self.comment_event("mallory", "/rehearse apply"), 1)
        self.assertIn("only people with write access", self.fake.comments[7][-1]["body"])
        self.fake.pulls[7]["head"]["repo"]["full_name"] = "evil/shop"
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("doesn't apply changesets from forks", self.fake.comments[7][-1]["body"])
        self.assertEqual(self.api.writes(), [])

    def test_private_repositories_need_a_licence(self):
        self.fake.private = True
        self.publish()
        self.assertNotIn("licence", self.fake.changeset_comment()["body"])  # the agent's job can't know: the key isn't there
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("This private repository has no licence key", self.fake.comments[7][-1]["body"])
        self.assertIn("add the key as the repository secret", self.fake.comments[7][-1]["body"])
        self.assertEqual(self.api.writes(), [])
        self.fake.licences["good-key"] = {github.BENEFITS["team"]}
        c = self.fake.user_comment(7, "alice", "/rehearse apply")
        ev = {"action": "created", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": c,
              "sender": {"login": "alice", "type": "User"}}
        env = self.env(os.path.join(self.tmp, "licensed"), "issue_comment", ev, REHEARSE_LICENSE_KEY="good-key")
        self.assertEqual(github.run(github.Context(env)), 0)
        self.assertEqual(len([r for r in self.api.writes() if r["path"] == "/tickets"]), 1)

    def test_a_key_from_before_a_change_of_plan(self):
        """A customer who moves to another plan has a new key. The old one says where that is, and the new one works at once."""
        self.fake.private = True
        self.fake.licences["new-key"] = {github.BENEFITS["team"]}
        ws, s = self.work()
        env = self.env(ws, "pull_request", {"pull_request": {"number": 7}}, REHEARSE_SESSION=s.dir, REHEARSE_LICENSE_KEY="old-key")
        self.assertEqual(github.main("publish", env), 0)
        self.assertIn("key that isn't valid", self.fake.changeset_comment()["body"])
        self.assertIn("(https://polar.sh/rehearse/portal)", self.fake.changeset_comment()["body"])
        self.assertEqual(self.apply_with("old", REHEARSE_LICENSE_KEY="old-key"), 1)
        self.assertIn("a change of plan gives a new key", self.fake.comments[7][-1]["body"])
        self.assertEqual(self.tickets(), 0)
        self.assertEqual(self.apply_with("new", REHEARSE_LICENSE_KEY="new-key"), 0, self.fake.comments[7][-1]["body"])
        self.assertEqual(self.tickets(), 1)

    def test_github_has_a_problem_for_a_moment(self):
        """It happens every week. Nothing is done twice, and nothing gets lost."""
        self.addCleanup(setattr, github, "AGAIN", github.AGAIN)
        github.AGAIN = (0, 0, 0)
        self.fake.trouble = [["PATCH", "comments", "before", 2], ["PATCH", "comments", "after", 1], ["GET", "pulls", "before", 3], ["GET", "comments", "after", 2],
                             ["GET", "permission", "before", 1], ["POST", "statuses", "after", 1], ["POST", "reactions", "before", 2],
                             ["POST", "issues/7/comments", "after", 3]]  # each of these answers got lost, and the comment is there
        self.publish()
        self.fake.trouble[-1][3] = 1
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.fake.comments[7][-1]["body"])
        self.assertEqual([t[3] for t in self.fake.trouble], [0] * 8)
        self.assertIn("### Rehearse: done", self.fake.changeset_comment()["body"])
        bodies = [c["body"] for c in self.fake.comments[7]]
        self.assertEqual((len(bodies), len(set(bodies))), (3, 3))  # the changeset, alice's comment and one reply
        self.assertEqual((self.tickets(), len(self.smtp.messages)), (1, 1))

    def test_the_list_cannot_be_written_after_it_happened(self):
        """What happened has to be said all the same, and the list can be written later."""
        self.addCleanup(setattr, github, "AGAIN", github.AGAIN)
        github.AGAIN = (0, 0, 0)
        self.publish()
        self.fake.trouble = [["PATCH", "comments", "before", 100]]
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0)
        said = seen(self.fake.comments[7][-1]["body"])
        self.assertRegex(said, r"✅ Applied #1, [\s\S]*The list above isn't up to date: GitHub didn't take it \(PATCH .*: HTTP 502\)")
        self.assertNotIn("Unicorn", said)
        self.assertEqual(self.comment_event("alice", "/rehearse undo 1"), 1)  # not while the list shows something else than what there is
        self.assertIn("comment `/rehearse check` to see where things are", self.fake.comments[7][-1]["body"])
        self.fake.trouble = []
        self.assertIn(row(1), self.fake.changeset_comment()["body"])
        self.assertEqual(self.comment_event("alice", "/rehearse check"), 0)
        self.assertIn("### Rehearse: done", self.fake.changeset_comment()["body"])
        self.assertEqual(self.tickets(), 1)

    def test_github_is_down(self):
        self.addCleanup(setattr, github, "AGAIN", github.AGAIN)
        github.AGAIN = (0, 0, 0)
        self.publish()
        self.fake.trouble = [["GET", "permission", "before", 100]]
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        said = self.fake.comments[7][-1]["body"]
        self.assertRegex(said, r"This run stopped: GET .*/permission: HTTP 502\. That is a problem on GitHub's side\.")  # and not "you may not"
        self.assertEqual(self.api.writes(), [])
        self.fake.trouble = [[m, ".", "before", 100] for m in ("GET", "POST", "PATCH")]
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertEqual(self.api.writes(), [])

    def test_git_loses_its_connection(self):
        self.addCleanup(setattr, github, "AGAIN", github.AGAIN)
        github.AGAIN = (0, 0, 0)
        self.publish()
        real, broken = subprocess.run, {"fetch": 1, "push": 3}

        def run(cmd, **kw):
            verb = next((x for x in cmd if x in broken), None)
            r = real(cmd, **kw)  # the push gets there, and its answer doesn't come back
            if verb and broken[verb]:
                broken[verb] -= 1
                return types.SimpleNamespace(returncode=128, stdout=b"", stderr=b"fatal: unable to access 'https://github.com/acme/shop/': "
                                                                                b"The requested URL returned error: 502")
            return r
        with mock.patch.object(github.subprocess, "run", run):
            self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.fake.comments[7][-1]["body"])
        self.assertEqual(broken, {"fetch": 0, "push": 0})
        self.assertEqual((self.tickets(), len(self.smtp.messages)), (1, 1))
        self.assertIn('"status": "applied"', self.branch_file(".rehearse/%s/state.json" % github.read_marker(self.fake.changeset_comment()["body"])["sid"]))

    def apply_with(self, name, **settings):
        """Alice comments /rehearse apply, in a run with these settings. Returns the run's exit code."""
        c = self.fake.user_comment(7, "alice", "/rehearse apply")
        ev = {"action": "created", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": c,
              "sender": {"login": "alice", "type": "User"}}
        ws = os.path.join(self.tmp, name)
        return github.main("run", self.env(ws, "issue_comment", ev, REHEARSE_WORKDIR=ws, **settings))

    def tickets(self):
        return len([r for r in self.api.writes() if r["path"] == "/tickets"])

    def test_an_enterprise_key_works_on_private_repositories(self):
        self.fake.private = True
        self.fake.files[("main", ".github/rehearse.json")] = json.dumps({"required_approvals": 1})  # as Team has
        self.fake.licences["RH-ENT-KEY"] = {"25f8a995-e970-4a57-a9db-c5b23826cd12"}  # Enterprise's benefit in Polar
        self.publish()
        self.assertEqual(self.apply_with("no-key"), 1)
        self.assertEqual(self.tickets(), 0)
        self.assertEqual(self.apply_with("enterprise", REHEARSE_LICENSE_KEY="RH-ENT-KEY"), 0,
                         self.fake.comments[7][-1]["body"])
        self.assertEqual(self.tickets(), 1)

    def enterprise_package(self, features=("*",), problem=None):
        """A stand-in for the Rehearse Enterprise package, which checks its signed licences itself."""
        package, check = types.ModuleType("rehearse_enterprise"), types.ModuleType("rehearse_enterprise.licence")

        class LicenceError(Exception):
            pass

        def require(feature):
            if feature not in features:
                raise LicenceError("doesn't include %s" % feature)
            if problem:
                raise LicenceError(problem)

        check.LicenceError, check.require = LicenceError, require
        check.current = lambda: types.SimpleNamespace(features=list(features))
        package.licence, package.register = check, lambda api: None
        for patch in (mock.patch.dict(sys.modules, {"rehearse_enterprise": package, "rehearse_enterprise.licence": check}),
                      mock.patch.dict(os.environ, {"REHEARSE_PLUGINS": "rehearse_enterprise"})):
            patch.start()
            self.addCleanup(patch.stop)
        plugins.reset()
        self.addCleanup(plugins.reset)

    def test_a_signed_enterprise_licence_needs_no_key(self):
        """Networks without internet access have a signed licence instead of a key that Polar checks."""
        self.fake.private, self.fake.polar_down = True, True
        self.publish()
        self.enterprise_package(features=("sso",))  # GitHub is in every Enterprise licence, whatever else it names
        self.assertEqual(self.apply_with("signed", REHEARSE_LICENSE="RHL1.x.y"), 0, self.fake.comments[7][-1]["body"])
        self.assertEqual(self.tickets(), 1)

    def test_a_signed_licence_that_ended_says_so(self):
        self.fake.private = True
        self.publish()
        self.enterprise_package(problem="Your Rehearse Enterprise licence ended on 2026-01-31.")
        self.assertEqual(self.apply_with("ended", REHEARSE_LICENSE="RHL1.x.y"), 1)
        self.assertIn("licence ended on 2026-01-31", self.fake.comments[7][-1]["body"])
        self.assertEqual(self.tickets(), 0)

    def test_a_signed_licence_without_the_enterprise_package_says_what_to_do(self):
        self.fake.private = True
        self.publish()
        self.assertEqual(self.apply_with("no-package", REHEARSE_LICENSE="RHL1.x.y", REHEARSE_LICENSE_KEY=""), 1)
        self.assertIn("enterprise-path", self.fake.comments[7][-1]["body"])

    def test_polar_being_down_never_blocks_a_team(self):
        self.fake.private, self.fake.polar_down = True, True
        self.publish()
        c = self.fake.user_comment(7, "alice", "/rehearse apply")
        ev = {"action": "created", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": c,
              "sender": {"login": "alice", "type": "User"}}
        env = self.env(os.path.join(self.tmp, "down"), "issue_comment", ev, REHEARSE_LICENSE_KEY="any-key")
        self.assertEqual(github.run(github.Context(env)), 0)

    def test_approval_policy_from_the_base_branch(self):
        self.fake.files[("main", ".github/rehearse.json")] = json.dumps({"required_approvals_for": {"web": 2}})
        self.publish()
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("needs 2 approvals", self.fake.comments[7][-1]["body"])
        self.assertIn("**Approvals:** 1 of 2 needed: @alice.", self.fake.changeset_comment()["body"])
        self.assertEqual(self.api.writes(), [])
        self.assertEqual(self.comment_event("bob", "/rehearse approve"), 0)
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0)
        self.assertEqual(len([r for r in self.api.writes() if r["path"] == "/tickets"]), 1)

    def test_policies_need_the_team_plan_on_private_repositories(self):
        self.fake.private = True
        self.fake.files[("main", ".github/rehearse.json")] = json.dumps({"required_approvals": 1})
        saved = dict(github.BENEFITS)
        github.BENEFITS["pro"], github.BENEFITS["team"] = "pro-benefit", "team-benefit"
        try:
            self.fake.licences["pro-key"] = {"pro-benefit"}
            self.publish()
            c = self.fake.user_comment(7, "alice", "/rehearse apply")
            ev = {"action": "created", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": c,
                  "sender": {"login": "alice", "type": "User"}}
            env = self.env(os.path.join(self.tmp, "pro"), "issue_comment", ev, REHEARSE_LICENSE_KEY="pro-key")
            self.assertEqual(github.run(github.Context(env)), 1)
            self.assertIn("needs the Team plan", self.fake.comments[7][-1]["body"])
        finally:
            github.BENEFITS.update(saved)

    def test_a_changed_changeset_is_refused(self):
        sid = self.publish()
        work = os.path.join(self.tmp, "tamper")
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, work)
        for k, v in (("user.name", "t"), ("user.email", "t@example.com")):
            git(work, "config", k, v)
        path = os.path.join(work, ".rehearse", sid, "state.json")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        with open(path, "w", newline="\n", encoding="utf-8") as f:
            f.write(text.replace("ada@example.com", "thief@example.com"))
        git(work, "commit", "-q", "-am", "sneaky")
        git(work, "push", "-q", "origin", "feature")
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("no longer matches what this comment shows", self.fake.comments[7][-1]["body"])
        self.assertEqual(self.smtp.messages, [])

    def test_drift_stops_it_and_apply_anyway_overrides(self):
        self.publish()
        work = os.path.join(self.tmp, "person")
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, work)
        for k, v in (("user.name", "t"), ("user.email", "t@example.com")):
            git(work, "config", k, v)
        with open(os.path.join(work, "notes.txt"), "a", encoding="utf-8") as f:
            f.write("a person's line\n")
        git(work, "commit", "-q", "-am", "edit")
        git(work, "push", "-q", "origin", "feature")
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 1)
        self.assertIn("Nothing was applied", self.fake.comments[7][-1]["body"])
        self.assertIn("changed by someone else", self.fake.changeset_comment()["body"])
        self.assertEqual(self.api.writes(), [])
        self.assertEqual(self.comment_event("alice", "/rehearse apply anyway"), 0)
        self.assertEqual(len([r for r in self.api.writes() if r["path"] == "/tickets"]), 1)
        self.assertEqual(self.branch_file("notes.txt"), "line one\nticket http://example.test/t/500\n")

    def test_discard_and_help(self):
        sid = self.publish()
        self.assertEqual(self.comment_event("alice", "/rehearse discard 1"), 0)
        state = json.loads(self.branch_file(".rehearse/%s/state.json" % sid))
        self.assertEqual(sorted(u["n"] for u in state["units"].values() if u["status"] == "discarded"),
                         [1, 2, 3, 4, 5])
        self.assertEqual(self.comment_event("alice", "/rehearse help"), 0)
        self.assertIn("**Rehearse commands**", self.fake.comments[7][-1]["body"])

    @unittest.skipIf(os.name == "nt" or not os.path.exists(os.path.join(ROOT, "action.yml")), "needs bash and the action itself")
    def test_the_action_as_github_runs_it(self):
        """The script in action.yml, with the settings that it hands over."""
        self.publish()
        with open(os.path.join(ROOT, "action.yml"), encoding="utf-8") as f:
            text = f.read()
        inputs = dict(re.findall(r"^  ([\w-]+):\n    description: .*\n    required: false\n    default: (.*)$", text, re.M))
        given = re.findall(r"^        (\w+): \$\{\{ inputs\.([\w-]+) \}\}$", text, re.M)
        self.assertEqual(sorted(i for _, i in given), sorted(inputs))
        code = text.split("      run: |\n")[1]
        for name in os.listdir(os.path.join(ROOT, "rehearse")):
            if name.endswith(".py"):
                with open(os.path.join(ROOT, "rehearse", name), encoding="utf-8") as f:
                    code += f.read()
        settings = {}
        for name, i in given:
            self.assertIn(name, code)  # nobody sets something that nothing reads
            settings[name] = "" if "${{" in inputs[i] else inputs[i].strip('"')
        script = "\n".join(line[8:] for line in text.split("      run: |\n")[1].split("\n"))
        for name in ("platform", "json", "rehearse"):  # what a customer's repository can have at its top
            with open(os.path.join(self.tmp, name + ".py"), "w", encoding="utf-8") as f:
                f.write("raise SystemExit('this is not the one that Rehearse needs')\n")
        c = self.fake.user_comment(7, "alice", "/rehearse apply")
        ws = os.path.join(self.tmp, "action")
        ev = {"action": "created", "issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": c, "sender": {"login": "alice", "type": "User"}}
        env = dict(os.environ, **settings)
        env.update(self.env(ws, "issue_comment", ev, REHEARSE_WORKDIR=ws), ACTION_PATH=ROOT)
        env.pop("PYTHONPATH", None)
        r = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script], cwd=self.tmp, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("### Rehearse: done", self.fake.changeset_comment()["body"])
        self.assertEqual(len(self.smtp.messages), 1)

    def test_init_writes_the_workflow(self):
        out = subprocess.run([sys.executable, "-m", "rehearse", "github", "init"], cwd=self.tmp,
                             env=dict(os.environ, PYTHONPATH=ROOT), capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        with open(os.path.join(self.tmp, ".github", "workflows", "rehearse.yml"), encoding="utf-8") as f:
            wf = f.read()
        self.assertIn("uses: dennisgbay22-rgb/rehearse@v1", wf)
        self.assertIn("issue_comment", wf)


class WorkflowFiles(unittest.TestCase):
    """The workflow in the README, the examples and `rehearse github init` starts for everything that Rehearse reacts to."""

    def workflows(self):
        yield "github init", github.WORKFLOW
        for path in ("README.md", "examples/github/rehearse.yml", ".github/workflows/rehearse.yml"):
            if os.path.exists(os.path.join(ROOT, path)):  # the tests also run beside an installed package
                with open(os.path.join(ROOT, path), encoding="utf-8") as f:
                    yield path, f.read()

    def starts(self, condition, event):
        """GitHub's expression, worked out for one event."""
        def look(path):
            v = {"event": event}
            for k in path.split(".")[1:]:
                v = v.get(k) if isinstance(v, dict) else None
            return v
        python = re.sub(r"github(?:\.\w+)+", lambda m: "look(%r)" % m.group(0), condition).replace("||", " or ").replace("&&", " and ")
        return bool(eval(python, {"look": look, "contains": lambda a, b: b.lower() in (a or "").lower()}))

    def test_the_job_starts_when_it_should(self):
        pr = {"number": 7}
        for name, text in self.workflows():
            condition = re.search(r"^    if: \$\{\{ (.*) \}\}$", text, re.M).group(1)
            for what, event, yes in (
                    ("a command", {"issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": {"body": "/rehearse apply"}}, True),
                    ("a ticked box", {"issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": {"body": "<!-- rehearse:changeset e30= -->"}}, True),
                    ("another comment", {"issue": {"number": 7, "pull_request": {"url": "x"}}, "comment": {"body": "Looks good"}}, False),
                    ("an issue", {"issue": {"number": 8}, "comment": {"body": "/rehearse apply"}}, False),
                    ("a review", {"review": {"state": "approved"}, "pull_request": pr}, True),
                    ("a push, or a merge", {"action": "closed", "pull_request": dict(pr, merged=True)}, True),
                    ("a merge queue, where a skipped job counts as passed", {"action": "checks_requested", "merge_group": {"head_sha": "x"}}, False)):
                self.assertEqual(self.starts(condition, event), yes, (name, what))
            if not name.startswith("."):
                for event in ({"schedule": "7 * * * *"}, {"action": "completed", "workflow_run": {"id": 1}}):
                    self.assertTrue(self.starts(condition, event), name)
            for word in ("issue_comment", "pull_request_review", "group: rehearse-", "queue: max"):
                self.assertIn(word, text.replace('group: "', "group: "), name)
            for permission in ("contents", "pull-requests", "issues", "statuses"):
                self.assertRegex(text, r"\b%s: write" % permission, name)
            if not name.startswith("."):  # this repository has no need for the check or for applying on merge
                self.assertRegex(text, r"pull_request:\s*\{?\s*types: \[opened, reopened, synchronize, closed\]", name)
                self.assertRegex(text, r"(?m)^  merge_group:", name)


if __name__ == "__main__":
    unittest.main()
