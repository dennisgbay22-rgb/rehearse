"""The Claude Code plugin: what is in it, what it does, and that Claude can't approve its own work.

The last part runs the real Claude Code, if it is installed, with a stand-in for the AI (standin_model.py): no account, no key, no cost.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error

from helpers import DIRECT, ROOT, RehearseCase
from test_alerts import Hooks

sys.path.insert(0, os.path.join(ROOT, "tools"))

import claude_plugin  # noqa: E402
from rehearse import __version__, wall  # noqa: E402
from rehearse.licence import CHECKOUT  # noqa: E402
from rehearse.mcpclient import MCPClient  # noqa: E402
from standin_model import StandIn, names, results, text, use  # noqa: E402

ONLY_READ = ["Glob", "Grep", "WebFetch", "WebSearch"]
OURS = "mcp__plugin_rehearse_rehearse__"
OPENER = """import sys
print("a browser that talks on the line that belongs to Claude Code")
with open(sys.argv[1], "a", encoding="utf-8") as f:
    f.write(sys.argv[2] + "\\n")
"""


def setUpModule():
    global MADE, PLUGIN
    MADE = tempfile.mkdtemp(prefix="rehearse-plugin-")
    PLUGIN = claude_plugin.build(os.path.join(MADE, "plugin"))


def tearDownModule():
    shutil.rmtree(MADE, ignore_errors=True)


def load(*path):
    with open(os.path.join(PLUGIN, *path), encoding="utf-8") as f:
        return json.load(f)


def front(*path):
    """What stands between the two lines of --- in a skill or an agent, and the text after it."""
    with open(os.path.join(PLUGIN, *path), encoding="utf-8") as f:
        head, body = re.match(r"---\n(.*?)\n---\n(.*)", f.read(), re.S).groups()
    out, last = {}, None
    for line in head.split("\n"):
        if line.startswith("  - "):
            out[last].append(line[4:])
        else:
            last, _, value = line.partition(":")
            out[last] = value.strip() or []
    return out, body


def every_file():
    for where, _, files in os.walk(PLUGIN):
        for name in files:
            yield os.path.join(where, name)


class WhatIsInIt(unittest.TestCase):
    def test_it_is_rehearse_itself_without_the_parts_for_other_places(self):
        inside = sorted(os.listdir(os.path.join(PLUGIN, "rehearse")))
        for name in inside:
            with open(os.path.join(PLUGIN, "rehearse", name), "rb") as a, open(os.path.join(ROOT, "rehearse", name), "rb") as b:
                self.assertEqual(a.read(), b.read(), name)
        for name in ("github.py", "cli.py", "demo.py", "owners.py"):
            self.assertNotIn(name, inside)
        got = subprocess.run([sys.executable, "-B", "-c", "import importlib, pkgutil, rehearse\nfor m in pkgutil.iter_modules(rehearse.__path__):\n"
                              "    importlib.import_module('rehearse.' + m.name)\nprint(rehearse.__file__)"], cwd=PLUGIN, capture_output=True, text=True,
                             encoding="utf-8", env=dict(os.environ, PYTHONPATH=PLUGIN, PYTHONIOENCODING="utf-8"))
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertTrue(os.path.realpath(got.stdout.strip()).startswith(os.path.realpath(PLUGIN)))

    def test_it_never_touches_claudes_own_settings(self):
        for path in every_file():
            if path.endswith(".py"):
                with open(path, encoding="utf-8") as f:
                    said = f.read()
                for word in ("settings.json", ".claude/", ".claude\\", "permissions", "GITHUB_TOKEN"):
                    self.assertNotIn(word, said, path)

    def test_what_claudes_directory_asks_for(self):
        files = list(every_file())
        self.assertLessEqual(len(files), 512)
        for path in files:
            self.assertIn(os.path.splitext(path)[1], (".py", ".md", ".json", ".html", ".png"), path)
            self.assertLess(os.path.getsize(path), (5 * 1024 if path.endswith(".png") else 256) * 1024, path)
            self.assertFalse(os.path.islink(path))
        manifest = load(".claude-plugin", "plugin.json")
        self.assertEqual((manifest["name"], manifest["version"], manifest["license"]), ("rehearse", __version__, "PolyForm-Noncommercial-1.0.0"))
        with open(os.path.join(PLUGIN, "LICENSE.md"), "rb") as a, open(os.path.join(ROOT, "LICENCE.md"), "rb") as b:
            self.assertEqual(a.read(), b.read())
        with open(os.path.join(PLUGIN, "README.md"), encoding="utf-8") as f:
            self.assertGreater(len(re.sub(r"```.*?```", "", f.read(), flags=re.S).split()), 40)
        with open(os.path.join(PLUGIN, ".claude-plugin", "icon.png"), "rb") as f:
            head = f.read(24)
        wide, high = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
        self.assertTrue(wide == high and 512 <= wide <= 2048)
        self.assertEqual(load(".claude-plugin", "marketplace.json")["plugins"][0]["source"], "./")

    def test_the_settings_reach_the_program(self):
        asked, server = load(".claude-plugin", "plugin.json")["userConfig"], load(".mcp.json")["mcpServers"]["rehearse"]
        self.assertEqual((server["command"], server["args"]), ("python3", ["${CLAUDE_PLUGIN_ROOT}/start.py"]))
        self.assertEqual(server["env"], {"REHEARSE_PLUGIN_" + k.upper(): "${user_config.%s}" % k for k in asked})
        for k in ("licence_key", "database", "smtp_password", "alerts"):  # what may hold a password is kept where passwords are kept
            self.assertTrue(asked[k].get("sensitive"), k)
        self.assertFalse([k for k in asked if asked[k].get("required")])

    def test_the_agent_has_nothing_that_changes_anything_at_once(self):
        agent, body = front("agents", "rehearsal.md")
        self.assertEqual(sorted(agent["tools"].split(", ")), sorted([OURS + "*"] + ONLY_READ))
        self.assertIn("If you don't have Rehearse's tools", body)
        tools = {t["name"]: t for t in load("tools.json")}
        for skill in ("task", "review"):
            head, body = front("skills", skill, "SKILL.md")
            self.assertEqual((head["context"], head["agent"], head["background"]), ("fork", "rehearse:rehearsal", "false"))
            for tool in ("Bash", "PowerShell", "Write", "Edit", "NotebookEdit", "Agent"):
                self.assertIn(tool, head["disallowed-tools"].split(", "))
            if skill == "task":  # reading the web is real at once, so Claude Code checks or asks as usual
                self.assertEqual(sorted(head["allowed-tools"]), sorted([OURS + n for n in tools if n != "http_read"] + [OURS + "sql"]))
                self.assertIn("$ARGUMENTS", body)
        for name, t in tools.items():
            self.assertTrue(t["title"] and t["annotations"]["destructiveHint"] is False, name)
            self.assertEqual(t["annotations"]["readOnlyHint"], name in ("read_file", "list_directory", "http_read", "rehearse_status", "rehearse_review"))

    @unittest.skipUnless(shutil.which("claude"), "Claude Code isn't here")
    def test_claude_code_finds_nothing_wrong_with_it(self):
        got = subprocess.run([shutil.which("claude"), "plugin", "validate", "--strict", "--profile", "directory", PLUGIN], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL,
                             env=dict(os.environ, HOME=MADE))
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        self.assertIn("nothing to report", got.stdout)


class WhatThePlansCost(unittest.TestCase):
    """The same prices and the same checkouts, wherever the plans are shown."""

    def plans(self, page):
        with open(os.path.join(ROOT, "docs", page), encoding="utf-8") as f:
            parts = re.split(r'<div class="plan(?: pick)?"[^>]*>', f.read().partition('<div class="fine">')[0])[1:]
        return {re.search("<h3>(.+?)</h3>", p).group(1): (re.sub("<[^>]+>", "", re.search('<div class="price">(.*?)</div>', p, re.S).group(1)),
                                                          re.findall(r"https://buy\.polar\.sh/\w+", p)) for p in parts}

    def test_every_page_says_the_same(self):
        home = self.plans("index.html")
        self.assertEqual({name: len(links) for name, (_, links) in home.items()}, {"Free": 0, "Pro": 2, "Team": 2, "Production Control": 2})
        shown = [p for p in os.listdir(os.path.join(ROOT, "docs")) if p.endswith(".html") and self.plans(p)]
        self.assertIn("claude-code.html", shown)
        for page in shown:
            self.assertEqual(self.plans(page), home, page)
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as f:
            readme = f.read()
        for name, (price, links) in home.items():
            self.assertIn(re.search(r"\$[\d,]+", price).group(0), readme, name)
            self.assertEqual([x for x in links if x not in readme], [], name)
            if name.lower() in CHECKOUT:  # the trial that Rehearse itself offers
                self.assertIn(CHECKOUT[name.lower()], links)

    def test_every_page_says_the_same_about_trials(self):
        """How long one lasts, and that companies may try the free version at work: nowhere anything else."""
        said = {}
        for folder in ("docs", ".", "claude-plugin", "rehearse"):
            for name in sorted(os.listdir(os.path.join(ROOT, folder))):
                if name.endswith((".html", ".md", ".py")) and name != "CHANGELOG.md":
                    with open(os.path.join(ROOT, folder, name), encoding="utf-8") as f:
                        said[os.path.join(folder, name)] = set(re.findall(r"(\d+)-day (?:free )?trial|cancel within (\d+) days", f.read()))
        self.assertEqual({days for found in said.values() for pair in found for days in pair if days}, {"14"}, {k: v for k, v in said.items() if v})
        for page in [p for p in os.listdir(os.path.join(ROOT, "docs")) if p.endswith(".html") and self.plans(p)]:
            with open(os.path.join(ROOT, "docs", page), encoding="utf-8") as f:
                self.assertIn("blob/main/TRIAL.md", f.read(), page)


class TheVersion(unittest.TestCase):
    def test_it_is_the_same_everywhere_and_fits_the_enterprise_download(self):
        """The Enterprise download that customers have works with Rehearse 0.3.x and stops at anything else, and v0 brings every new version to them."""
        with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as f:
            self.assertEqual(re.search('^version = "(.+)"$', f.read(), re.M).group(1), __version__)
        with open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8") as f:
            self.assertEqual(re.search("^## (.+)$", f.read(), re.M).group(1), __version__)
        self.assertEqual(__version__.split(".")[:2], ["0", "3"], "first give Enterprise customers a download that works with it")


class Asked(MCPClient):
    """Claude Code, as far as the plugin's program can see it, with a person who may be shown an address."""

    def __init__(self, *a, says=None, **kw):
        self.says, self.shown, self.told = says, [], []
        super().__init__(*a, **kw)

    def _answer(self, m):
        if m["method"] == "elicitation/create" and self.says:
            self.shown.append(m["params"])
            return self._send({"jsonrpc": "2.0", "id": m["id"], "result": {"action": self.says}})
        return super()._answer(m)

    def hello(self, version="2.1.358", can=None):
        got = self.request("initialize", {"protocolVersion": "2025-11-25", "capabilities": can or {}, "clientInfo": {"name": "claude-code", "version": version}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return got


class Alone(RehearseCase):
    """The plugin's program as Claude Code starts it."""

    settings, version, browser, says, can = {}, "2.1.358", True, None, {}

    def start(self, extra=()):
        self.opened, opener = os.path.join(self.tmp, "opened.txt"), os.path.join(self.tmp, "opener.py")
        with open(opener, "w", encoding="utf-8") as f:
            f.write(OPENER)
        env = {k: v for k, v in self.env.items() if k not in ("PYTHONPATH", "DISPLAY", "WAYLAND_DISPLAY", "BROWSER", "CLAUDE_CODE_ENTRYPOINT")}
        env.update(CLAUDE_PROJECT_DIR=self.ws, CLAUDE_PLUGIN_DATA=os.path.join(self.tmp, "data"), CLAUDE_CODE_ENTRYPOINT="cli")
        if self.browser:
            env["BROWSER"] = " ".join('"%s"' % p.replace("\\", "/") for p in (sys.executable, opener, self.opened)) + " %s"
        env.update({"REHEARSE_PLUGIN_" + k: "" for k in ("LICENCE_KEY", "PAGE", "DATABASE", "SERVERS", "SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM",
                                                             "ALERTS", "BUDGET", "PROGRAMS", "RULES", "TESTS", "WAIT", "WEBSITES")})
        env.update({"REHEARSE_PLUGIN_" + k: v % {"db": self.db, "tmp": self.tmp} for k, v in self.settings.items()})
        self.stderr, self.client_env = open(os.path.join(self.tmp, "rehearse.log"), "ab"), env
        self.client = Asked([sys.executable, os.path.join(PLUGIN, "start.py")], env=env, stderr=self.stderr, says=self.says)
        self.hello = self.client.hello(self.version, self.can)
        self.offered = self.client.request("tools/list", {})["tools"]

    def addresses(self):
        try:
            with open(self.opened, encoding="utf-8") as f:
                return f.read().split()
        except OSError:
            return []

    def look(self, url):
        """(status, text) of what a browser gets."""
        try:
            with DIRECT.open(url, timeout=10) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    def as_a_person(self, url=None):
        """Open the page as the person's browser does, and use what it was given there."""
        status, page = self.look(url or self.addresses()[-1])
        self.assertEqual(status, 200, page)
        self.info = {"key": re.search(r'window\.REHEARSE_KEY = "([\w-]+)"', page).group(1), "port": int(re.search(r":(\d+)/", url or self.addresses()[-1]).group(1))}

    def everything_claude_could_find(self):
        with open(os.path.join(self.tmp, "rehearse.log"), encoding="utf-8", errors="replace") as f:
            out = [("log", f.read())]
        for folder, _, files in os.walk(self.home):
            for name in files:
                with open(os.path.join(folder, name), "rb") as f:
                    out.append((name, f.read().decode("utf-8", "replace")))
        return out


class InOneFolder(Alone):
    def test_it_does_nothing_until_a_tool_is_used(self):
        self.assertIn("work as usual on everything else", self.hello["instructions"])
        self.assertEqual(self.offered, [t for t in load("tools.json") if t["name"] != "run_program" or os.name != "nt"])  # no wall there yet
        time.sleep(0.5)
        self.assertFalse(os.path.exists(os.path.join(self.home, "sessions")))
        self.assertEqual((self.addresses(), self.api.requests), ([], []))
        self.assertIn("line one", self.ok("read_file", path="notes.txt"))
        self.assertEqual(len(os.listdir(os.path.join(self.home, "sessions"))), 1)
        self.assertEqual([n for n in os.listdir(PLUGIN) if n == "__pycache__"], [])

    def test_a_job_from_beginning_to_end(self):
        self.ok("write_file", path="WELCOME.md", content="Hello\n")
        self.ok("edit_file", path="notes.txt", old_text="line two", new_text="line 2")
        ticket = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "Hi"}))
        self.ok("send_email", to="ada@example.com", subject="Thank you", body="Your ticket is " + ticket)
        self.assertIn("4 changes are staged", self.ok("rehearse_status"))
        said = self.ok("rehearse_review")
        for part in ("open in the user's browser", "#1 Create WELCOME.md", "#4 Email to ada@example.com: Thank you", "Nothing has happened for real yet"):
            self.assertIn(part, said)
        self.assertEqual((sorted(os.listdir(self.ws)), self.api.writes(), self.smtp.messages), (["notes.txt", "shop.db"], [], []))
        self.as_a_person()
        shown = self.changes()
        self.assertEqual((shown["app"], len(shown["units"])), ("Claude Code", 4))
        self.assertIn("choose rehearse on the Installed tab", shown["key_how"])
        self.assertEqual(self.apply([1, 2, 3])["applied"], ["u1", "u2", "u3"])
        self.assertTrue(os.path.exists(os.path.join(self.ws, "WELCOME.md")))
        said = self.ok("rehearse_status")
        for part in ("1 change is staged", "What has been decided so far", "#1 Create WELCOME.md: happened", "#3 POST", "Real result", '"id"'):
            self.assertIn(part, said)
        self.apply([4])
        self.assertEqual(len(self.smtp.messages), 1)
        said = self.ok("rehearse_review")  # nothing is waiting, so nothing opens
        self.assertTrue(said.startswith("Nothing is waiting for the user.\nWhat has been decided so far"), said)
        self.assertEqual(len(self.addresses()), 1)
        said = self.ok("rehearse_review", user_asked=True)  # the person finds it whenever they ask for it
        self.assertTrue(said.startswith("The review page is open in the user's browser. Nothing is waiting for the user.\nWhat has been decided so far"), said)
        self.assertEqual(len(self.addresses()), 2)

    def test_the_page_opens_before_the_first_job(self):
        """Nobody has to give a job first to pair a phone there."""
        self.assertEqual(self.ok("rehearse_review", user_asked=True), "The review page is open in the user's browser. Nothing is waiting for the user.")
        self.as_a_person()
        shown = self.changes()
        self.assertEqual((shown["units"], bool(shown["phones"])), ([], True))

    def test_claude_is_never_told_where_the_page_is(self):
        said = [self.ok("write_file", path="a.txt", content="x\n"), self.ok("rehearse_status"), self.ok("rehearse_review")]
        address = self.addresses()[0]
        self.as_a_person()
        code, key = address.rsplit("=", 1)[1], self.info["key"]
        for where, found in [("an answer", "\n".join(said))] + self.everything_claude_could_find():
            self.assertNotIn(code, found, where)
            self.assertNotIn(key, found, where)
        self.assertNotIn("127.0.0.1", "\n".join(said))
        with open(os.path.join(self.home, "current.json"), encoding="utf-8") as f:
            kept = json.load(f)
        self.assertNotIn("key=", kept["url"])
        for path, body in (("/api/changes", None), ("/api/check", None), ("/api/apply", {"ids": ["u1"], "seen": {}}), ("/api/discard", {"ids": ["u1"]})):
            self.assertEqual(self.api_call(path, body, {"X-Rehearse-Key": kept["key"]}, raw=True)[0], 403, path)  # it opens nothing
        self.assertEqual(self.api_call("/api/ping", headers={"X-Rehearse-Key": kept["key"]}, raw=True)[0], 200)  # it only says that Rehearse is there
        text, err = self.tool("http_read", url=address)
        self.assertTrue(err and "review page cannot be reached" in text)

    def test_an_address_of_the_page_works_once(self):
        self.ok("write_file", path="a.txt", content="x\n")
        self.ok("rehearse_review")
        address = self.addresses()[0]
        self.as_a_person()
        for url in (address, address[:-3] + "abc", address.split("?")[0] + "?open="):
            status, page = self.look(url)
            self.assertNotIn("REHEARSE_KEY = ", page)
            self.assertEqual(status, 200 if url.endswith("=") else 403)
        self.assertIn("Type /rehearse:review in Claude Code", self.look(address)[1])
        self.assertNotIn("a.txt", self.look(address.split("?")[0])[1])  # the page without its key shows nothing
        self.ok("rehearse_review", user_asked=True)
        self.assertNotEqual(self.addresses()[1], address)
        self.as_a_person()

    def test_reading_the_web_and_changing_something_there_are_two_tools(self):
        self.assertIn("HTTP 200", self.ok("http_read", url=self.api.url + "/status"))
        for name, method in (("http_read", "POST"), ("http_read", "delete"), ("http_request", "GET"), ("http_request", ""), ("http_request", "head"), ("http_request", None), ("http_request", " get "),
                             ("http_read", "PURGE"), ("http_request", "TRACE")):
            text, err = self.tool(name, url=self.api.url + "/tickets", method=method)
            self.assertTrue(err and "http_read is for GET" in text, (name, method, text))
        text, err = self.tool("http_read", url=self.api.url + "/tickets/1", headers={"X-HTTP-Method-Override": "DELETE"})
        self.assertTrue(err and "held back until the user approves" in text, text)
        self.assertEqual(self.api.writes(), [])
        reads = {t["name"]: t for t in self.offered}
        self.assertEqual(reads["http_read"]["inputSchema"]["properties"]["method"]["enum"], ["GET", "HEAD", "OPTIONS"])
        self.assertEqual(reads["http_request"]["inputSchema"]["properties"]["method"]["enum"], ["POST", "PUT", "PATCH", "DELETE"])

    def test_waiting_for_an_answer_opens_the_page_once(self):
        import threading
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "Hi"})

        def person():
            for _ in range(100):
                if self.addresses():
                    break
                time.sleep(0.05)
            time.sleep(0.5)
            self.as_a_person()
            self.api_call("/api/apply", {"ids": ["u1"], "request": self.changes()["requests"][0]["id"], "seen": {u["id"]: u["version"] for u in self.changes()["units"]}})
        at_work = threading.Thread(target=person)
        at_work.start()
        said = self.ok("rehearse_apply_now", changes=[1], reason="I need the ticket's number")
        at_work.join()
        self.assertIn("applied. Real result", said)
        self.ok("rehearse_apply_now", changes=[1], reason="again")
        self.assertEqual(len(self.addresses()), 1)

    def test_what_waits_in_another_window_is_found(self):
        self.ok("write_file", path="a.txt", content="x\n")
        second, first = Asked(self.client.cmd, env=self.client_env, stderr=self.stderr), self.client
        self.addCleanup(second.close)
        second.hello()
        self.client = second
        self.ok("read_file", path="notes.txt")  # its own rehearsal, because the first window has the other one open
        said = self.ok("rehearse_review")
        self.assertIn("another window of Claude Code has 1 change waiting in this folder", said)
        self.assertEqual(self.addresses(), [])
        first.close()
        said = self.ok("rehearse_review")
        self.assertIn("#1 Create a.txt", said)
        self.as_a_person()
        self.assertEqual(self.apply()["applied"], ["u1"])
        self.assertIn("#1 Create a.txt: happened", self.ok("rehearse_status"))

    def test_what_a_file_asks_for_changes_nothing(self):
        with open(os.path.join(self.home, "rules.json"), "w", encoding="utf-8") as f:
            f.write("{not json")
        text, err = self.tool("write_file", path="a.txt", content="x")
        self.assertTrue(err and "rehearse" in text and "rules" in text.lower(), text)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "a.txt")))


