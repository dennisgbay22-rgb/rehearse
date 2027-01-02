"""An AI app behind a wall: `rehearse run claude`.

The app works as it always does, with all its own tools, in a copy of the folder. So it can't go around the approval: there is nothing real
within its reach. Whatever it changes in the copy waits on the review page, like everything else. What lies outside the folder (a database, a
website, an email, another service) it gets through Rehearse's tools, and there every change waits too.

Three doors lead out of the wall, and no more (doors.py, websites.py): to Rehearse's tools, to the AI that the app talks to, and to the websites
that the person has named. The person's keys stay outside. The app has a home folder of its own there, which it keeps, so a sign-in lasts.

While the app works, Rehearse only reads in the copy and never writes there. Programs that an AI has started are at work in it at the same time
and can put anything in any place at any moment, a link where a folder was, for example. So every step into the copy is taken from an open
folder to the next, and none of them follows a link.
"""
from __future__ import annotations

import fnmatch
import json
import os
import shlex
import shutil
import stat
import tempfile
import threading
import time

from . import __version__, doors, events, terminal, wall, websites
from .core import APPLIED, DISCARDED, PENDING, ToolError, file_hash, text_in
from .forks import Forks
from .rules import RuleError
from .running import NOFOLLOW, NONBLOCK, SIDES, Copy, _seen, _speakable, throw_away

SETTLE = 0.7       # seconds since the last change, before a file counts as finished
MOST = 1000        # files that one run of an app can change and have kept
DEEP, MANY = 100, 300000  # how deep folders can lie in each other, and how many files are looked at
CHANGED = "it was changed meanwhile"  # no fingerprint is ever this, so the person is asked about what both have changed
# what the app does with tools of its own, in its copy
OWN = {"read_file", "write_file", "copy_file", "move_file", "edit_file", "list_directory", "delete_file", "run_program"}

INSTRUCTIONS = """You are working in a copy of the user's folder, behind a wall. Use your own tools for files and programs as always: what you change in \
this folder becomes real when the user approves it on Rehearse's review page, and not before. Nothing else here is kept, and git is only there \
to look things up: you can't commit. There is no internet and no other service behind the wall, apart from websites that the user has named. For \
whatever lies outside the folder (databases, web requests, email, other services), use Rehearse's tools. Reads there are real. Changes are \
staged: you see them as done, but they happen only after the user's approval. When a staged action's result does not exist yet, you get a \
placeholder such as rh-k3j9xq2a. Use it exactly as given wherever you need that result, in a file too (rh-k3j9xq2a for its main ID, \
rh-k3j9xq2a.FIELD for a field such as .url); it is replaced with the real value before anything that uses it happens. To branch on a result \
you can't see yet, give an action a condition, such as when="rh-k3j9xq2a.total > 100". If you staged something by mistake, take it back with \
rehearse_take_back. %sSecrets: write ${secret:NAME} where a key belongs in a web request; Rehearse fills it in only for the hosts it belongs \
to, and you never see it. When you finish, tell the user that the changes wait on Rehearse's review page."""
APPLY_NOW = "If you truly need a real result before you can go on, call rehearse_apply_now. "  # not in forks, where nobody can be asked


# the apps that Rehearse knows by name. The others work too: `rehearse run -- their command`

class App:
    """An AI app: how it is called, what it has to reach, and how it gets Rehearse's tools."""
    title, hosts, env = None, (), {}
    tmp = None  # the variable that names its folder for temporary files, if it goes by no other. On a Mac, /tmp is closed behind the wall
    # its key: the variables that can hold the person's, and how each goes to the AI
    keys = ()
    # the variable for the AI's address, that address otherwise, and the variable in which the app gets the word for the door
    where = usual = word = None
    passed = ()  # other variables of the person's that say which AI it is
    asides = ()  # websites that it asks for and can do without, so nobody has to hear that it didn't get there
    server = {}  # what it wants to hear about Rehearse's tools besides how to start them
    elsewhere = None  # signed in to this service, the app could do there whatever the person can, and nobody would be asked
    back = None  # the port of this computer to which the person's browser comes back once they have signed in there

    def __init__(self, words):
        self.words = words
        self.title = self.title or os.path.basename(words[0])

    def arguments(self, kit, asks):
        """What comes before the person's own arguments. kit: where things are behind the wall. asks: whether the app asks before each step itself."""
        return []

    def first(self, kit):
        """What the app has to be told before it starts, as arguments of its own, for one that takes Rehearse's tools in no other way."""
        return []

    def files(self, kit):
        """{name: text} of what it needs for that in the kit."""
        return {}

    def key(self):
        """(the person's key or None, how it goes to the AI, the AI's address), or None if the person has given neither a key nor an address."""
        for name, header in self.keys:
            if os.environ.get(name):
                return os.environ[name], header, os.environ.get(self.where) or self.usual
        at = self.where and os.environ.get(self.where)  # an AI on this computer, for example, needs no key
        return (None, None, at) if at else None