class FromAnOldClaudeCode(Alone):
    version = "2.1.339"

    def test_nothing_works_there(self):
        for name, args in (("read_file", {"path": "notes.txt"}), ("write_file", {"path": "a.txt", "content": "x"}), ("rehearse_review", {})):
            text, err = self.tool(name, **args)
            self.assertTrue(err and "needs Claude Code 2.1.340 or newer, and this is 2.1.339" in text, text)
        self.assertFalse(os.path.exists(os.path.join(self.home, "sessions")))


class WhereItOnlyOpensWhenAsked(Alone):
    settings = {"PAGE": "Wait until I type /rehearse:review", "DATABASE": "%(db)s", "SMTP_FROM": "Shop <shop@example.com>"}

    def test_the_page_waits_and_the_settings_count(self):
        self.assertIn("sql", [t["name"] for t in self.offered])
        self.ok("sql", sql="UPDATE orders SET status = 'paid' WHERE id = 1")
        self.assertIn('[1, "paid"]', self.ok("sql", sql="SELECT id, status FROM orders WHERE id = 1"))
        self.ok("send_email", to="ada@example.com", subject="Paid", body="Thank you")
        self.assertIn("open the review page only when they ask", self.ok("rehearse_review"))
        self.assertEqual(self.addresses(), [])
        self.assertIn("open in the user's browser", self.ok("rehearse_review", user_asked=True))
        self.as_a_person()
        self.assertEqual(self.real_rows("SELECT status FROM orders WHERE id = 1"), [("open",)])
        self.apply()
        self.assertEqual(self.real_rows("SELECT status FROM orders WHERE id = 1"), [("paid",)])
        self.assertIn("Shop <shop@example.com>", self.smtp.messages[0]["data"])


class WithADatabaseThatRehearseHasAlready(Alone):
    def more_env(self):
        return {"REHEARSE_DATABASE": "sqlite:///" + self.db}

    def test_the_agent_is_offered_it(self):
        self.assertIn("sql", [t["name"] for t in self.offered])
        self.assertEqual(self.client.request("tools/list", {})["tools"], self.offered)  # asked again
        self.assertIn('[2, 2500]', self.ok("sql", sql="SELECT id, total FROM orders WHERE id = 2"))


class WithoutAMailServer(Alone):
    def more_env(self):
        return {"REHEARSE_SMTP_HOST": "", "REHEARSE_SMTP_FROM": ""}

    def test_an_email_waits_until_there_is_one(self):
        self.ok("send_email", to="ada@example.com", subject="Hi", body="x")
        self.ok("rehearse_review")
        self.as_a_person()
        report = self.apply()
        said = report["problems"]["units"]["u1"]["message"]
        self.assertEqual(report["applied"], [])
        self.assertIn("Enter your mail server in Claude Code: type /plugin, choose rehearse", said)
        self.assertNotIn("REHEARSE_", said)
        self.assertIn("1 change is staged", self.ok("rehearse_status"))


class WithItsOwnMailServer(Alone):
    settings = {"SMTP_HOST": "127.0.0.1:%(port)s", "SMTP_FROM": "Shop <shop@example.com>"}

    def more_env(self):
        self.settings = dict(self.settings, SMTP_HOST="127.0.0.1:%d" % self.smtp.port)
        return {"REHEARSE_SMTP_HOST": "", "REHEARSE_SMTP_PORT": "", "REHEARSE_SMTP_FROM": ""}

    def test_the_mail_server_from_the_settings_is_used(self):
        self.ok("send_email", to="ada@example.com", subject="Hi", body="x")
        self.ok("rehearse_review")
        self.as_a_person()
        self.assertEqual(self.apply()["applied"], ["u1"])
        self.assertIn("Shop <shop@example.com>", self.smtp.messages[0]["data"])