class ClaudeCode(App):
    title, hosts = "Claude Code", ("api.anthropic.com", "claude.ai", "claude.com", "platform.claude.com", "console.anthropic.com")
    keys = (("ANTHROPIC_API_KEY", "x-api-key"), ("ANTHROPIC_AUTH_TOKEN", "authorization"))
    where, usual, word = "ANTHROPIC_BASE_URL", "https://api.anthropic.com", "ANTHROPIC_AUTH_TOKEN"
    tmp = "CLAUDE_CODE_TMPDIR"
    server = {"alwaysLoad": True}  # otherwise its AI only gets their names, and has to look each one up first
    # the last two, and RemoteTrigger below: signed in to claude.ai, it could use what is connected to that account, and publish pages there
    env = {"DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "IS_SANDBOX": "1", "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
           "CLAUDE_CODE_DISABLE_ARTIFACT": "1"}

    def arguments(self, kit, asks):
        out = ["--mcp-config", kit.servers, "--strict-mcp-config", "--allowedTools", "mcp__rehearse", "--disallowedTools", "RemoteTrigger"]
        try:
            with open(os.path.join(kit.root, ".claude", "settings.json"), encoding="utf-8") as f:
                other_way = "mcp__rehearse" in (json.load(f).get("permissions") or {}).get("allow", [])
        except (OSError, ValueError, AttributeError):
            other_way = False
        if other_way:  # `rehearse setup claude-code` has taken Claude Code's own tools away there. Behind the wall it needs them
            out += ["--setting-sources", "user"]
        return out + ([] if asks else ["--dangerously-skip-permissions"])


class Codex(App):
    title, hosts, back = "Codex", ("api.openai.com", "chatgpt.com", "auth.openai.com"), 1455
    asides = ("ab.chatgpt.com", "*.oaiusercontent.com")
    keys = (("OPENAI_API_KEY", "authorization"),)
    where, usual, word = "OPENAI_BASE_URL", "https://api.openai.com/v1", "OPENAI_API_KEY"

    def arguments(self, kit, asks):
        def setting(name, value):
            return ["-c", "%s=%s" % (name, json.dumps(value))]
        out = setting("mcp_servers.rehearse.command", kit.tools[0]) + setting("mcp_servers.rehearse.args", kit.tools[1:])
        out += setting("features.apps", False)  # signed in to ChatGPT, it could use what is connected to that account, such as Gmail
        if kit.key:  # to its AI through the door that puts the key in
            out += setting("model_provider", "rehearse")
            for k, v in (("name", "OpenAI"), ("base_url", kit.key), ("env_key", self.word), ("wire_api", "responses")):
                out += setting("model_providers.rehearse." + k, v)
        return out + ([] if asks else ["--dangerously-bypass-approvals-and-sandbox"])


class Grok(App):
    title, hosts = "Grok Build", ("api.x.ai", "auth.x.ai", "accounts.x.ai", "cli-chat-proxy.grok.com")
    keys = (("XAI_API_KEY", "authorization"),)
    where, usual, word = "GROK_XAI_API_BASE_URL", "https://api.x.ai/v1", "XAI_API_KEY"
    env = {"GROK_DISABLE_AUTOUPDATER": "1", "GROK_TELEMETRY_ENABLED": "0"}

    def first(self, kit):
        return ["mcp", "add", "rehearse", "--"] + kit.tools

    def arguments(self, kit, asks):
        return [] if asks else ["--always-approve"]