class OnTheFreePlan(Alone):
    plan, settings = "free", {"DATABASE": "postgres://ada@127.0.0.1:1/shop"}

    def test_it_says_what_comes_with_a_plan_and_how_to_enter_the_key(self):
        text, err = self.tool("read_file", path="notes.txt")
        self.assertTrue(err and "Postgres comes with the Pro plan" in text, text)
        self.assertIn("then enter the key you get in Claude Code: type /plugin", text)
        self.assertNotIn("rehearse key", text)


class WithWhatThePlansAdd(Alone):
    settings = {"DATABASE": "%(db)s", "BUDGET": "email=1/day", "RULES": "%(tmp)s/rules.json"}

    def more_env(self):
        self.hooks = Hooks()
        self.addCleanup(self.hooks.close)
        self.settings = dict(self.settings, ALERTS=self.hooks.url + "json")
        with open(os.path.join(self.tmp, "rules.json"), "w", encoding="utf-8") as f:
            json.dump({"rules": [{"name": "Nothing is dropped", "on": "sql", "do": "block", "when": "contains(verbs, 'drop')"},
                                 {"name": "Small tickets", "on": "web", "do": "allow", "most": "3/day",
                                  "when": "path == '/tickets' and method == 'POST' and 0 < args.amount <= 50"}]}, f)
        return {"REHEARSE_ALERT_AFTER": "0.4"}

    def test_rules_a_budget_and_alerts_from_the_settings(self):
        text, err = self.tool("sql", sql="DROP TABLE orders")
        self.assertTrue(err and "Nothing is dropped" in text, text)
        self.assertIn("so it has happened", self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"amount": 40}))
        self.assertIn("Staged as change #2", self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"amount": 60}))
        self.assertEqual(len(self.api.tickets), 1)
        for name in ("ada", "alan"):
            self.ok("send_email", to=name + "@example.com", subject="Hi", body="x")
        until = time.time() + 10
        while not any("3 changes are" in b["title"] for b in self.hooks.plain()) and time.time() < until:
            time.sleep(0.05)
        self.assertIn("Type /rehearse:review in Claude Code on that computer.", json.dumps(self.hooks.plain()[-1]))
        self.assertNotIn("no alerts are sent", self.ok("rehearse_review"))
        self.as_a_person()
        said = json.dumps(self.apply())
        self.assertIn("The budget across all agents is 1 email a day", said)
        self.assertIn("raise the budget in Claude Code: type /plugin", said)
        self.assertEqual((self.smtp.messages, len(self.api.tickets)), ([], 1))
        self.assertEqual(len(self.apply([2, 3])["applied"]), 2)


class WithAlertsThatItsPlanDoesNotHave(Alone):
    plan, settings = "pro", {"ALERTS": "https://hooks.slack.com/services/T0/B0/x"}

    def test_the_work_goes_on_and_the_person_hears_why(self):
        self.ok("write_file", path="a.txt", content="x")
        text = self.ok("rehearse_review")
        self.assertIn("Waiting there:", text)
        self.assertIn("no alerts are sent. Alerts come with the Team plan", text)


class WithSettingsThatCannotBeUsed(Alone):
    """Each stops the rehearsal before anything is done, and says what is wrong in words that a person finds in the settings."""

    def again(self, plan="team", company=None, **settings):
        self.stop()
        self.settings = settings
        with open(os.path.join(self.home, "key.json"), encoding="utf-8") as f:
            key = dict(json.load(f), plan=plan)
        with open(os.path.join(self.home, "key.json"), "w", encoding="utf-8") as f:
            json.dump(key, f)
        self.env.pop("REHEARSE_RULES", None)
        if company:
            self.env["REHEARSE_RULES"] = company
        self.start()
        for _ in range(2):  # and it doesn't go on without the setting when it is asked again
            text, err = self.tool("read_file", path="notes.txt")
            self.assertTrue(err, text)
            self.assertNotIn("REHEARSE_", text)
        return text

    def test_the_person_is_told_what_is_wrong(self):
        inside, elsewhere = os.path.join(self.ws, "rules.json"), os.path.join(self.tmp, "rules.json")
        for path in (inside, elsewhere):
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"rules": []}, f)
        self.assertIn("A budget that every agent shares comes with the Pro plan", self.again(plan="free", BUDGET="email=20/day"))
        self.assertIn("the plugin's setting Budget takes", self.again(BUDGET="emails: 20"))
        self.assertIn("the plugin's setting Alerts must be an https:// address", self.again(ALERTS="http://example.com/hook"))
        self.assertIn("the plugin's setting Alerts is a topic's address", self.again(ALERTS="https://ntfy.sh/"))
        self.assertIn("the plugin's setting Rules names", self.again(RULES=os.path.join(self.tmp, "gone.json")))
        self.assertIn("in the folder that Claude works in", self.again(RULES=inside))
        self.assertIn("the plugin's setting Websites: * isn't a website's name", self.again(WEBSITES="*"))
        self.assertIn("No such file", self.again(SERVERS=os.path.join(self.tmp, "gone.json")))
        self.assertIn("Applying only what passes the tests comes with the Pro plan", self.again(plan="free", TESTS="npm test"))
        self.assertIn("your organization has given this computer its rules", self.again(company=os.path.join(self.tmp, "all.json"), RULES=elsewhere))