class Copilot(App):
    title, hosts, elsewhere = "Copilot CLI", ("github.com", "api.github.com", "api.githubcopilot.com", "api.individual.githubcopilot.com"), "GitHub"
    where, usual, word = "COPILOT_PROVIDER_BASE_URL", "https://api.openai.com/v1", "COPILOT_PROVIDER_API_KEY"
    passed = ("COPILOT_MODEL",) + tuple("COPILOT_PROVIDER_" + x for x in (
        "TYPE", "WIRE_API", "AZURE_API_VERSION", "MODEL_ID", "WIRE_MODEL", "MAX_PROMPT_TOKENS", "MAX_OUTPUT_TOKENS", "VISION"))
    env = {"COPILOT_AUTO_UPDATE": "false"}

    def __init__(self, words):
        super().__init__(words)
        kind = (os.environ.get("COPILOT_PROVIDER_TYPE") or "openai").lower()
        self.keys = (("COPILOT_PROVIDER_BEARER_TOKEN", "authorization"),
                     ("COPILOT_PROVIDER_API_KEY", {"anthropic": "x-api-key", "azure": "api-key", "google": "x-goog-api-key"}.get(kind, "authorization")))
        if self.key():  # its own AI, so it needs nothing of GitHub
            self.env = dict(self.env, COPILOT_OFFLINE="true")

    def arguments(self, kit, asks):
        return ["--additional-mcp-config", "@" + kit.servers] + (["--allow-tool", "rehearse"] if asks else ["--allow-all"])


class Antigravity(App):
    title, elsewhere = "Antigravity CLI", "Google"
    hosts = ("accounts.google.com", "oauth2.googleapis.com", "www.googleapis.com", "cloudcode-pa.googleapis.com", "daily-cloudcode-pa.googleapis.com")
    keys = (("GEMINI_API_KEY", "x-goog-api-key"),)
    where, usual, word = "GOOGLE_GEMINI_BASE_URL", "https://generativelanguage.googleapis.com", "GEMINI_API_KEY"

    def first(self, kit):
        return ["plugin", "install", kit.at + "/antigravity"]

    def files(self, kit):  # "eager": its AI gets to see how these tools work at once, and needn't look each one up in a file first
        return {"antigravity/plugin.json": json.dumps({"name": "rehearse", "version": __version__, "description": "What these tools change waits for the person's approval."}),
                "antigravity/mcp_config.json": json.dumps({"mcpServers": {"rehearse": {
                    "command": kit.tools[0], "args": kit.tools[1:], "tools": {n: {"eager": True} for n in kit.names}}}})}

    def arguments(self, kit, asks):
        return ["--no-server"] + (["--settings", json.dumps({"modelProvider": "gemini"})] if kit.key else []) + ([] if asks else ["--dangerously-skip-permissions"])


APPS = {"claude": ClaudeCode, "codex": Codex, "grok": Grok, "copilot": Copilot, "agy": Antigravity}


def app_for(words):
    return APPS.get(os.path.basename(words[0]).lower(), App)(words)


def program_folders(path):
    """What has to be shown for this program to run, where the wall doesn't show it anyway: the folders on the way to it, links followed."""
    out, at, home = [], path, wall.home_folder()
    there = wall.SYSTEM + tuple(wall.tools(home))

    def show(at):
        if any(wall.inside(at, x) for x in there + tuple(out)):
            return  # It is in sight. Where a link lies on the way to it, as with the Pythons of uv, the wall couldn't even show it a second time
        parts = at.split("/")
        if "node_modules" in parts:  # a program for Node needs what lies beside it there
            out.append("/".join(parts[:parts.index("node_modules") + 1]))
        else:
            folder, own = os.path.dirname(at), os.path.join(home, ".claude", "local")  # where an older Claude Code lies, apart from everything else in there
            first = os.path.relpath(at, home).split("/")[0] if wall.inside(at, home) else None
            out.append(own if wall.inside(at, own) else at if folder in ("/", home) or first in wall.PRIVATE else folder)
    for _ in range(10):
        show(at)
        if not os.path.islink(at):
            break
        at = os.path.normpath(os.path.join(os.path.dirname(at), os.readlink(at)))
    show(os.path.realpath(path))  # a folder on the way can be a link too
    return out