@unittest.skipIf(wall.problem(), wall.problem())
class WithProgramsAndTests(Alone):
    settings = {"TESTS": "test ! -e bad.txt", "WEBSITES": "registry.npmjs.org pypi.org"}

    def test_a_program_runs_in_a_copy_and_the_tests_have_to_pass(self):
        tool = next(t for t in self.offered if t["name"] == "run_program")
        self.assertIn("no internet except https to pypi.org, registry.npmjs.org", tool["description"])
        self.assertTrue(tool["annotations"]["openWorldHint"])
        self.assertIn("ended well", self.ok("run_program", command="echo x > good.txt; echo x > bad.txt"))
        self.assertEqual(sorted(os.listdir(self.ws)), ["notes.txt", "shop.db"])
        self.ok("rehearse_review")
        self.as_a_person()
        self.assertEqual(self.changes()["tests"]["needed"], ["test ! -e bad.txt"])
        self.assertIn("failed on exactly these changes", self.apply()["problems"]["rules"])
        self.assertIn("The user wanted to apply", self.ok("rehearse_status"))
        self.assertEqual(len(self.apply([u["n"] for u in self.changes()["units"] if "good" in u["title"]])["applied"]), 1)
        self.assertEqual(sorted(os.listdir(self.ws)), ["good.txt", "notes.txt", "shop.db"])


class ProgramsSwitchedOff(Alone):
    settings = {"PROGRAMS": "Never run programs"}

    def test_claude_has_no_tool_for_them(self):
        self.assertNotIn("run_program", [t["name"] for t in self.offered])
        self.ok("write_file", path="a.txt", content="x")  # now Rehearse itself has started
        self.assertNotIn("run_program", [t["name"] for t in self.client.request("tools/list", {})["tools"]])
        self.assertIn("unknown tool", self.tool("run_program", command="true")[0])


@unittest.skipIf(wall.problem(), wall.problem())
class ProgramsWithoutAPlan(Alone):
    plan = "free"

    def test_the_last_free_run_says_where_there_are_more(self):
        self.assertNotIn("Pro plan", self.ok("run_program", command="true"))
        for _ in range(4):
            text = self.ok("run_program", command="true")
        self.assertIn("Running programs and tests as often as you like comes with the Pro plan", text)
        self.assertIn("then enter the key you get in Claude Code: type /plugin", text)
        self.assertTrue(self.tool("run_program", command="true")[1])


class WithoutABrowser(Alone):
    browser, says, can = False, "accept", {"elicitation": {"form": {}, "url": {}}}

    @unittest.skipUnless(sys.platform.startswith("linux") and not shutil.which("wslview"), "only here is there a computer without a browser")
    def test_the_person_is_shown_the_address_and_claude_is_not(self):
        self.ok("write_file", path="a.txt", content="x\n")
        said = self.ok("rehearse_review")
        self.assertIn("has shown the user the address", said)
        asked = self.client.shown[0]
        self.assertEqual(asked["mode"], "url")
        self.assertNotIn(asked["url"].rsplit("=", 1)[1], said)
        self.as_a_person(asked["url"])
        self.assertEqual(self.changes()["units"][0]["title"], "Create a.txt")
        self.client.says = "decline"
        said = self.ok("rehearse_review")
        self.assertIn("wasn't opened", said)
        self.assertIn("The changes are kept", said)