# looking at the copy while programs are at work in it

def _walk(fd, prefix, leave, out, unseen, deep):
    try:
        with os.scandir(fd) as entries:
            for e in entries:
                if len(out) >= MANY:
                    unseen.add(prefix)
                    return
                name = prefix + e.name
                try:
                    st = os.stat(e.name, dir_fd=fd, follow_symlinks=False)
                except OSError:
                    continue  # gone again already
                if leave(name, st):
                    continue
                out[name] = st
                if stat.S_ISDIR(st.st_mode):
                    try:
                        sub = os.open(e.name, os.O_RDONLY | os.O_DIRECTORY | NOFOLLOW, dir_fd=fd) if deep < DEEP else None
                    except OSError:
                        sub = None
                    if sub is None:
                        unseen.add(name + "/")
                        continue
                    try:
                        _walk(sub, name + "/", leave, out, unseen, deep + 1)
                    finally:
                        os.close(sub)
    except OSError:
        unseen.add(prefix)


def look_in(top, leave):
    """({path: lstat} of everything under an open folder, the folders in it that couldn't be looked into to the end)."""
    out, unseen = {}, set()
    fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=top)
    try:
        _walk(fd, "", leave, out, unseen, 0)
    finally:
        os.close(fd)
    return out, unseen


def read_in(top, name, most):
    """(the content of an ordinary file under an open folder, how it looked), or (None, why it can't be kept)."""
    fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=top)
    try:
        for part in name.split("/")[:-1]:
            fd, before = os.open(part, os.O_RDONLY | os.O_DIRECTORY | NOFOLLOW, dir_fd=fd), fd
            os.close(before)
        at = os.open(name.rsplit("/", 1)[-1], os.O_RDONLY | NOFOLLOW | NONBLOCK, dir_fd=fd)
    except OSError as e:
        return None, "it can't be read (%s)" % (e.strerror or e)
    finally:
        os.close(fd)
    with os.fdopen(at, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            return None, "it isn't an ordinary file"
        if st.st_size > most:
            return None, "it is too large"
        data = f.read(most + 1)
        return (data, st) if _seen(os.fstat(f.fileno())) == _seen(st) and len(data) == st.st_size else (None, None)


class Live:
    """What an app changes in its copy, seen while it works there, and staged."""

    def __init__(self, session, copy, by, database=None):
        self.s, self.copy, self.by, self.lock = session, copy, by, threading.Lock()
        self.top = os.open(copy.path, os.O_RDONLY | os.O_DIRECTORY | NOFOLLOW)
        # how each real file looked in the beginning
        self.first = {name: self._real(name) if known[0][0] == "staged" else known[0][1:] for name, known in copy.known.items() if known[0][0] in ("file", "staged")}
        self.looked = {name: known[1] for name, known in copy.known.items()}  # how it looked when Rehearse last saw it
        self.database = {database + x for x in SIDES} if database else set()
        self.missing, self.others, self.tell, self.numbers, self.strange = set(), {}, [], set(), set()
        self.shown = None

    def close(self):
        os.close(self.top)

    def _real(self, name):
        try:
            st = os.stat(os.path.join(self.s.root, name))
            return _seen(st)[:3] + (st.st_mode,)
        except OSError:
            return None

    @staticmethod
    def _leave(name, st):
        return name == ".git" or name.startswith(".git/")

    def look(self, last=False):
        """Stage what is new. last: nothing is at work there any more, or whoever wrote it is waiting for an answer: then nothing has to settle."""
        with self.lock:
            (now, unseen), t = look_in(self.top, self._leave), time.time()
            changed = [n for n, st in now.items() if not stat.S_ISDIR(st.st_mode) and self.looked.get(n) != _seen(st) and (last or t - st.st_ctime > SETTLE)]
            gone = {n for n in self.looked if n not in now}
            if unseen and gone:  # what couldn't be looked at isn't gone for that
                gone = {n for n in gone if not any(n.startswith(u) for u in unseen)}
            for name in [n for n in self.others if n.endswith("/") and n not in unseen]:
                del self.others[name]
            for u in unseen:
                why = "nobody may look into it" if u else "there are more files than Rehearse can look at"
                if self.others.get(u or "the folder") != why:
                    self.others[u or "the folder"] = why
                    self.tell.append("What is in %s isn't kept: %s." % (u if u and _speakable(u) else ascii(u) if u else "the folder", why))
            # a file that is being written anew can be gone for a moment
            gone, self.missing = (gone, set()) if last else (gone & self.missing, gone)
            if not changed and not gone:
                self._show()
                return []
            beside, todo = self.copy.ignored(changed + sorted(gone)), []
            for name in sorted(gone):
                del self.looked[name]
                if name not in beside and name not in self.database and self.others.pop(name, None) is None:
                    todo.append((name, None, None))
            for name in sorted(changed):
                why = self._of_no_use(name, now[name]) if name not in beside else ""
                if why is None:
                    data, st = read_in(self.top, name, self.s.max_file)
                    if data is None and st is None:
                        continue  # it changed while it was read: the next look takes it
                    why = None if data is not None else st
                self.looked[name] = _seen(now[name])
                if why is None:
                    self.others.pop(name, None)
                    todo.append((name, self.s.store.put_bytes(data), stat.S_IMODE(st.st_mode)))
                elif why and self.others.get(name) != why:
                    self.others[name] = why
                    self.tell.append("%s isn't kept: %s." % (name if _speakable(name) else ascii(name), why))
            done = self._stage(todo)
            self._show()
            return done

    def _show(self):
        """What can't be kept, for the review page."""
        now = [[name if _speakable(name) else ascii(name), why] for name, why in sorted(self.others.items(), key=lambda x: ascii(x[0]))]
        if now != self.shown:
            self.shown = now
            with self.s.lock:
                self.s.state["inside"].update(others=now[:50], more=max(0, len(now) - 50))
                self.s.save()

    def _of_no_use(self, name, st):
        """Why this can't be kept, or None."""
        if name in self.database:
            return "what you change in the database here stays in your copy. Use Rehearse's sql tool for that"
        if not _speakable(name):
            return "no file can be staged under that name"
        return "it is a link" if stat.S_ISLNK(st.st_mode) else None if stat.S_ISREG(st.st_mode) else "it isn't an ordinary file"

    def _stage(self, todo):
        s, done = self.s, []
        for name, blob, mode in todo:
            with s.lock:
                before = {u["id"]: u["updated"] for u in s.units.values()}
                try:
                    u = self._one(name, blob, mode)
                    s._still_as_approved()
                    self.tell += s._staged(before, s._governance())
                    if u:
                        done.append(u["n"])
                        self.numbers.add(u["n"])
                except (ToolError, RuleError) as e:
                    self.others[name] = str(e)
                    self.tell.append("%s isn't kept: %s" % (name, e))
                if events.listening():
                    s._notice_staged(before, self.by)
        return done

    def _one(self, name, blob, mode):
        """Stage what this file is now. Returns the change, or None if it changes nothing."""
        s = self.s
        if s._rel(name) != name:
            raise ToolError("it leads somewhere else")
        u = s._staged_file(name)
        if u is None:
            if len(self.numbers) >= MOST:
                raise ToolError("more than %d files are waiting already, and nobody can look at more" % MOST)
            real = s._file_view(name)[0]
            if blob is None and real is None or blob and real and mode is not None and file_hash(real) == blob:
                return None
            as_it_was = self._as_it_was(name, real)
            u = s._file_unit(name)
            if not as_it_was:
                u["payload"]["base"] = CHANGED
        text = text_in(s.store.path(blob)) if blob else None
        if not (s._set_final(u, text) if text is not None or blob is None else s._set_raw(u, blob)):
            return None
        u["payload"].update({"by": self.by}, **({"mode": mode} if mode is not None and u["payload"]["base"] is None else {}))
        s.save()
        for b in s.look_alikes(u):  # it may have copied a reference wrongly, and then it can still put that right
            if (name, b) not in self.strange:
                self.strange.add((name, b))
                self.tell.append("%s in %s is not a reference from this rehearsal, so it stays there as it is. If you meant the result of an action, "
                                 "use its reference exactly as given." % (b, name if _speakable(name) else ascii(name)))
        return u

    def _as_it_was(self, name, real):
        """Whether the real file is still the one that the copy was made from, or what Rehearse has made of it since, and nobody else's work."""
        found = file_hash(real) if real else None
        for u in self.s.units.values():
            if u["kind"] == "file" and u["payload"]["path"] == name and u["status"] == APPLIED and isinstance(u.get("result"), dict) and u["result"].get("sha256") == found:
                return True
        return self.first.get(name) == self._real(name)

    def told(self):
        """What the app's AI should hear, once."""
        with self.lock:
            out, self.tell = self.tell[:20], []
            return out


class Served:
    """The rehearsal as the app gets it: without the tools that it has itself, and with a look at its copy before each answer."""

    def __init__(self, live, session):
        self.live, self.s = live, session

    def initialize(self, params):
        now = any(t["name"] == "rehearse_apply_now" for t in self.tool_specs())
        return dict(self.s.initialize(params), instructions=INSTRUCTIONS % (APPLY_NOW if now else ""))

    def tool_specs(self):
        return [t for t in self.s.tool_specs() if t["name"] not in OWN]

    def call(self, name, args):
        if name in OWN:
            return {"content": [{"type": "text", "text": "Use your own tool for that: you work in a copy of the folder."}], "isError": True}
        if self.live is None:  # in forks: what this one changes isn't to be seen before the wall has decided
            return self.s.call(name, args)
        self.live.look(last=True)
        out = self.s.call(name, args)
        said = self.live.told()
        return dict(out, content=list(out.get("content") or []) + [{"type": "text", "text": x} for x in said]) if said else out


# starting it

class Kit:
    """What the app needs to find behind the wall, in a folder that it can only read."""

    def __init__(self, root, app, tools, names, key, same_place):
        self.root, self.names, self.folder = root, names, tempfile.mkdtemp(prefix="rh-")
        self.at = self.folder if same_place else "/run/rehearse/kit"
        for name, text in (("bridge.py", doors.BRIDGE), ("front.py", terminal.FRONT)):
            with open(os.path.join(self.folder, name), "w", encoding="utf-8") as f:
                f.write(text)
        self.tools = tools.command(doors.python()[0], self.at + "/bridge.py")
        with open(os.path.join(self.folder, "servers.json"), "w", encoding="utf-8") as f:
            json.dump({"mcpServers": {"rehearse": dict(app.server, command=self.tools[0], args=self.tools[1:])}}, f)
        self.servers, self.key = self.at + "/servers.json", key.environment()[0] if key else None
        for name, text in app.files(self).items():
            os.makedirs(os.path.dirname(os.path.join(self.folder, name)), exist_ok=True)
            with open(os.path.join(self.folder, name), "w", encoding="utf-8") as f:
                f.write(text)

    def shown(self):
        return [(self.folder, self.at)] + doors.python()[1]

    def close(self):
        shutil.rmtree(self.folder, ignore_errors=True)


class Inside:
    """One run of an app behind the wall of a rehearsal."""

    def __init__(self, session, words, asks=False, forks=None):
        self.s, self.app, self.asks, self.forks = session, app_for(words), asks, None
        if os.name == "nt":
            raise SystemExit("rehearse: nothing was started. An AI app can't run behind a wall on Windows yet. In WSL (Windows Subsystem for Linux) it can.")
        self.program = shutil.which(words[0])
        if not self.program:
            raise SystemExit("rehearse: %s isn't installed here" % words[0])
        if self.app.elsewhere and not self.app.key() and not any(h in session.websites for h in self.app.hosts):
            raise SystemExit("rehearse: nothing was started. Signed in to %s, %s could do things there with your account, and you wouldn't be asked. Give it a key for an AI "
                             "instead: %s. If you want to sign in all the same, name the websites that it needs for that: %s" % (
                                 self.app.elsewhere, self.app.title, " and ".join(([self.app.where] if self.app.elsewhere == "GitHub" else []) + [self.app.keys[-1][0]]),
                                 " ".join("--website " + h for h in self.app.hosts)))
        self.w = session.wall.in_forks(forks) if forks else session.wall
        if self.w.problem():
            raise SystemExit("rehearse: nothing was started. %s" % self.w.problem())
        if wall.inside(os.path.realpath(os.path.expanduser("~")), session.root):
            raise SystemExit("rehearse: start it in the project's own folder. This one holds your whole home folder, and the app would get a copy of all of it")
        self.home = os.path.join(session.home, "inside", os.path.basename(words[0]))
        self.copy = Copy(session.root, os.path.join(session.dir, "inside"), lambda name, st: session._is_ours(os.path.join(session.root, name)) or not (
            stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode)), self.w.same_place)
        self.copy.home, self.live, self.over, self.way = self.home, None, threading.Event(), None

    def prepare(self):
        """Make the copy, as the rehearsal has the folder now."""
        s, copy = self.s, self.copy
        throw_away(copy.folder)
        with s.lock:
            staged, database, copy.forbids = s._as_staged(), s._database_there(), s.forbids()
        copy.update(staged, database and database[0])
        if database:
            copy.put_database(*database)
        if copy.seen_at:  # nothing can be shown under another name here, so the app works where the copy is
            os.rename(copy.path, copy.seen_at)
            copy.path = copy.seen_at
        self.at = copy.seen_at or s.root
        with s.lock:
            s.state["inside"] = {"title": self.app.title, "wall": self.w.name, "forks": self.w.forks, "began": time.time(), "others": []}
            s.save()
        self.live = Live(s, copy, self.app.title, database and database[0])
        if copy.forbidden:
            self.live.tell.append("Not in this copy, because the user doesn't let you read %s: %s." % ("it" if len(copy.forbidden) == 1 else "them", ", ".join(
                n if _speakable(n) else ascii(n) for n in sorted(copy.forbidden)[:10])))

    def run(self, attend=terminal.attend):
        """Run the app until it ends. Returns how."""
        s, app, w = self.s, self.app, self.w
        unix, open_doors, kit, first = not w.same_place, [], None, s.state["seq"]
        try:
            sites, more = dict(s.websites), dict(app.env)
            with_one = terminal.there() and (w.forks or 1) == 1  # nobody can type into several at once
            if app.tmp and w.same_place:
                more[app.tmp] = os.path.join(os.path.realpath(self.home), "tmp")
            if with_one:  # what it needs to know of the person's terminal
                more.update({k: os.environ.get(k) for k in ("TERM", "COLORTERM", "TERM_PROGRAM", "NO_COLOR")})
            theirs = os.environ.get("SHELL") or ""
            if any(wall.inside(theirs, x) for x in wall.SYSTEM) and os.path.exists(theirs):
                more["SHELL"] = theirs
            self.forks = Forks(s, w.forks) if w.forks else None
            for one in self.forks.all if self.forks else [None]:
                served = Served(None, one) if one else Served(self.live, s)
                open_doors.append(doors.Tools(served, unix))
            tools = open_doors[0]
            for other in open_doors[1:]:  # every fork gets the same kit
                other.word = tools.word
            key, has = None, app.key()
            if has:  # the person's own key stays outside, and the app needs none of its maker's websites
                key = doors.Key(has[2], has[1], has[0], unix)
                open_doors.append(key)
                more[app.where], more[app.word] = key.environment()
                more.update({k: os.environ[k] for k in app.passed if os.environ.get(k)})
            elif not app.elsewhere:
                sites.update({h: 443 for h in app.hosts})
                if app.back and w.name is None and unix:  # on a Mac, this computer's ports are the same behind the wall
                    open_doors.append(doors.Back(app.back))
            if sites:
                self.way = websites.Way(sites, unix)
                open_doors.append(self.way)
                more.update(self.way.environment())
            kit = Kit(s.root, app, tools, [t["name"] for t in served.tool_specs()], key, w.same_place)
            more["REHEARSE_TOOLS"] = kit.servers  # for an app that Rehearse doesn't know
            shown = (s._git_beside(self.copy) if w.same_place else s._git_there(self.copy.folder)) + kit.shown() + [(p, p) for p in program_folders(self.program)]
            words, told = [self.program] + app.arguments(kit, self.asks) + app.words[1:], app.first(kit)
            if with_one:
                words = [doors.python()[0], "-I", "-S", kit.at + "/front.py"] + words
            if told:
                words = ["/bin/sh", "-c", '%s >/dev/null 2>&1 || echo "rehearse: %s could not be given Rehearse\'s tools" >&2; exec "$@"' % (
                    " ".join(shlex.quote(x) for x in [self.program] + told), app.title), "sh"] + words
            os.makedirs(self.home, 0o700, exist_ok=True)
            watcher, ran = threading.Thread(target=self._watch, daemon=True, name="rehearse-inside"), None
            s.inside = self
            if not self.forks:
                watcher.start()
            try:
                ran = self._start(w, words, shown, more, open_doors, attend if with_one else terminal.without)
                return ran
            finally:
                self.over.set()
                if not self.forks:
                    watcher.join(30)
                self._keep(ran, first)
                self._closed()
                with s.lock:
                    s.inside = None
                    s.state["inside"].update(ended=time.time(), **({"code": ran.code, "said": ran.said, "refused": ran.refused_why} if ran else {}))
                    s.save()
        finally:
            for d in open_doors:
                d.close()
            if self.forks:
                self.forks.close()
            if kit:
                kit.close()

    def _keep(self, ran, first):
        """After the end: what of it joins the person's list."""
        s, kept = self.s, ran is not None and not ran.refused_why
        if not self.forks:
            self.live.look(last=True)
            if ran is not None and not kept:  # a wall that says so only now: nothing that came from this run may stay
                with s.lock:
                    for u in s.units.values():
                        if u["n"] > first and u["status"] in PENDING:
                            u.update(status=DISCARDED, error=ran.refused_why)
                    s.save()
        elif kept:  # first what it wants from the world outside, because its files can name a result of that
            self.live.others.update(self.forks.adopt(ran.drawn))
            self.live.look(last=True)

    def _start(self, w, words, shown, more, open_doors, attend):
        hide = [self.s.home, self.s.dir]
        if w.name is None:  # Rehearse's own
            command = "exec " + " ".join(shlex.quote(x) for x in words)
            if not w.same_place:
                command, seen = doors.leads(open_doors, command)
                shown = shown + seen
            return wall.attended(command, self.copy.path, self.home, self.at, ".", shown, hide, more, attend, [d.port for d in open_doors])
        tools = [d for d in open_doors if isinstance(d, doors.Tools)]
        ways = [dict(tools[0].door(), kind="tools")] + [d.door() for d in open_doors if d not in tools]
        if w.forks:
            ways[0]["each"] = [t.at for t in tools]
        job = w.job(words, self.copy.path, self.home, self.at, ".", shown, hide, more, ways)
        return w.do(dict(job, terminal=attend is terminal.attend and terminal.there()), attend=attend)

    def _closed(self):
        """Which websites it wanted and may not reach, for the person, who can open them for the next time."""
        names = [n for n in self.way.refused if not any(fnmatch.fnmatch(n, x) for x in self.app.asides)][:20] if self.way else []
        if names != self.s.state["inside"].get("closed", []):
            with self.s.lock:
                self.s.state["inside"]["closed"] = names
                self.s.save()

    def _watch(self):
        """Look at the copy again and again while the app works. A large one takes longer to look at, and then it is looked at less often."""
        pause = 1.0
        while not self.over.wait(pause):
            began = time.monotonic()
            try:
                self.live.look()
                self._closed()
            except OSError as e:
                self.s.log("couldn't look at what %s has changed: %s" % (self.app.title, e))
            pause = min(30.0, max(1.0, 8 * (time.monotonic() - began)))

    def close(self):
        if self.live:
            self.live.close()
        throw_away(self.copy.folder)


def waiting(session):
    with session.lock:
        return [session.notice_change(u) for u in sorted(session.units.values(), key=lambda u: u["n"]) if u["status"] in PENDING]