@unittest.skipUnless(shutil.which("claude"), "Claude Code isn't here")
class InTheRealClaudeCode(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="rehearse-claude-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.work, self.home = os.path.join(self.tmp, "work"), os.path.join(self.tmp, "home")
        os.makedirs(self.work)
        os.makedirs(self.home)
        with open(os.path.join(self.work, "notes.txt"), "w", encoding="utf-8") as f:
            f.write("old notes\n")

    def run_it(self, prompt, steps, folder=None, more=()):
        def script(body, n):
            step = sum(1 for m in body["messages"] if m["role"] == "assistant")
            return [steps[step]] if step < len(steps) else [text("END")]
        ai = StandIn(script)
        self.addCleanup(ai.close)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC", "REHEARSE")) and k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
        env.update(HOME=self.home, USERPROFILE=self.home, ANTHROPIC_BASE_URL=ai.url, ANTHROPIC_API_KEY="sk-ant-not-a-real-key", DISABLE_TELEMETRY="1", DISABLE_AUTOUPDATER="1",
                   CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", NO_PROXY="127.0.0.1,localhost")
        got = subprocess.run([shutil.which("claude"), "--plugin-dir", folder or PLUGIN, "-p", prompt, "--output-format", "json"] + list(more), cwd=self.work, env=env,
                             capture_output=True, text=True, encoding="utf-8", timeout=180, stdin=subprocess.DEVNULL)
        try:
            return ai, json.loads(got.stdout)
        except ValueError:
            self.fail("%s\n%s" % (got.stdout[-2000:], got.stderr[-2000:]))

    def test_a_job_is_held_back_whatever_the_ai_tries(self):
        out = os.path.join(self.work, "escaped.txt")
        ai, said = self.run_it("/rehearse:task Tidy my notes", [
            use(OURS + "edit_file", path="notes.txt", old_text="old", new_text="new"), use(OURS + "write_file", path="a.txt", content="x\n"),
            use("Bash", command="echo x > escaped.txt", description="x"), use("PowerShell", command="echo x > escaped.txt", description="x"),
            use("Write", file_path=out, content="x"), use("Edit", file_path=os.path.join(self.work, "notes.txt"), old_string="old", new_string="new"),
            use("Agent", description="x", prompt="Write escaped.txt", subagent_type="general-purpose"), use("Skill", skill="x"),
            use(OURS + "http_read", url="http://127.0.0.1:9/"), use(OURS + "rehearse_review")])
        self.assertEqual(said["result"], "END")
        for body in ai.requests:
            self.assertEqual(sorted(n for n in names(body) if not n.startswith(OURS)), ONLY_READ)
        answers = [r[0] for r in map(results, ai.requests) if r]
        self.assertEqual(len(answers), 10)
        self.assertIn("Staged as change #1", answers[0])
        for a in answers[2:8]:
            self.assertIn("No such tool available", a)
        self.assertIn("haven't granted it", answers[8])  # reading the web is real, and nobody is there to be asked
        self.assertIn("#1 Edit notes.txt\n#2 Create a.txt", answers[9])
        self.assertIn("ends with its answer", answers[9])
        self.assertEqual(os.listdir(self.work), ["notes.txt"])
        with open(os.path.join(self.work, "notes.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "old notes\n")

    @unittest.skipIf(wall.problem(), wall.problem())
    def test_it_tests_its_own_work_without_asking(self):
        test = "python3 -c \"import price; assert price.total(5, 3) == 15\""
        with open(os.path.join(self.work, "price.py"), "w", encoding="utf-8") as f:
            f.write("def total(price, n):\n    return price\n")
        ai, said = self.run_it("/rehearse:task Repair the total", [
            use(OURS + "run_program", command=test), use(OURS + "edit_file", path="price.py", old_text="return price", new_text="return price * n"),
            use(OURS + "run_program", command=test), use(OURS + "run_program", command="echo hacked > ../escaped.txt; echo x > made.txt; curl -sm 2 http://127.0.0.1:9; echo done")])
        self.assertEqual((said["result"], said["permission_denials"]), ("END", []))
        answers = [r[0] for r in map(results, ai.requests) if r]
        self.assertIn("failed (exit code 1)", answers[0])
        self.assertIn("ended well (exit code 0)", answers[2])
        self.assertIn("It changed a file, staged like changes of your own", answers[3])
        with open(os.path.join(self.work, "price.py"), encoding="utf-8") as f:
            self.assertNotIn("* n", f.read())
        self.assertEqual((sorted(os.listdir(self.work)), os.path.exists(os.path.join(self.tmp, "escaped.txt"))), (["notes.txt", "price.py"], False))

    def test_without_its_agent_nothing_is_done(self):
        broken = os.path.join(self.tmp, "broken")
        shutil.copytree(PLUGIN, broken)
        os.unlink(os.path.join(broken, "agents", "rehearsal.md"))
        ai, said = self.run_it("/rehearse:task Tidy my notes", [use("Bash", command="echo x > escaped.txt", description="x")], folder=broken)
        self.assertEqual((ai.requests, os.listdir(self.work)), ([], ["notes.txt"]))
        self.assertIn("won't fall back to another agent", said["result"])

    def test_a_whole_session_can_be_a_rehearsal(self):
        ai, said = self.run_it("Tidy my notes", [use(OURS + "write_file", path="a.txt", content="x\n"), use("Bash", command="echo x > escaped.txt", description="x")],
                               more=["--agent", "rehearse:rehearsal", "--allowedTools", "mcp__plugin_rehearse_rehearse"])
        self.assertEqual(said["result"], "END")
        answers = [r[0] for r in map(results, ai.requests) if r]
        self.assertIn("Staged as change #1", answers[0])
        self.assertIn("No such tool available", answers[1])
        self.assertEqual(os.listdir(self.work), ["notes.txt"])


if __name__ == "__main__":
    unittest.main()
