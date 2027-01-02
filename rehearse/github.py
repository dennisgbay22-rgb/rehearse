"""Rehearse on GitHub: an agent's changeset reviewed on a pull request, applied by GitHub Actions.

It runs inside each team's own GitHub Actions, with their own secrets and runners, so there is no server, and their
keys never leave their account.

    publish   after an agent has worked through Rehearse in CI: the changeset is committed to the pull request's
              branch (under .rehearse/), and posted as a comment with a diagram, checkboxes and every detail.
    run       reacts to pull request events: a ticked or unticked box (anything that uses an unticked change is
              unticked too), /rehearse commands, an approving review or a merge (if set up to apply on those).

Commands, from anyone with write access, from any device, including the GitHub mobile app:

    /rehearse apply             apply the ticked changes
    /rehearse apply 1 3         apply these (and whatever they use)
    /rehearse apply anyway      apply even though something changed since the rehearsal
    /rehearse approve           count your approval, where the repository's policy asks for more than one
    /rehearse discard 2         discard changes for good (and whatever uses them)
    /rehearse check             check again whether anything has moved

The changeset in the branch is tamper-evident: the comment carries a digest of what it shows, and nothing is applied
if the changeset no longer matches it, or if the comment has been edited to show something else. Approval policies are
read from the base branch and the default branch, never from the pull request.

What is approved is what the person saw: a command is for the changeset it was written under, an unticked change is
never applied because another one needs it, and only one run at a time carries out a changeset.
"""
from __future__ import annotations

import base64
import calendar
import copy
import email.utils
import html
import http.client
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

from . import __version__, alerts, budgets, events, hooks, plans, plugins, reading, rules, whatif
from .applying import seal
from .core import (APPLIED, APPLYING, CONFLICT, DISCARDED, FAILED, PENDING, SECRET_HEADERS, SECRET_RE, SKIPPED, STAGED,
                   TOKEN_RE, UNKNOWN, Store, _opener, atomic_write, file_hash, parse_secrets, refs_in, sha, visible)
from .licence import BENEFITS, CHECKOUT, POLAR_ORG, PORTAL, SITE, VALIDATE_URL, licence, signed_licence  # noqa: F401
from .owners import Approvers, CantSee
from .rules import reached
from .session import Session, _same_database, workflow_run

BOT_NAME = "github-actions[bot]"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
MARK_RE = re.compile(r"<!-- rehearse:changeset ([A-Za-z0-9+/=]+) -->")
FENCED_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^ {0,3}\1[`~]*[ \t]*$|\Z)", re.M | re.S)
CMD_RE = re.compile(r"^[ \t]*/rehearse\b([^\n]*)", re.M | re.I)
REPLY = "<!-- rehearse:reply -->"
LIST_START, LIST_END = "<!-- rehearse:list %s -->", "<!-- rehearse:end %s -->"
# This shows nothing, and GitHub doesn't take what stands on its two sides together: an @ and a name, to call that person, or a # and a
# number, to link to that issue and write a note under it. An empty pair of tags does that everywhere. An empty comment, as Rehearse
# 0.3.10 and older had after an @, doesn't: GitHub drops it from the whole text when there is a formula in it.
QUIET = "<b></b>"
MARKS = r"(?:<b></b>|<!-- -->)"
TICK_RE = re.compile(r"^- \[( |x|X)\] \*\*#%s?(\d+)\b" % MARKS, re.M)
# What GitHub makes something else of, even inside a file's path: @name, #12, GH-12, /issues/12, $a formula$ and :an_emoji:
LOUD_RE = re.compile(r"(?<![A-Za-z0-9_])(?:@(?=\w)|GH-(?=\d))|#(?=\d)|/(?:issues|pull|discussions)/(?=\d)|\$|:(?=[\w+-]+:)", re.I)
LINK_RE = re.compile(r"(?:https?|ftp):(?=//)|www(?=\.)", re.I)  # where it begins a link
HEX_RE = re.compile(r"(?<![A-Za-z0-9_])[0-9a-f]{7,40}(?![A-Za-z0-9_])")  # a commit's number, of which it shows the first seven characters
# An address that it links and shows as it is, unless it is one of its own that it shortens
LABEL = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
ADDRESS_RE = re.compile(r"\(?(?:https?://(?:{0}\.)+{0}|www(?:\.{0})+)(?::\d+)?(?:[/?#][\w./?#=&%+,:~!-]*|[.,:!?]+)?(?:\)[.,:!?]*)?".format(LABEL), re.I | re.A)
SHORT_RE = re.compile(r"/(?:commits?|compare|labels|advisories)/", re.I)
EMOJI = {STAGED: "⏳", CONFLICT: "⛔", FAILED: "⛔", UNKNOWN: "❓", APPLIED: "✅", SKIPPED: "⏭️", APPLYING: "🔄"}
PROGRESS = ("applying_hash", "old", "old_mode", "old_blob")  # what approving adds to a change's payload
KIND = {"file": "File", "db": "Database", "web": "Web request", "email": "Email", "tool": "Tool"}
MAX_COMMENT = 60000  # GitHub takes 65,536 characters
WIDTHS = (90, 40, 20, 12)  # how much of each title the list shows: less in a long one, so that it fits in a comment
MAX_PAGE = 250000  # GitHub shows a Markdown file up to about twice this size
GITHUB_MAX = 95 * 1048576  # GitHub refuses files over 100 MB
LONGEST_WAIT = 3600  # of an approval's run, in which somebody can still change their mind: it is paid by the minute on private repositories
LOOK_FOR_STOP = 10  # seconds between two looks for a /rehearse stop meanwhile
LOOK_AGAIN = 5  # seconds between two looks while another run is working on the same changeset
AGAIN = (1, 4, 10)  # seconds to wait before asking GitHub again, when it has a problem of its own
GIT_HICCUP = re.compile(  # what Git says then
    r"returned error: (?:429|5\d\d)|HTTP (?:429|5\d\d)|Internal Server Error|Could not resolve (?:host|proxy)|Failed to connect|"
    r"Connection (?:timed out|reset|refused)|Operation timed out|early EOF|hung up unexpectedly|unexpected disconnect|RPC failed|"
    r"Empty reply|SSL_\w+|gnutls_handshake", re.I)


class GitHubError(Exception):
    """Something went wrong at GitHub, in its words or in Git's, unless Rehearse wrote the text for a comment."""
    ours = False


class Unwell(GitHubError):
    """GitHub had a problem of its own, several times in a row. It may have done what it was asked all the same."""
    passes = True


class Refusal(Exception):
    """Something Rehearse won't do, explained in a reply on the pull request."""


class Elsewhere(Exception):
    """Another run has changed the changeset's record since this one read it."""


# talking to GitHub

class GitHub:
    def __init__(self, token, repo, api=None, graphql=None):
        self.token, self.repo = token, repo
        self.me = None  # the account behind the token, once GitHub has named it
        self.date = None  # the time by GitHub's clock, from its latest answer
        self.api = (api or "https://api.github.com").rstrip("/")
        self.graphql = graphql or re.sub(r"/v3$", "", self.api) + "/graphql"

    def request(self, method, path, body=None, ok404=False, again=None):
        """GitHub's answer. When GitHub has a problem of its own, the same is asked again a few times, if doing it twice does no
        harm: by default everything but a POST."""
        again = method != "POST" if again is None else again
        for wait in AGAIN + (None,):
            try:
                return self._request(method, path, body, ok404)
            except Unwell:
                if wait is None or not again:
                    raise
            time.sleep(wait)

    def _request(self, method, path, body, ok404):
        url = path if "://" in path else self.api + path
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "rehearse/" + __version__, "Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8") if body is not None else None,
                                     method=method, headers=headers)
        try:
            with _opener(url).open(req, timeout=30) as r:
                raw, self.date = r.read(), r.headers.get("Date") or self.date
                return json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as e:
            if ok404 and e.code == 404:
                return None
            said = e.read()[:300].decode("utf-8", "replace").strip()
            raise (Unwell if e.code in (429, 500, 502, 503, 504) else GitHubError)("%s %s: HTTP %d%s" % (
                method, path.split("?")[0], e.code, " " + said if said and not said.startswith("<") else ""))  # not a web page
        except (OSError, http.client.HTTPException) as e:
            raise Unwell("%s %s: no answer (%s)" % (method, path.split("?")[0], getattr(e, "reason", e) or type(e).__name__))

    def now(self):
        """The time by GitHub's clock, which is the one that dates comments and reviews."""
        try:
            return _stamp(email.utils.parsedate_to_datetime(self.date).timestamp())
        except (TypeError, ValueError):
            return _now()

    def r(self, path):
        return "/repos/%s%s" % (self.repo, path)

    def pull(self, n):
        return self.request("GET", self.r("/pulls/%d" % n))

    def comments(self, n):
        out, page = [], 1
        while True:
            batch = self.request("GET", self.r("/issues/%d/comments?per_page=100&page=%d" % (n, page))) or []
            out += batch
            if len(batch) < 100:
                return out
            page += 1

    def comment(self, n, body):
        since = self.now()
        for wait in AGAIN + (None,):
            try:
                return self.request("POST", self.r("/issues/%d/comments" % n), {"body": body})
            except Unwell:
                if wait is None:
                    raise
            time.sleep(wait)
            there = [c for c in self.comments(n) if (c.get("body") or "").strip() == body.strip() and (c.get("created_at") or "") >= since]
            if there:  # it had been posted, and only the answer got lost
                return there[-1]

    def get(self, comment_id):
        return self.request("GET", self.r("/issues/comments/%d" % comment_id))

    def own_words(self, comment):
        """Whether a comment still says what its author wrote. On GitHub, everyone with write access can edit it."""
        if (comment.get("updated_at") or comment.get("created_at")) == comment.get("created_at"):
            return True
        try:
            found = self.request("POST", self.graphql, {"variables": {"id": comment.get("node_id")}, "query": (
                "query($id: ID!) { node(id: $id) { ... on IssueComment { lastEditedAt editor { login } } } }")}, again=True)
            node = found["data"]["node"]
            return not node["lastEditedAt"] or node["editor"]["login"] == comment["user"]["login"]
        except (GitHubError, KeyError, TypeError):
            return False

    def edit(self, comment_id, body):
        return self.request("PATCH", self.r("/issues/comments/%d" % comment_id), {"body": body})

    def react(self, comment_id, content):
        try:
            made = self.request("POST", self.r("/issues/comments/%d/reactions" % comment_id), {"content": content}, again=True)
            self.me = self.me or ((made or {}).get("user") or {}).get("login")
        except GitHubError:
            pass

    def is_ours(self, comment):
        """Whether a comment can be a changeset: posted by the run's own account, by GitHub Actions, or with the token of a
        person who may write here. Anyone can comment on a public repository, and a comment can carry a hidden marker.
        GitHub names the account behind the run's token in its answer to a reaction."""
        user = comment.get("user") or {}
        author = user.get("login")
        if self.me is None and author != "github-actions[bot]":
            self.react(comment["id"], "eyes")
        return bool(author) and (author in (self.me, "github-actions[bot]") or user.get("type") != "Bot" and self.can_write(author))

    checked = None  # the commit that this run last reported the check on

    def status(self, sha_, state, description, url=None):
        self.checked = sha_
        body = {"state": state, "context": "rehearse", "description": description[:140]}
        if url:
            body["target_url"] = url
        try:
            self.request("POST", self.r("/statuses/%s" % sha_), body, again=True)
        except GitHubError:
            pass

    def can_write(self, user):
        p = self.request("GET", self.r("/collaborators/%s/permission" % urllib.parse.quote(user)), ok404=True) or {}
        return p.get("permission") in ("admin", "write") or p.get("role_name") in ("admin", "maintain", "write")


# the run's surroundings

class Context:
    def __init__(self, env=None):
        env = dict(os.environ if env is None else env)
        self.env = env
        self.repo = env.get("GITHUB_REPOSITORY", "")
        self.token = env.get("GITHUB_TOKEN", "")
        self.org_token = (env.get("REHEARSE_ORG_TOKEN") or "").strip() or None  # may read who is in a team
        self.root = os.path.abspath(env.get("GITHUB_WORKSPACE") or os.getcwd())
        self.server = (env.get("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
        self.remote = env.get("REHEARSE_GIT_REMOTE") or "%s/%s.git" % (self.server, self.repo)
        self.event_name = env.get("GITHUB_EVENT_NAME", "")
        self.event = {}
        if env.get("GITHUB_EVENT_PATH") and os.path.exists(env["GITHUB_EVENT_PATH"]):
            with open(env["GITHUB_EVENT_PATH"], "rb") as f:
                self.event = json.loads(f.read().decode("utf-8"))
        self.apply_on = {x.strip().lower() for x in (env.get("REHEARSE_APPLY_ON") or "comment").split(",")
                         if x.strip()}
        self.license_key = (env.get("REHEARSE_LICENSE_KEY") or "").strip()
        self.secret_hosts = parse_secrets([env.get("REHEARSE_SECRETS", "")])
        self.gh = GitHub(self.token, self.repo, env.get("GITHUB_API_URL"), env.get("GITHUB_GRAPHQL_URL"))
        self.records = {}  # each changeset's folder, as GitHub had it when this run last looked
        self.pushed = None  # the last commit that this run put on GitHub
        run_id = env.get("GITHUB_RUN_ID")
        self.run_url = "%s/%s/actions/runs/%s" % (self.server, self.repo, run_id) if run_id else None

    def say(self, msg=""):
        print("rehearse: " + msg.replace(QUIET, "") if msg else "", flush=True)

    def summary(self, text):
        path = self.env.get("GITHUB_STEP_SUMMARY")
        if path:
            with open(path, "a", encoding="utf-8") as f:
                f.write(text + "\n")

    @property
    def default_branch(self):
        repo = self.event.get("repository") or {}
        if not repo.get("default_branch"):
            repo = self.gh.request("GET", "/repos/%s" % self.repo, ok404=True) or {}
        return repo.get("default_branch") or "main"

    @property
    def private(self):
        repo = self.event.get("repository") or {}
        if "private" in repo:
            return bool(repo["private"])
        info = self.gh.request("GET", "/repos/%s" % self.repo, ok404=True) or {}
        return bool(info.get("private", True))

    @property
    def organization(self):
        """Whether an organization owns this repository. Every company's does, and so does many a community's."""
        return ((self.event.get("repository") or {}).get("owner") or {}).get("type") == "Organization"


# git, with the run's token sent as a header and never written to disk

def _git(ctx, *args, check=True, input=None):
    cmd = ["git"]
    if ctx.token and ctx.remote.startswith("http"):
        auth = base64.b64encode(("x-access-token:" + ctx.token).encode("utf-8")).decode("ascii")
        cmd += ["-c", "http.%s/.extraheader=AUTHORIZATION: basic %s" % (ctx.server, auth)]
    for wait in (AGAIN if args[0] in ("fetch", "push", "ls-remote") else ()) + (None,):
        # bytes in, not text: on Windows, Python would turn every \n on the way into \r\n
        r = subprocess.run(cmd + list(args), cwd=ctx.root, capture_output=True,
                           input=None if input is None else input.encode("utf-8"))
        r.stdout, r.stderr = (x.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
                              for x in (r.stdout, r.stderr))
        hiccup = r.returncode != 0 and GIT_HICCUP.search(r.stderr)
        if wait is None or not hiccup:
            break
        time.sleep(wait)
    if check and r.returncode != 0:
        raise (Unwell if hiccup else GitHubError)("git %s failed: %s" % (args[0], (r.stderr or r.stdout).strip()[-400:]))
    return r


def checkout(ctx, ref):
    """Make the workspace the pull request's branch, as it is on GitHub now."""
    os.makedirs(ctx.root, exist_ok=True)
    if not os.path.isdir(os.path.join(ctx.root, ".git")):
        _git(ctx, "init", "-q")
    remotes = _git(ctx, "remote").stdout.split()
    if "origin" not in remotes:
        _git(ctx, "remote", "add", "origin", ctx.remote)
    # actions/checkout leaves its own credential header behind; two would be refused
    _git(ctx, "config", "--local", "--unset-all", "http.%s/.extraheader" % ctx.server, check=False)
    _git(ctx, "fetch", "-q", "--depth=50", "origin", "+refs/heads/%s:refs/remotes/origin/%s" % (ref, ref))
    _git(ctx, "checkout", "-q", "-f", "-B", ref, "refs/remotes/origin/%s" % ref)
    ctx.records.clear()
    _git(ctx, "config", "user.name", BOT_NAME)
    _git(ctx, "config", "user.email", BOT_EMAIL)


def _in_parts(paths, room=20000):
    """These paths in groups that fit on one command line: Windows takes about 32,000 characters."""
    part, size = [], 0
    for p in paths:
        if part and size + len(p) + 3 > room:
            yield part
            part, size = [], 0
        part.append(p)
        size += len(p) + 3
    if part:
        yield part


def commit_and_push(ctx, ref, paths, message, own=None):
    """Commit these paths and push them, on top of whatever others pushed meanwhile. own is the changeset's folder. Only one
    run at a time may write there: if it has changed on GitHub since this run read it, nothing is pushed (Elsewhere)."""
    remote = "refs/remotes/origin/%s" % ref

    def record(at):
        return _git(ctx, "rev-parse", "-q", "--verify", "%s:%s" % (at, own), check=False).stdout.strip()
    read = ctx.records.setdefault(own, record(remote)) if own else None
    present, gone = [], []
    for p in paths:
        (present if os.path.exists(os.path.join(ctx.root, p)) else gone).append(p)
    for some in _in_parts(present):
        _git(ctx, "add", "-A", "--", *some)
    for some in _in_parts(gone):
        _git(ctx, "rm", "-q", "-r", "--cached", "--ignore-unmatch", "--", *some)
    if _git(ctx, "diff", "--cached", "--quiet", check=False).returncode == 0:
        return False
    _git(ctx, "commit", "-q", "-m", message)
    for _ in range(3):
        pushed = _git(ctx, "push", "-q", "origin", "HEAD:refs/heads/%s" % ref, check=False)
        if pushed.returncode == 0:
            _git(ctx, "update-ref", remote, "HEAD")
            ctx.pushed = head_sha(ctx)
            if own:
                ctx.records[own] = record("HEAD")
            return True
        _git(ctx, "fetch", "-q", "--depth=50", "origin", "+refs/heads/%s:%s" % (ref, remote))
        if own and record(remote) != read:
            raise Elsewhere(ref)
        if _git(ctx, "rebase", "-q", remote, check=False).returncode != 0:
            _git(ctx, "rebase", "--abort", check=False)
            raise GitHubError("could not push to %s: someone else changed it at the same time" % ref)
    raise GitHubError("could not push to %s: %s" % (ref, pushed.stderr.strip()[-400:]))


def head_sha(ctx):
    return _git(ctx, "rev-parse", "HEAD").stdout.strip()


# a changeset kept in the pull request's branch

def _inside(path, root):
    p, r = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(root))
    return p == r or p.startswith(r.rstrip(os.sep) + os.sep)


def _rel(path, root):
    if path and "://" not in path and os.path.isabs(path) and _inside(path, root):
        rel = os.path.relpath(os.path.realpath(path), os.path.realpath(root)).replace(os.sep, "/")
        return rel
    return path


def _abs(path, root):
    if path and "://" not in path and not os.path.isabs(path):  # a database URL stays as it is
        return os.path.normpath(os.path.join(root, path))
    return path


def relativize(state, root):
    s = copy.deepcopy(state)
    s["workspace"] = _rel(s["workspace"], root)
    s["sqlite"] = _rel(s.get("sqlite"), root)
    for u in s["units"].values():
        if u["kind"] == "db":
            u["payload"]["database"] = _rel(u["payload"]["database"], root)
    return s


def absolutize(state, root):
    s = copy.deepcopy(state)
    s["workspace"] = _abs(s["workspace"], root)
    s["sqlite"] = _abs(s.get("sqlite"), root)
    for u in s["units"].values():
        if u["kind"] == "db":
            u["payload"]["database"] = _abs(u["payload"]["database"], root)
    return s


def session_digest(session, version=2):
    root, demo = getattr(getattr(session, "ctx", None), "root", None), os.path.join(session.dir, "demo.json")
    out = digest(relativize(session.state, root) if root else session.state, version)
    if version < 2 or not os.path.exists(demo):
        return out
    with open(demo, "rb") as f:  # the demo's pretend world decides where its emails go
        return _hash([out, f.read().decode("utf-8", "replace")])


def _hash(value):
    return sha(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str))[:32]


def _says(u):
    return {k: v for k, v in u["payload"].items() if k not in PROGRESS}


def digest(state, version=2):
    """What the changeset says it will do, independent of where it is and how far it has got: the changes, what is
    discarded, which placeholder stands for which result, and the database and servers it uses."""
    items = []
    for u in sorted(state["units"].values(), key=lambda u: u["n"]):
        items.append([u["id"], u["kind"], u.get("token"), _says(u)])
    if version < 2:
        return _hash(items)
    return _hash([items, sorted(u["n"] for u in state["units"].values() if u["status"] == DISCARDED),
                  [state.get(k) for k in ("workspace", "sqlite", "database", "upstreams", "tokens")]])


def reads_digest(session):
    """What the agent read, as the branch has it. Without it, a change since the rehearsal could be hidden."""
    with open(os.path.join(session.dir, "state.json"), "rb") as f:
        return _hash(json.loads(f.read().decode("utf-8")).get("reads") or [])


def unchanged(session, info):
    """Whether the changeset in the branch is still the one its comment shows."""
    version = info.get("v", 1)
    if session_digest(session, version) != info.get("digest"):
        return False
    begun = any(u["status"] not in (STAGED, CONFLICT, DISCARDED) for u in session.units.values())
    return version < 2 or begun or reads_digest(session) == info.get("reads")  # reads are renewed after each round


def export(session_dir, root, tracked=None):
    """Copy a session into root/.rehearse/<session>, with paths relative to root and no machine-specific files. tracked holds the
    paths that Git keeps: the approval's own checkout has no others, so what was read from others can't be read again there."""
    with open(os.path.join(session_dir, "state.json"), "rb") as f:
        state = json.loads(f.read().decode("utf-8"))
    _no_keys(state, root)  # before anything of it is written where the next commit takes it along
    dest = os.path.join(root, ".rehearse", state["session"])
    os.makedirs(os.path.join(dest, "blobs"), exist_ok=True)
    attrs = os.path.join(root, ".rehearse", ".gitattributes")
    if not os.path.exists(attrs):  # stored byte for byte on every OS, and folded away in the pull request's diff
        atomic_write(attrs, b"* -text linguist-generated=true\n", 0o644)
    source = Store(session_dir)
    if tracked is not None:
        state["reads"] = [r for r in state.get("reads", []) if r["source"] != "file" or _rel(
            os.path.join(state["workspace"], r["path"]), root) in tracked]
    _seal_reads(state, source, dest)
    state = _carry_over(state, dest, root)
    for u in state["units"].values():  # the contents that the changes themselves need, and no others
        for key in ("base_blob", "final_blob") if u["kind"] == "file" else ():
            name = u["payload"].get(key)
            if not name or os.path.exists(os.path.join(dest, "blobs", name)):
                continue
            if os.path.getsize(source.path(name)) <= GITHUB_MAX:
                Store(dest).put_file(source.path(name))
            elif key == "final_blob" and u["status"] in PENDING:
                raise Refusal("A staged file is larger than %d MB, which GitHub doesn't take in a repository. Leave it out, "
                              "or approve this changeset on the computer it was made on." % (GITHUB_MAX // 1048576))
    for name in ("receipt.txt", "demo.json"):
        if os.path.exists(os.path.join(session_dir, name)) and not os.path.exists(os.path.join(dest, name)):
            shutil.copyfile(os.path.join(session_dir, name), os.path.join(dest, name))
    for u in state["units"].values():  # a credential typed into a header would end up in the repository
        if u["kind"] == "web" and u["status"] in PENDING:
            for k, v in (u["payload"].get("headers") or {}).items():
                if k.lower() in SECRET_HEADERS and not SECRET_RE.search(str(v)):
                    raise Refusal("Change %s has a credential typed straight into its %s header, and Rehearse "
                                  "won't commit credentials to the repository. Give the agent the secret with "
                                  "`secrets:` in the workflow, and have it write ${secret:NAME} instead."
                                  % (u["n"], k))
    state["reads"] = [r for r in state.get("reads", []) if not r.pop("private", None) and not any(
        k.lower() in SECRET_HEADERS and not SECRET_RE.search(str(v)) for k, v in (r.get("headers") or {}).items())]
    atomic_write(os.path.join(dest, "state.json"), json.dumps(state, indent=1, ensure_ascii=False).encode("utf-8"),
                 0o644)
    return state["session"], dest


def _no_keys(state, root):
    """Keep keys out of the repository. The agent's own job has noted which changes have one in them; this looks once more at everything that would
    be written there. What stands in the repository anyway is no secret."""
    for uid, u in [x for x in state["units"].items() if x[1].pop("told", None)]:
        if u["status"] in PENDING:
            raise Refusal("Change %s has a key in it, and Rehearse won't commit credentials to the repository. In a web request, have the agent write "
                          "${secret:NAME} instead, and name the secret under `secrets:` in the workflow. Anywhere else, have it leave the key out." % u["n"])
        del state["units"][uid]  # it is discarded, and would only take the key along
        state["tokens"] = {t: i for t, i in state["tokens"].items() if i != uid}
    marks, files = reading.Marks(os.environ), reading.committed(root)
    for name in reading.key_files(root):
        with open(os.path.join(root, name), "rb") as f:
            marks.saw(["files:" + name], f.read().decode("utf-8", "replace"), "files:" + name, words=False)
    reads = [{k: r.get(k) for k in ("url", "headers", "body", "args", "sql", "params")} for r in state.get("reads", []) if not r.get("private")]
    text = json.dumps(dict(state, reads=reads), ensure_ascii=False, default=str)
    found = [k for k in marks.carried(text, None).keys if not reading.no_secret_there(root, files, k)]
    if found:
        raise Refusal("This changeset has %s in it%s, and Rehearse won't commit credentials to the repository. Have the agent write ${secret:NAME} in its web requests "
                      "instead, and leave it out everywhere else." % (found[0].shown(), " that %s" % reading.came_from(found[0].came[0]) if found[0].came else ""))


def _seal_reads(state, source, dest):
    """What the agent read stays out of the repository. A fingerprint of each value goes in, so that approval can still tell
    whether anything has changed, and where."""
    try:
        with open(os.path.join(dest, "state.json"), "rb") as f:
            salt = json.loads(f.read().decode("utf-8")).get("sealed")
    except (OSError, ValueError):
        salt = None
    state["sealed"] = salt = salt or secrets.token_hex(16)
    for r in state.get("reads", []):
        r.pop("rows", None)
        r.pop("blob", None)
        value = r.pop("value", None)
        if r.get("value_blob"):
            value = json.loads(source.blob(r["value_blob"]))
        if r["source"] in ("web", "tool"):
            r["value_blob"] = Store(dest).put_blob(json.dumps(seal(value, salt), ensure_ascii=False))
    for u in state["units"].values():
        for s in u["payload"]["statements"] if u["kind"] == "db" else ():
            if s.get("rows") and not refs_in(s["rows"]):  # its hash is compared; rows with placeholders need them filled in first
                s["rows"] = None


def _carry_over(state, dest, root):
    """The session as it goes into the branch. If it was published there before, whatever has happened since (or was
    discarded) has happened: publishing again must never make it wait for approval a second time."""
    state = relativize(state, root)
    path = os.path.join(dest, "state.json")
    if not os.path.exists(path):
        return state
    with open(path, "rb") as f:
        there = json.loads(f.read().decode("utf-8"))["units"]
    for uid, old in there.items():
        new = state["units"].get(uid)
        if new is None or old["status"] in (STAGED, CONFLICT, FAILED):
            continue
        if _says(new) != _says(old):
            raise Refusal("Change %s was already dealt with on the pull request (%s), and the agent has changed it since, "
                          "so this can't be published as the same changeset. Start the agent with `--new`." % (
                              old["n"], old["status"]))
        state["units"][uid] = old
    return state


def verify_blobs(cdir):
    """Every stored file content must still be what its name says (its hash), and nothing may lead out of the folder."""
    for folder, dirs, files in os.walk(cdir):
        if any(os.path.islink(os.path.join(folder, x)) for x in dirs + files) or os.path.islink(cdir) or os.path.islink(os.path.dirname(cdir)):
            raise Refusal("The changeset's folder `.rehearse/%s/` holds a link to somewhere else, so nothing was done." % os.path.basename(cdir))
    blobs = os.path.join(cdir, "blobs")
    if not os.path.isdir(blobs):
        return
    for name in os.listdir(blobs):
        if file_hash(os.path.join(blobs, name)) != name:
            raise Refusal("The changeset's stored content `%s` was changed after it was published, so nothing "
                          "was applied. Run the agent again to publish a fresh changeset." % name[:12])


def _done(u):
    """What has really happened with a change, as far as anyone knows, or None."""
    return "undone" if u.get("undone") else u["status"] if u["status"] in (APPLIED, UNKNOWN) else None


def _well_formed(state, sid):
    """Whether a changeset has the names and numbers Rehearse gives. They are written into the comment as they are, so one
    that comes from a branch is looked at before any of it is shown."""
    units, tokens = state.get("units"), state.get("tokens")
    if state.get("session") != sid or not isinstance(units, dict) or not isinstance(tokens, dict):
        return False
    return len({u.get("n") for u in units.values()}) == len(units) and all(
        re.fullmatch(r"u\d{1,9}", uid) and u.get("id") == uid and type(u.get("n")) is int and u["n"] > 0 and u.get("kind") in KIND
        and (u.get("status") in EMOJI or u.get("status") == DISCARDED) and (u.get("token") is None or TOKEN_RE.fullmatch(u["token"]))
        for uid, u in units.items()) and all(TOKEN_RE.fullmatch(t) and uid in units for t, uid in tokens.items())


class PRSession(Session):
    """A session that lives in the pull request's branch, and records its progress there as it goes."""

    def __init__(self, ctx, cdir, ref=None):
        self.ctx, self.ref, self.live = ctx, ref, False
        self.has = "unverified"  # the plan, once _command has looked it up; the comment is the same on every plan
        self.folder = _rel(os.path.abspath(cdir), ctx.root)
        self.recorded = {}  # each change's status, as the branch has it
        self.told, self.told_at = None, 0  # what the branch knows about changes outside it, and since when
        self.shared = None  # the budget every agent in the repository shares (repository_budget)
        self.policy = None  # the repository's policy, once it has been read
        self.waiting_since = None  # when the changeset was published
        self.trusted = None  # a checkout of the default branch, for the company's own checks
        self._tmp_home = tempfile.mkdtemp(prefix="rehearse-home-")
        super().__init__(home=self._tmp_home, session_dir=cdir, start_review=False, log=ctx.say,
                         secret_hosts=ctx.secret_hosts, apply_now=False, watch_outside=False,
                         read_tools=(ctx.env.get("REHEARSE_READ_TOOLS") or "").replace(",", " ").split())
        self.recorded = {i: _done(u) for i, u in self.units.items()}

    on_github = True
    not_for_others = ("GITHUB_TOKEN", "ACTIONS_RUNTIME_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_TOKEN")  # the run's own keys to the repository

    def tier(self, wait=True):
        return self.has

    def _database_address(self, given):
        """Only the database that this workflow names itself. The branch can't point its password anywhere else."""
        url = os.environ.get("REHEARSE_DATABASE")
        if url and _same_database(url, self.database):
            return url
        return None if self.database.split("://", 1)[0].lower() in plugins.POSTGRES else self.database

    def whereabouts(self, blob):
        return "%s/blobs/%s" % (self.folder, blob)

    def _governance(self):
        return governance_of(self.policy)

    def rules_version(self):
        return (self.policy or {}).get("version")

    def _ledger(self):
        return budgets.RepositoryLedger(lambda *a, **kw: _git(self.ctx, *a, **kw), ref="refs/rehearse/automatic")

    def _agent(self):
        return None  # what the branch says about that was written by the agent's own run

    def _hold_back(self, ids, seconds, accept, force, tests):
        return {"ids": list(ids), "until": time.time() + seconds, "seconds": seconds}  # the run itself waits: see _give_time()

    def _lacking(self, u, asks, g, now):
        return []  # people approve in comments here, and _command counts them

    def _asked(self, u, verdict, g, now):
        return ["The rule \"%s\" asks for %s%s%s" % (
            r.name, "%d approvals" % r.approvals if r.approvals > 1 else "an approval" if r.approvers else "a person",
            " from " + ", ".join(n.lstrip("@") for n in r.approvers) if r.approvers else "", ": " + r.why.rstrip(".") if r.why else "") for r in verdict.asks]

    def _surroundings(self):
        """A check is run from the default branch. The pull request's own files are the agent's, and never run here."""
        if self.trusted is None:
            folder = tempfile.mkdtemp(prefix="rehearse-checks-")
            ref = "refs/rehearse-default"
            _git(self.ctx, "fetch", "-q", "--depth=1", "origin", "+refs/heads/%s:%s" % (self.ctx.default_branch, ref))
            _git(self.ctx, "worktree", "add", "-q", "--detach", folder, ref)
            self.trusted = folder
        env = hooks.environment(list(self.secrets) + list(self.not_for_others) + ["PGPASSWORD"])
        env["REHEARSE_REPOSITORY"], env["REHEARSE_PULL_REQUEST"] = self.ctx.repo, str(self.pull or "")
        return env, self.trusted

    pull = None

    def _prepare_state(self):
        if not _well_formed(self.state, os.path.basename(self.dir)):
            raise Refusal("The changeset in the branch isn't one that Rehearse wrote, so nothing was done.")
        self.state = absolutize(self.state, self.ctx.root)
        if not _inside(self.state["workspace"], self.ctx.root):
            raise Refusal("This changeset is for a folder outside the repository, so nothing was done.")

    def _only_reads(self, r):
        if r["source"] == "web" and r["method"] not in ("GET", "HEAD", "OPTIONS"):
            raise Refusal("%s is not a way to read" % r["method"])
        if r["source"] == "tool":
            self.upstream(r["server"])
            entry = next((e for e in self.upstream_tools.values() if (e["server"], e["upstream_name"]) == (r["server"], r["tool"])), None)
            if entry is None or not self._is_read_tool(entry, r["args"]):
                raise Refusal("%s isn't marked as a tool that only reads. If it is one, name it in REHEARSE_READ_TOOLS, in the "
                              "approval workflow's env" % r["tool"])

    def save(self, sure=False):
        if self.live and self.ref:
            if self._outside() == self.told and time.time() - self.told_at < 30:
                return  # nothing yet that the branch has to know at once
            self.state["round"] = time.time()  # for another run that looks at this moment
        atomic_write(os.path.join(self.dir, "state.json"), json.dumps(
            relativize(self.state, self.ctx.root), indent=1, ensure_ascii=False).encode("utf-8"), 0o644)
        if self.live and self.ref:
            self.record("Rehearse: progress on changeset %s" % self.state["session"])

    def _in_branch(self, u):
        """Whether a change happens in the branch itself: with the very commit that also records it."""
        return u["kind"] == "file" or u["kind"] == "db" and bool(self.sqlite) and _inside(self.sqlite, self.ctx.root)

    def _outside(self):
        """How far the changes outside the branch are. The branch has to know that before and after each of them, whatever
        happens to this run. The others can wait for the next commit, or a sign of life for another run that looks."""
        return {u["id"]: (u["status"], bool(u.get("undone")), bool(u.get("undoing"))) for u in self.units.values() if not self._in_branch(u)}

    def record(self, message):
        """Put the changeset's state in the branch. If that can't be done after something happened, say what did."""
        if not any(u["status"] in PENDING for u in self.units.values()):  # the links keep working: they name a commit
            shutil.rmtree(os.path.join(self.dir, "pages"), ignore_errors=True)
        try:
            commit_and_push(self.ctx, self.ref, self.persist_paths(), message, own=self.folder)
        except (GitHubError, Elsewhere) as e:
            lost = [u for u in self.units.values() if _done(u) and self.recorded.get(u["id"]) != _done(u) and not self._in_branch(u)]
            if not lost:
                raise
            again = [u for u in lost if not u.get("undone")]
            said = GitHubError("%s This could not be recorded in the branch (%s).%s" % (" ".join("%s %s." % (_no(u["n"]), (
                "was undone" if u.get("undone") else "may or may not have been done" if u["status"] == UNKNOWN else
                "was done (%s)" % _result_line(u) if _result_line(u) else "was done")) for u in lost),
                "another run changed it at the same moment" if isinstance(e, Elsewhere) else _plain(e),
                " Before you approve anything else here, discard %s: `/rehearse discard %s`." % (
                    "it" if len(again) == 1 else "them", " ".join(str(u["n"]) for u in again)) if again else ""))
            said.ours = True
            raise said
        self.recorded = {i: _done(u) for i, u in self.units.items()}
        self.told, self.told_at = self._outside(), time.time()

    def _manifest_note(self, rel):
        pass

    raise_budget = ("raise the budget in `.github/rehearse.json`", True)

    def _budget_across(self):
        return self.shared

    def persist_paths(self):
        root = self.ctx.root
        paths = [os.path.relpath(self.dir, root).replace(os.sep, "/")]
        for u in self.units.values():
            if u["kind"] == "file" and u["status"] in (APPLIED, APPLYING, UNKNOWN):
                paths.append(_rel(os.path.join(self.root, u["payload"]["path"]), root))
        if self.sqlite and _inside(self.sqlite, root):
            paths.append(_rel(self.sqlite, root))
        outbox = os.environ.get("REHEARSE_EMAIL_DIR")
        if outbox and _inside(outbox, root):
            paths.append(_rel(outbox, root))
        return [p for p in paths if p and not os.path.isabs(p)]


# the comment

def _spans(ns):
    out = []
    for n in sorted(set(ns)):
        if out and out[-1][1] == n - 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return out


def _no(n):
    """A change's number in a comment. People see "#1", and GitHub sees nothing to link to."""
    return "#%s%d" % (QUIET, n)


def _names(ns):
    """Change numbers as people read them: "#1, #2, #5", in this order, or "#1 to #60, #62" when there are many."""
    if len(ns) <= 12:
        return ", ".join(_no(n) for n in ns)
    return ", ".join(_no(a) if a == b else "%s%s %s" % (_no(a), "," if b == a + 1 else " to", _no(b)) for a, b in _spans(ns))


def _in_commit(ns):
    """The same for a commit's message, where nothing can be hidden: "changes 1, 2, 5"."""
    return "%s %s" % ("change" if len(ns) == 1 else "changes", _names(ns).replace("#" + QUIET, "")) if ns else "nothing"


def _packed(ns):
    """Change numbers for the marker: a list, or "1-60 62-62" when there are many, which takes little room."""
    ns = sorted(set(ns))
    return ns if len(ns) <= 50 else " ".join("%d-%d" % tuple(x) for x in _spans(ns))


def _numbers(packed):
    if not isinstance(packed, str):
        return list(packed or [])
    return [n for a, b in re.findall(r"(\d{1,9})-(\d{1,9})", packed) for n in range(int(a), min(int(b), int(a) + 99999) + 1)]


def _uses(info):
    """{change number: the numbers of the changes it uses}, from a marker."""
    return {**{n: [] for n in _numbers(info.get("all"))}, **{int(k): v for k, v in (info.get("deps") or {}).items()}}


def _marker(info):
    raw = base64.b64encode(json.dumps(info, separators=(",", ":")).encode("utf-8")).decode("ascii")
    return "<!-- rehearse:changeset %s -->" % raw


def read_marker(body):
    """What a changeset comment says about itself. It always comes first; anywhere else, someone is only quoting one."""
    m = MARK_RE.match((body or "").lstrip())
    if not m:
        return None
    try:
        return json.loads(base64.b64decode(m.group(1)).decode("utf-8"))
    except (ValueError, TypeError):
        return None


def _list_in(body):
    """(start, end) of the changeset's own list in its comment. The rest of the comment holds text that the agent wrote,
    and text that looks like a ticked box must never count as one. The list lies between two marks that name the
    changeset's digest, which the agent can't know while it writes, since its own text is part of what is digested."""
    info = read_marker(body) or {}
    if info.get("v", 1) < 2:  # posted by Rehearse 0.3.4 or older: its list came before the details
        end = body.find("<details>")
        return 0, len(body) if end < 0 else end
    start, end = (body.find(mark % info.get("digest")) for mark in (LIST_START, LIST_END))
    return (start, end) if 0 <= start < end else (0, 0)


def ticks(body):
    """{change number: ticked} from the changeset's own list."""
    body = body or ""
    start, end = _list_in(body)
    out = {}
    for m in TICK_RE.finditer(body, start, end):
        out.setdefault(int(m.group(2)), m.group(1).lower() == "x")
    return out


def parse_command(body):
    m = CMD_RE.search(FENCED_RE.sub("", body or ""))  # an example in a code block isn't a command
    if not m:
        return None
    words = m.group(1).replace(",", " ").split()
    verb = words[0].lower() if words else "help"
    rest = [w.lower() for w in words[1:]]
    return {"verb": verb, "numbers": [int(w.lstrip("#")) for w in rest if w.lstrip("#").isdigit()],
            "all": "all" in rest, "anyway": "anyway" in rest, "text": m.group(1).strip()}


def _fence(text, lang=""):
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    ticks_ = "`" * max(3, longest + 1)
    return "%s%s\n%s\n%s" % (ticks_, lang, text.rstrip("\n"), ticks_)


def _short(v, n=120):
    t = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    t = " ".join(t.split())  # on one line, so that it can't start a line of its own
    return t if len(t) <= n else t[:n] + "…"


def _html(text):
    return html.escape(text, quote=False)


def _markdown(text):
    return re.sub(r"([\\`*_~\[\]|])", r"\\\1", _html(text))


def _marked(word, escape):
    """A word in which GitHub finds nobody to notify, no issue or commit to link to, no formula and no emoji. An address in it isn't a
    link, because GitHub would make one of its first half."""
    ends = {m.end() for r in (LOUD_RE, LINK_RE) for m in r.finditer(word)}
    if LOUD_RE.search(word):
        ends |= {m.end() for m in re.finditer("@", word)}  # nor is an email address
    for m in HEX_RE.finditer(word):
        ends |= set(range(m.start() + 6, m.end(), 6))  # what is left between two marks is too short for a commit
    at = [0] + sorted(ends) + [len(word)]
    return QUIET.join(escape(word[a:b]) for a, b in zip(at, at[1:]))


def _plain(text):
    """Text from the agent or a service, shown exactly as it is, letter for letter: nothing in it formats, hides, notifies someone or links
    to an issue. What stays a link is an address that GitHub shows in full."""
    words = str(text).split()
    out = [w if ADDRESS_RE.fullmatch(w) and not LOUD_RE.search(w) and not SHORT_RE.search(w) else _marked(w, _markdown) for w in words]
    start = re.fullmatch(r"(\d*)([#+=:-]+|[.)])", words[0]) if words else None
    if start:  # at the start of a line this would make a heading, a list or a rule
        out[0] = start.group(1) + "\\" + _marked(start.group(2), _markdown)
    return " ".join(out)


def _linked(text):
    """The same for what a service gave back. If that is an address, it is a link to exactly there, also when it is an issue's."""
    shown = _plain(text)
    link = shown != text and re.match("https?://", text) and ADDRESS_RE.fullmatch(text) and not SHORT_RE.search(text) and ")" not in text
    return "[%s](%s)" % (shown, text) if link else shown


def _trouble(e, most=500):
    """What a GitHubError says, in a comment."""
    return str(e) if e.ours else _plain(str(e)[:most])


def _code(text):
    """The same in a code mark, whatever backticks it holds."""
    text = " ".join(str(text).split())
    mark = "`" * (max((len(m) for m in re.findall(r"`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return mark + pad + text + pad + mark


def _label(u):
    d = u["detail"]
    if u["kind"] == "web":
        p = urllib.parse.urlsplit(d["url"])
        text = "%s %s" % (d["method"], p.path or "/")
    elif u["kind"] == "email":
        text = "Email to %s" % ", ".join(d["to"])[:30]
    elif u["kind"] == "tool":
        text = d["tool"]
    elif u["kind"] == "db":
        text = "Database: " + u["title"]
    else:
        text = u["title"]
    text = "#%d %s" % (u["n"], " ".join(text.split()))
    if len(text) > 42:
        text = text[:41] + "…"
    return text.replace("%", "#37;").replace('"', "#quot;").replace("<", "#lt;").replace(">", "#gt;")


def _graph(units):
    if not 2 <= len(units) <= 40:
        return ""
    lines = ["```mermaid", "flowchart LR"]
    for u in units:
        lines.append('  %s["%s"]' % (u["id"], _label(u)))
    for u in units:
        for d in u["deps"]:
            if any(x["id"] == d for x in units):
                lines.append("  %s --> %s" % (d, u["id"]))
    groups = {}
    for u in units:
        cls = {APPLIED: "done", SKIPPED: "skipped", CONFLICT: "stopped", FAILED: "stopped",
               UNKNOWN: "stopped"}.get(u["status"], "waiting")
        groups.setdefault(cls, []).append(u["id"])
    lines += ["  classDef waiting fill:#F7F0E1,stroke:#B97A12,color:#14201C",
              "  classDef done fill:#DFF0E5,stroke:#137347,color:#14201C",
              "  classDef stopped fill:#F6E2DF,stroke:#B0342B,color:#14201C",
              "  classDef skipped fill:#EEF1EF,stroke:#8A9590,color:#5B6864,stroke-dasharray:4 3"]
    for cls, ids in groups.items():
        lines.append("  class %s %s" % (",".join(ids), cls))
    lines.append("```")
    return "\n".join(lines)


def _result_line(u, width=80, fields=3):
    r = u.get("result")
    if u["status"] == SKIPPED:
        return _plain(u.get("error") or "Skipped.") if fields == 3 else "skipped"
    if r is None or not fields:
        return ""
    if isinstance(r, dict):
        keys = [k for k in ("id", "number", "url", "html_url", "location", "message_id", "path", "changes")
                if k in r]
        if keys:
            return ", ".join("%s %s" % (k, _linked(_short(r[k], width))) for k in keys[:fields])
    return _plain(_short(r, width + 20))


def _details(u, resolved, starts):
    d = u["detail"]
    out = []
    if u["kind"] == "file":
        out.append("%s %s%s" % ({"create": "Creates", "edit": "Edits", "delete": "Deletes"}[d["action"]], _code(d["path"]), "".join(
            ", %s %s" % (word, _code(d[k])) for k, word in (("from", "a copy of"), ("to", "moved to")) if d.get(k))))
        out += ["%s: %s" % (word, _plain(d[k])) for k, word in (("was", "Before"), ("now", "Now")) if d.get(k)]
        if d.get("diff"):
            out.append(_fence(d["diff"], "diff"))
    elif u["kind"] == "db":
        out.append("One transaction on %s. Reads are replayed too: if any answer differs, nothing is committed."
                   % _code(d["database"]))
        sql = []
        for s in d["statements"]:
            line = s["sql"].strip()
            if s.get("params"):
                line += "  -- with %s" % json.dumps(s["params"], ensure_ascii=False, default=str)
            line += "  -- %s" % ("change, %s row(s)" % s.get("rowcount") if s["kind"] == "write" else "read")
            sql.append(line)
        out.append(_fence("\n".join(sql), "sql"))
    elif u["kind"] == "web":
        lines = ["%s %s" % (d["method"], d["url"])] + ["%s: %s" % (k, v) for k, v in (d.get("headers") or {}).items()]
        if d.get("body") not in (None, ""):
            lines += ["", d["body"] if isinstance(d["body"], str) else json.dumps(d["body"], indent=2,
                                                                                    ensure_ascii=False)]
        out.append(_fence("\n".join(lines), "http"))
        if d.get("accept_status"):
            out.append("Also counts as done if the answer is HTTP %s." % _plain(" or ".join(map(str, d["accept_status"]))))
    elif u["kind"] == "email":
        head = "**To:** %s" % _plain(", ".join(d["to"]))
        if d.get("cc"):
            head += "  \n**Cc:** %s" % _plain(", ".join(d["cc"]))
        if d.get("bcc"):
            head += "  \n**Bcc:** %s" % _plain(", ".join(d["bcc"]))
        out.append(head + "  \n**Subject:** %s" % _plain(d["subject"]))
        out.append(_fence(d["body"]))
    else:
        out.append("%s on %s%s" % (_code(d["tool"]), _plain(d["server"]), (
            ", which is started with " + _code(" ".join(starts[d["server"]]))) if d["server"] in starts else ""))
        out.append(_fence(json.dumps(d["args"], indent=2, ensure_ascii=False), "json"))
    if d.get("when"):
        cond = u.get("condition")
        out.append("Only if %s%s" % (_code(d["when"]), (": it held." if cond["held"] else ": it did not hold.")
                                       if cond else ". Checked with the real values when its turn comes."))
    if u.get("read") and u["status"] in PENDING:
        out.append("This only reads, and nothing is changed by it. It waits because %s." % _plain("; and because ".join(u["read"])))
    if u.get("carries"):
        out.append("Has something from: %s." % _plain(", ".join(u["carries"])))
    back = u.get("undo") or {}
    if u["kind"] != "file" and back.get("can"):
        out.append("`/rehearse undo %d` would take it back: %s." % (u["n"], _code(back.get("how") or back.get("what") or "")))
    elif back.get("why"):
        out.append("It can't be undone%s: %s." % (" afterwards" if u["status"] in PENDING else "", _plain(back["why"].rstrip("."))))
    filled = sorted({r for r in refs_in(d) if r in resolved})
    if filled:
        out.append("Placeholders filled in: " + ", ".join("%s = %s" % (_code(r), _code(_short(resolved[r], 80)))
                                                          for r in filled))
    if u.get("token") and u["status"] in PENDING:
        out.append("Later changes use its result as `%s`." % u["token"])
    if u.get("result") is not None:
        out.append("**Result**\n" + _fence(json.dumps(u["result"], indent=2, ensure_ascii=False, default=str),
                                           "json"))
    if u.get("error") and u["status"] != SKIPPED:
        out.append("**%s**" % _plain(u["error"]))
    return "\n\n".join(out)


def _tidy(u, root):
    """A change as people see it here: paths as they are in the repository, and its kind only once."""
    if u["kind"] == "db" and root:
        u["detail"] = dict(u["detail"], database=_rel(u["detail"]["database"], root))
    kind = KIND.get(u["kind"], "")
    if u["title"].startswith(kind + ": "):
        u["title"] = u["title"][len(kind) + 2:]
    return u


def _title(u, width):
    """A title in the list. A file's name is at the end of its path, so a long one loses its middle."""
    t = " ".join(u["title"].split())
    if u["kind"] == "file" and len(t) > width:
        return t[:width // 4] + "…" + t[width // 4 - width:]
    return _short(t, width)


def _pieces(session, ticked):
    """What every changeset comment shows: (what the session holds, the diagram, a function that gives the list and what is
    done for a width of titles, the waiting changes in full, the done ones in full)."""
    ch = session.changes()
    root = getattr(getattr(session, "ctx", None), "root", None)
    units = [_tidy(u, root) for u in ch["units"]]
    pend = [u for u in units if u["status"] in PENDING]
    done = [u for u in units if u["status"] in (APPLIED, SKIPPED, APPLYING)]
    by_id = {u["id"]: u for u in units}

    def lists(width):
        rows, finished = [], []
        for u in pend:
            uses = [by_id[d]["n"] for d in u["deps"] if d in by_id]
            rows.append("- [%s] **%s %s:** %s %s%s" % (
                "x" if ticked.get(u["n"], True) else " ", _no(u["n"]), KIND.get(u["kind"], u["kind"]),
                _plain(_title(u, width)), EMOJI.get(u["status"], ""), " (uses %s)" % _names(uses) if uses else ""))
        for u in done:
            line = "- %s **%s %s:** %s" % (EMOJI.get(u["status"], ""), _no(u["n"]), KIND.get(u["kind"], u["kind"]),
                                           _plain(_title(u, width)))
            if (u.get("undo") or {}).get("undone"):
                line = "- ↩️ **%s %s:** ~~%s~~ undone" % (_no(u["n"]), KIND.get(u["kind"], u["kind"]), _plain(_title(u, width)))
            res = _result_line(u, *{90: (80, 3), 40: (40, 1)}.get(width, (0, 0)))
            finished.append(line + (" → " + res if res else ""))
        return visible("\n".join(rows)), visible("\n".join(finished))

    def full(u):
        return visible("<details><summary>%s %s</summary>\n\n%s\n\n</details>" % (
            _no(u["n"]), " ".join(_marked(w, _html) for w in _short(u["title"], 100).split()),
            _details(u, ch["resolved"], session.upstream_cmds)))
    return ch, visible(_graph(units)), lists, {u["n"]: full(u) for u in pend}, {u["n"]: full(u) for u in done}


def _bare(text):
    """A comment's lines without their boxes and spaces, which can change without changing what it says, and without the marks that show
    nothing. Rehearse 0.3.10 and older had fewer of those, and their lists are as good as they were."""
    text = re.sub(r"^- \[[ xX]\] (?=\*\*#)", "- ", text.replace("\r\n", "\n").replace("\r", "\n"), flags=re.M)
    text = re.sub(r"(#|GH-|@|\$|:|www|/|[0-9a-f]{6}){0}|{0}(?=”)".replace("{0}", MARKS), r"\1", text, flags=re.I)
    return "\n".join(x for x in ("".join(line.split()) for line in text.split("\n")) if x)


def shows(body, session):
    """Whether a changeset comment shows exactly what is in the branch: the whole list, what is done, and every change in
    full, with nothing around them that could hide or imitate them. Everyone with write access can edit a comment."""
    info = read_marker(body) or {}
    if info.get("v", 1) < 2:  # posted by Rehearse 0.3.4 or older, where the agent's text could look like the list
        return False
    whole = _bare(MARK_RE.sub("", body, count=1))
    _, graph, lists, waiting, done = _pieces(session, {})
    pieces = next((p for p in ([_bare(x) for x in (graph,) + lists(w)] for w in WIDTHS) if all(x in whole for x in p)), None)
    if pieces is None:
        return False
    rest = whole
    for piece in pieces:
        rest = rest.replace(piece, "", 1)
    elsewhere = set()  # the waiting changes that didn't fit, which have to be on the pages it links to
    for n, piece in list(waiting.items()) + list(done.items()):
        if _bare(piece) in rest:
            rest = rest.replace(_bare(piece), "", 1)
        elif n in waiting:
            elsewhere.add(n)
        elif not elsewhere and len(body) + len(piece) + 600 <= MAX_COMMENT:
            return False  # there was room for it
    for mark in (LIST_START, LIST_END):
        rest = rest.replace(_bare(mark % info.get("digest")), "", 1)
    ours = session.ctx.server + "/" + session.ctx.repo
    links = re.findall(r"(?<!\\)\]\(([^)]*)\)", rest) + re.findall(r"^[>*+.)\d-]*(\[[^\]\n]+\]:)", rest, re.M)  # [text](to), and [1]: to
    pages = [re.fullmatch(re.escape("%s/blob/" % ours) + r"([0-9a-f]{40})/" + re.escape(session.folder) + r"/pages/(\d+)\.md", x)
             for x in links]
    if not all(p or x.startswith((ours + "/actions/runs/", SITE, PORTAL) + tuple(CHECKOUT.values())) for p, x in zip(pages, links)):
        return False  # a link that Rehearse didn't put there
    texts = [_at(session.ctx, p.group(1), "%s/pages/%s.md" % (session.folder, p.group(2))) for p in pages if p]
    if (elsewhere or texts) and not elsewhere <= {n for ns in _read_pages(texts, session) or [] for n in ns}:
        return False
    rest = re.sub(r"<sub>[^<]*</sub>", "", rest)
    return "<" not in rest and not re.search(r"[-+*.)]\[[xX]?\]", rest)


# the pages that show every change in full, when that is more than a comment can hold

PAGE_HEAD = "This page shows changes of `%s` in full, as the agent asked for them. They are approved on the pull request.\n\n"


def _in_full(session):
    """{change number: all of it}: what the agent asked for, which stays the same whatever has happened since."""
    out = {}
    for u in sorted(session.units.values(), key=lambda u: u["n"]):
        v = _tidy({"n": u["n"], "kind": u["kind"], "title": session._title(u), "detail": session._detail(u), "token": u["token"],
                   "status": STAGED, "undo": session.undo_outlook(u)}, session.ctx.root)
        out[u["n"]] = visible("## #%d %s: %s\n\n%s" % (u["n"], KIND.get(u["kind"], u["kind"]), _plain(_short(v["title"], 100)),
                                                       _details(v, {}, session.upstream_cmds)))
    return out


def _read_pages(texts, session):
    """The numbers of the changes that each of these pages shows in full, or None if any of them shows something else."""
    head, full, out = _bare(PAGE_HEAD % session.folder), [(n, "\n" + _bare(x)) for n, x in _in_full(session).items()], []
    for text in texts:
        text, at, ns = _bare(text or ""), len(head), []
        for n, piece in full:  # in the order of their numbers, as they were written
            if text.startswith(piece, at):
                at += len(piece)
                ns.append(n)
        if not ns or not text.startswith(head) or at != len(text):
            return None
        out.append(ns)
    return out


def _at(ctx, sha_, path):
    """A file as it was in a commit, or None."""
    for fetch in (False, True):
        if fetch:
            _git(ctx, "fetch", "-q", "--depth=1", "origin", sha_, check=False)
        r = _git(ctx, "show", "%s:%s" % (sha_, path), check=False)
        if r.returncode == 0:
            return r.stdout
    return None


def _pages(session):
    """The pages in the changeset's folder. They are written if there are none yet, or if a waiting change isn't on them.
    Returns the numbers of the changes on each."""
    folder, texts = os.path.join(session.dir, "pages"), []
    while os.path.exists(os.path.join(folder, "%d.md" % (len(texts) + 1))):
        with open(os.path.join(folder, "%d.md" % (len(texts) + 1)), encoding="utf-8", errors="replace") as f:
            texts.append(f.read())
    waiting, pages = [u["n"] for u in sorted(session.units.values(), key=lambda u: u["n"]) if u["status"] in PENDING], _read_pages(texts, session)
    if pages and set(waiting) <= {n for ns in pages for n in ns}:
        return pages
    full, pages, size = _in_full(session), [], 0
    for n in waiting:
        if not pages or size + len(full[n]) > MAX_PAGE:
            pages.append([])
            size = 0
        pages[-1].append(n)
        size += len(full[n])
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder)
    for k, ns in enumerate(pages, 1):
        text = PAGE_HEAD % session.folder + "\n\n".join(full[n] for n in ns) + "\n"
        atomic_write(os.path.join(folder, "%d.md" % k), text.encode("utf-8"), 0o644)
    return pages


def compose(session, ticked, info):
    """The changeset comment. What doesn't fit in it is linked: pages in the branch, at the very commit that holds them, so
    that what a link shows can't change afterwards."""
    body, complete = render(session, ticked, info)
    if not complete:
        ctx, pages = session.ctx, _pages(session)
        try:
            commit_and_push(ctx, session.ref, [session.folder + "/pages"], "Rehearse: every change in full", own=session.folder)
        except Elsewhere:
            return body  # another run is at work here, and writes the comment after this one
        links = ["[%s](%s/%s/blob/%s/%s/pages/%d.md)" % (
            "#%d" % ns[0] if len(ns) == 1 else "#%d to #%d" % (ns[0], ns[-1]), ctx.server, ctx.repo, head_sha(ctx), session.folder, k)
            for k, ns in enumerate(pages, 1)]
        body, _ = render(session, ticked, dict(info, pages=links))
    return body


def _more(lines, what="more", most=10):
    """The first of these lines, and how many there are beyond them."""
    return lines[:most] + (["%s and %d %s" % (re.match(r"[>\s-]*", lines[most]).group(0).rstrip(), len(lines) - most, what)]
                           if len(lines) > most else [])


def render(session, ticked, info):
    """(the changeset comment, whether it shows every waiting change in full)."""
    ch, graph, lists, waiting, done = _pieces(session, ticked)
    units = ch["units"]
    pend = [u for u in units if u["status"] in PENDING]
    by_id = {u["id"]: u for u in units}
    marker = dict(info.get("marker") or {})
    marker.update({"sid": ch["session"], "digest": session_digest(session), "reads": reads_digest(session), "v": 2,
                   "deps": {str(u["n"]): [by_id[d]["n"] for d in u["deps"] if d in by_id] for u in units
                            if len(units) <= 50 or u["deps"]},
                   "pending": _packed([u["n"] for u in pend])})
    if len(units) > 50:
        marker["all"] = _packed([u["n"] for u in units])
    if marker.get("approved"):
        marker["approved"] = {who: _packed(ns) for who, ns in marker["approved"].items()}
    parts = [_marker(marker)]
    if pend:
        parts.append("### Rehearse: the agent wants to make %d change%s" % (len(pend), "" if len(pend) == 1 else "s"))
        parts.append("Nothing has happened for real yet. Tick what should happen, then comment `/rehearse apply`. "
                     "Unticking a change also unticks everything that uses its result.")
    else:
        parts.append("### Rehearse: done")
        parts.append("Everything in this changeset has been dealt with. The receipt is below and in "
                     "`.rehearse/%s/receipt.txt`." % ch["session"])
    if info.get("note"):
        parts.append("> " + info["note"])
    if info.get("licence"):
        parts.append("> [!NOTE]\n> " + info["licence"])
    checks = info.get("checks")
    if checks is not None and pend:
        drift, problems = checks.get("drift") or [], dict(checks.get("units") or {})
        setup = {uid: p for uid, p in problems.items() if p.get("type") == "setup"}
        problems = {uid: p for uid, p in problems.items() if uid not in setup}
        if not drift and not problems and not checks.get("partly"):
            parts.append("✅ Checked: nothing the agent read or changed has moved since the rehearsal.")
        if setup:
            parts.append("\n".join(["> [!NOTE]\n> **Before these can be applied:**"] + _more(
                ["> - %s: %s" % (_no(by_id[uid]["n"]), _plain(p["message"])) for uid, p in setup.items() if uid in by_id])))
        if drift or problems:
            lines = ["> [!WARNING]\n> **Something changed since the rehearsal.** Nothing will be applied until you "
                     "look. Comment `/rehearse apply anyway` to apply regardless."]
            moved = []
            for d in drift:
                moved.append(">\n> - %s: %s" % (_plain(_short(d["what"], 80)), _plain(d["message"])) + "".join(
                    "\n>   - %s: %s" % (_plain(path), "changed" if then is None and now is None else "%s then, %s now" % tuple(
                        "something else" if x is None else "“%s%s”" % (_plain(_short(x, 60)), QUIET) for x in (then, now)))
                    for path, then, now in (d.get("diffs") or [])[:3]))
            lines += _more(moved, "more that the agent read")
            lines += _more([">\n> - %s: %s" % (_no(by_id[uid]["n"]), _plain(p["message"])) for uid, p in problems.items() if uid in by_id],
                           "more changes")
            parts.append("\n".join(lines))
        if checks.get("outside"):
            parts.append("> [!CAUTION]\n> %d file(s) changed outside Rehearse while the agent worked: %s. Those "
                         "changes are already real and not part of this changeset." % (
                             len(checks["outside"]), ", ".join(_plain(o["path"]) for o in checks["outside"][:8])))
    noted, kinds = session.standing_out() if len(pend) > 1 else ({}, [])
    if len(kinds) and len(pend) > 9:
        parts.append("\n".join(["**In short:**\n"] + _more(["- " + _plain(x) for x in kinds], "more kinds of change", 8)))
    if noted:
        parts.append("\n".join(["**Look closely:**\n"] + _more(["- %s: %s." % (_names(ns), _plain(x)) for x, ns in _by_text(noted)], "more notes", 12)))
    ruled = session.rule_lines()
    if ruled:
        parts.append("\n".join(["**Rules:**\n"] + _more(["- %s: %s." % (_names(ns), _plain(x)) for x, ns in _by_text(ruled)], "more", 12)))
    if info.get("approvals") is not None:
        need, have = info["approvals"]
        parts.append("**Approvals:** %d of %d needed%s." % (len(have), need, (": " + ", ".join(
            "@" + h for h in sorted(have))) if have else ""))
    for names, ks in _by_owner(info.get("owners") or []):
        parts.append("**%s** still need%s one of %s code owners: %s." % (_names(ks), *(("s", "its") if len(ks) == 1 else ("", "their")), names))
    if ch.get("across"):
        parts.append(re.sub(r"^(Budget across agents:)", r"**\1**", ch["across"]))
    if graph:
        parts.append(graph)
    if ch["taken_back"]:
        parts.append("\n".join(["**The agent took back:**\n"] + _more(["- %s %s: %s" % (_no(x["n"]), _plain(_short(x["title"], 120)), _plain(x["why"])) for x in ch["taken_back"]],
                                                                    "more that it took back", 8)))
    receipt = info.get("receipt") or []
    if len(receipt) > 40:  # the list above says what became of each
        receipt = ["Each change is in `.rehearse/%s/receipt.txt`." % ch["session"], receipt[-1]]
    pages = ["**Not everything fits here.** Every waiting change in full: %s." % ", ".join(info["pages"])] if info.get("pages") else []
    footer = ("<sub>Commands: `/rehearse apply` (the ticked changes), `/rehearse apply 1 3`, `/rehearse apply anyway`, "
              "`/rehearse approve`, `/rehearse discard 2`, `/rehearse check`. They work from the GitHub mobile app "
              "too. [Rehearse](%s) %s</sub>" % (SITE, __version__))
    left_out = "<sub>Not every change that is done fits here in full. They are in `.rehearse/%s/`.</sub>" % ch["session"]
    for width in WIDTHS:
        rows, finished = lists(width)
        name = marker["digest"]
        top = parts + (["%s\n\n%s\n\n%s" % (LIST_START % name, rows, LIST_END % name)] if rows else []) + (
            ["**Done**\n\n" + finished] if finished else []) + (["**Receipt**\n\n" + "\n".join("- " + r for r in receipt)] if receipt else [])
        top = [visible(p) for p in top + pages]
        room = MAX_COMMENT - len("\n\n".join(top + [left_out, footer]))
        if room >= 0:
            break
    details = []
    for text in list(waiting.values()) + list(done.values()):
        room -= len(text) + 2
        if room < 0:
            break
        details.append(text)
    rest = [left_out] if len(waiting) <= len(details) < len(waiting) + len(done) else []
    return "\n\n".join(top + details + rest + [footer]), len(details) >= len(waiting)


def _by_text(lines):
    """[(what is said, the numbers it is said about)]"""
    out = {}
    for n in sorted(lines):
        for x in lines[n]:
            out.setdefault(x, []).append(n)
    return list(out.items())


def _by_owner(owners):
    """[(who can approve, the numbers of the files that wait for one of them)]"""
    out = {}
    for n, names in owners:
        out.setdefault(names, []).append(n)
    return list(out.items())


def retick(body, ticked, note=None):
    """Change only the boxes (and the note) of a changeset comment."""
    def box(m):
        n = int(m.group(2))
        return "- [%s]%s" % ("x" if ticked.get(n, m.group(1).lower() == "x") else " ", m.group(0)[5:])
    start, end = _list_in(body)
    body = body[:start] + TICK_RE.sub(box, body[start:end]) + body[end:]
    body = re.sub(r"\n\n> (Unticking|Ticking|Also)[^\n]*", "", body)
    if note:
        body = re.sub(r"(Unticking a change also unticks everything that uses its result\.)",
                      r"\1\n\n> " + note.replace("\\", "\\\\"), body, count=1)
    return body


# licences

COMPANIES = "Rehearse is free for noncommercial use. Companies [need a plan](%s#pricing), on public repositories too." % SITE


def licence_text(problem):
    if problem not in ("no key", "not valid"):
        return ("This repository's Rehearse Enterprise licence can't be used, so changes can be reviewed here but "
                "not applied. %s" % problem)
    links = []
    if CHECKOUT.get("pro"):
        links.append("[Pro](%s)" % CHECKOUT["pro"])
    if CHECKOUT.get("team"):
        links.append("[Team](%s)" % CHECKOUT["team"])
    if problem == "not valid":  # most likely a customer whose key has changed
        return ("This repository has a licence key that isn't valid, so changes can be reviewed here but not applied. Copy the "
                "key from [your customer portal](%s) into the repository secret `REHEARSE_LICENSE_KEY` again: a change of plan gives a "
                "new key. If your plan has ended, here is %s. What is free on public repositories works again once that secret is deleted."
                % (PORTAL, " and ".join(links) or SITE))
    trial = (" Start a 14-day free trial of %s, then" % " or ".join(links)) if links else " Get a licence at %s, then" % SITE
    return ("This private repository has no licence key, so changes can be reviewed here but not applied.%s add the key as the "
            "repository secret `REHEARSE_LICENSE_KEY`." % trial)


# policies

def load_policy(ctx, base_ref):
    """The approval policy. It comes from the base branch, so a pull request can't change its own rules, and from the
    default branch as well, so that pointing the pull request at another branch doesn't loosen them."""
    found = [p for p in (_policy_on(ctx, r) for r in dict.fromkeys([base_ref, ctx.default_branch])) if p]
    if len(found) < 2:
        if found and "governance" in found[0] and not _policy_on(ctx, ctx.default_branch):
            found[0]["governance"] = _only_stricter(found[0]["governance"])
        return found[0] if found else None
    mine, main = found
    out = dict(main, **mine)
    out["version"] = "+".join(dict.fromkeys(p["version"] for p in (mine, main) if p.get("version")))
    if "governance" in mine or "governance" in main:
        out["governance"] = _both(mine.get("governance") or rules.Governance(), main.get("governance") or rules.Governance())
    if approval_rules(mine) or approval_rules(main):  # the stricter of the two, each time
        out["required_approvals"] = max(int(p.get("required_approvals") or 1) for p in found)
        kinds = [p.get("required_approvals_for") or {} for p in found]
        out["required_approvals_for"] = {k: max(int(x.get(k) or 0) for x in kinds) for k in {**kinds[0], **kinds[1]}}
        lists = [p["approvers"] for p in found if p.get("approvers")]
        out["approvers"] = lists[0] if lists else []
        if len(lists) == 2 and sorted(lists[0]) != sorted(lists[1]):
            if any("/" in a for a in lists[0] + lists[1]):  # who is in a team is known only when somebody approves
                out["also"] = lists[1]
            else:
                out["approvers"] = [a for a in lists[0] if a in lists[1]]
        if lists and not out["approvers"]:
            raise Refusal("`.github/rehearse.json` on %s and on %s name no approver in common, so nobody can approve here."
                          % (base_ref, ctx.default_branch))
        out["code_owners"] = any(p.get("code_owners") for p in found)
    limits = [p["budgets"] for p in found if p.get("budgets")]
    if len(limits) == 2 and all(isinstance(x, dict) for x in limits):  # every limit counts
        out["budgets"] = {k: ", ".join(str(x[k]) for x in limits if k in x) for k in {**limits[0], **limits[1]}}
    return out


def _only_stricter(g):
    """What a branch may add by itself. Anyone who can push can make a branch and aim a pull request at it, so only the default branch
    lets anything happen without a person, names who may stand in, or says which programs run."""
    return rules.Governance(rules=[r for r in g.rules if r.do != "allow"])


def _both(mine, main):
    """The rules of the base branch and of the default branch together: what asks or blocks counts from both, and what allows only
    where both say exactly the same."""
    same = lambda a, b: [r for r in a if any(r.source == x.source for x in b)]  # noqa: E731
    strict = [r for r in main.rules if r.do != "allow"]
    strict += [r for r in mine.rules if r.do != "allow" and not any(r.source == x.source for x in strict)]
    return rules.Governance(rules=strict + same([r for r in main.rules if r.do == "allow"], mine.rules), grants=same(main.grants, mine.grants),
                            escalate=main.escalate if main.escalate == mine.escalate else [], hooks=main.hooks, judge=main.judge, policies=main.policies)


def _policy_on(ctx, base_ref):
    path = "/repos/%s/contents/.github/rehearse.json?ref=%s" % (ctx.repo, urllib.parse.quote(base_ref))
    found = ctx.gh.request("GET", path, ok404=True)
    if not found:
        return None
    try:
        policy = json.loads(base64.b64decode(found["content"]).decode("utf-8"))
    except (ValueError, KeyError, TypeError):
        raise Refusal("`.github/rehearse.json` on %s isn't valid JSON, so nothing was applied." % base_ref)
    return _checked(policy, "`.github/rehearse.json` on %s" % base_ref)


POLICY_KINDS = {"files": "file", "sql": "db", "web": "web", "email": "email", "tools": "tool"}


def _checked(policy, where):
    """The policy, or a Refusal: a rule that is misspelt must never pass for no rule."""
    def number(v):
        return isinstance(v, int) and not isinstance(v, bool) and v >= 0
    if not isinstance(policy, dict):
        raise Refusal("%s must hold a JSON object." % where)
    out = {k: v for k, v in policy.items() if k[:1] not in ("$", "_", "/")}  # those are notes
    if "tests" in out:
        raise Refusal("%s: `tests` works where Rehearse runs on a computer. On a pull request, make your test workflow a required check, so nothing was applied." % where)
    version = rules.version_of(policy)
    ours = {k: out.pop(k) for k in ("rules", "grants", "escalate", "hooks", "judge", "wait", "policy") if k in out}
    wrong = sorted(set(out) - {"approvers", "code_owners", "required_approvals", "required_approvals_for", "budgets"})
    if wrong:
        raise Refusal("%s has `%s`, which isn't a setting, so nothing was applied. The settings are `approvers`, `code_owners`, "
                      "`required_approvals`, `required_approvals_for`, `budgets`, `rules`, `grants`, `escalate`, `hooks`, `judge`, `wait` and `policy`." % (
                          where, _short(wrong[0], 40)))
    if ours:
        try:
            grants = rules.read(ours.pop("grants", []), True)
            out["governance"] = rules.Governance(grants=grants, **rules.settings(ours, where))
        except rules.RuleError as e:
            raise Refusal("%s, so nothing was applied." % str(e).rstrip("."))
        if out["governance"].wait > LONGEST_WAIT:
            raise Refusal("%s: `wait` can be at most 1h on GitHub, because the approval's run lasts that long, so nothing was applied." % where)
    if not isinstance(out.get("code_owners", False), bool):
        raise Refusal("%s: `code_owners` must be true or false." % where)
    people, kinds = out.get("approvers") or [], out.get("required_approvals_for") or {}
    if not isinstance(people, list) or not all(isinstance(a, str) and a.strip("@ ") for a in people):
        raise Refusal("%s: `approvers` must be a list of GitHub names, such as `[\"alice\", \"@acme/payments\"]`." % where)
    if not number(out.get("required_approvals") or 0) or not isinstance(kinds, dict) or not all(map(number, kinds.values())):
        raise Refusal("%s: the numbers of approvals must be whole numbers, such as `\"required_approvals_for\": {\"web\": 2}`." % where)
    try:
        kinds = {POLICY_KINDS[budgets.kind_of(k)]: v for k, v in kinds.items()}
    except ValueError:
        raise Refusal("%s: `required_approvals_for` has a kind of change that doesn't exist. The kinds are file, db, web, email and tool." % where)
    if "approvers" in out:
        out["approvers"] = [a.strip() if "/" in a else a.strip("@ ").lower() for a in people]  # GitHub takes names whatever their case
    if "required_approvals_for" in out:
        out["required_approvals_for"] = kinds
    out["version"] = version
    return out


def approval_rules(policy):
    """Whether the policy says who must approve (Team and up), rather than only a budget (every paid plan)."""
    return any(k in (policy or {}) for k in ("approvers", "required_approvals", "required_approvals_for", "code_owners")) or any(
        r.approvals > 1 or r.approvers for r in governance_of(policy).rules)


def governance_of(policy):
    return (policy or {}).get("governance") or rules.Governance()


def plan_problem(policy, plan):
    """What the policy uses that this plan doesn't have, or None. Nothing goes on without it, because a rule that is quietly left out
    is worse than none."""
    g = governance_of(policy)
    for feature, used in (("budgets", (policy or {}).get("budgets")), ("rules", g.rules or g.hooks), ("engines", g.policies), ("grants", g.grants),
                          ("escalation", g.escalate or any(r.escalate for r in g.rules)), ("advice", g.judge), ("wait", g.wait)):
        if used and not plans.includes(plan, feature):
            return plans.missing(feature, on_github=True)
    return None


def repository_budget(ctx, policy):
    """The budget every agent in this repository shares (`budgets` in the policy), or None."""
    if not (policy or {}).get("budgets"):
        return None
    try:
        found = budgets.limits(policy["budgets"])
    except ValueError as e:
        raise Refusal("`budgets` in `.github/rehearse.json` can't be used, so nothing was applied: %s." % e)
    return budgets.Shared(found, budgets.RepositoryLedger(lambda *a, **kw: _git(ctx, *a, **kw)))


def approvals_needed(policy, units):
    if not policy:
        return 0
    need = int(policy.get("required_approvals") or 1)
    per_kind = policy.get("required_approvals_for") or {}
    for u in units:
        need = max(need, int(per_kind.get(u["kind"], 0) or 0))
    return need


def approvals_so_far(ctx, n, since):
    """Everyone who has approved since the changeset was published, going by each person's latest word. A bot's word doesn't
    count, nor does a comment that someone else has edited. Whether their approval counts, and for what, is for the policy
    to say."""
    said = []
    for c in ctx.gh.comments(n):
        who = c.get("user") or {}
        if who.get("type") == "Bot" or (c.get("created_at") or "") < since or read_marker(c.get("body")) or REPLY in (c.get("body") or ""):
            continue
        cmd = parse_command(c.get("body"))
        if cmd and cmd["verb"] in ("approve", "apply") and ctx.gh.own_words(c):
            said.append((c["created_at"], who.get("login"), True))
    page = 1
    while page:
        reviews = ctx.gh.request("GET", "/repos/%s/pulls/%d/reviews?per_page=100&page=%d" % (ctx.repo, n, page)) or []
        for r in reviews:
            who, state = r.get("user") or {}, (r.get("state") or "").upper()
            if who.get("type") != "Bot" and state in ("APPROVED", "CHANGES_REQUESTED") and (r.get("submitted_at") or "") >= since:
                said.append((r["submitted_at"], who.get("login"), state == "APPROVED"))
        page = page + 1 if len(reviews) == 100 else 0
    latest = {who: yes for _, who, yes in sorted(said, key=lambda x: x[0])}
    return {who for who, yes in latest.items() if who and yes}


# finding things

def _latest_session(home, run=None):
    """The latest session with something waiting: made by this job, where the runner keeps files from one to the next."""
    root = os.path.join(home, "sessions")
    if not os.path.isdir(root):
        return None
    for sid in sorted(os.listdir(root), reverse=True):
        try:
            with open(os.path.join(root, sid, "state.json"), "rb") as f:
                st = json.loads(f.read().decode("utf-8"))
        except (OSError, ValueError):
            continue
        if st.get("run") in (None, run) and any(u["status"] in PENDING for u in st.get("units", {}).values()):
            return os.path.join(root, sid)
    return None


def _pr_number(ctx):
    if ctx.env.get("REHEARSE_PR"):
        return int(ctx.env["REHEARSE_PR"])
    ev = ctx.event
    if "pull_request" in ev:
        return int(ev["pull_request"]["number"])
    if "issue" in ev and "pull_request" in ev["issue"]:
        return int(ev["issue"]["number"])
    m = re.match(r"refs/pull/(\d+)/", ctx.env.get("GITHUB_REF", ""))
    return int(m.group(1)) if m else None


def find_changeset_comment(ctx, n, needed=False):
    """The latest changeset comment that Rehearse itself posted, with its marker."""
    found = other = None
    for c in ctx.gh.comments(n):
        info = read_marker(c.get("body"))
        if info and re.fullmatch(r"[\w.-]+", str(info.get("sid") or "")) and ".." not in info["sid"]:
            if ctx.gh.is_ours(c):
                found = (c, info)
            else:
                other = (c.get("user") or {}).get("login")
    if needed and not found:
        raise Refusal("There is no Rehearse changeset on this pull request yet." + (
            " A comment by @%s looks like one, but only one that Rehearse posted counts. If that account is how Rehearse posts "
            "here, give the approval workflow the same `github-token`." % other if other else ""))
    return found


def _stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def _now():
    return _stamp(time.time())


def _seconds(stamp):
    """When something was, from GitHub's way of writing it. Without it, now: nothing has waited yet."""
    try:
        return calendar.timegm(time.strptime(stamp or "", "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        return time.time()


# publish

def _from_here(session, checks):
    """What the agent's own job can tell. The approval workflow's keys, secrets and settings aren't there, and shouldn't be, so
    what can't be looked at is left out instead of being called a change. That workflow looks at all of it before it does anything."""
    out_of_reach = {i for i, p in checks["units"].items() if p.get("type") == "setup" or p.get("type") == "db" and
                    session.db_backend is not None and not any("statement" in x for x in p.get("issues") or [])}
    drift = [d for d in checks["drift"] if d.get("diffs") or d["source"] == "file" or d["source"] == "sql" and session.db_backend is None]
    return dict(checks, drift=drift, units={i: p for i, p in checks["units"].items() if i not in out_of_reach},
                partly=bool(out_of_reach) or len(drift) < len(checks["drift"]))


OPENED = "An agent worked through Rehearse. Its changes are below, waiting for review."


def publish(ctx, session_dir=None, pr=None):
    session_dir = session_dir or ctx.env.get("REHEARSE_SESSION") or _latest_session(
        ctx.env.get("REHEARSE_HOME") or os.path.join(os.path.expanduser("~"), ".rehearse"), workflow_run(ctx.env))
    if not session_dir or not os.path.exists(os.path.join(session_dir, "state.json")):
        ctx.say("no changeset to publish: the agent staged nothing through Rehearse")
        return 0
    pr = pr or _pr_number(ctx)
    created = False
    # actions/checkout leaves its own credential header behind; two would be refused
    _git(ctx, "config", "--local", "--unset-all", "http.%s/.extraheader" % ctx.server, check=False)
    _git(ctx, "config", "user.name", BOT_NAME)
    _git(ctx, "config", "user.email", BOT_EMAIL)
    if pr:
        info = ctx.gh.pull(pr)
        if info["head"]["repo"]["full_name"] != ctx.repo:
            ctx.say("this pull request comes from a fork; Rehearse publishes only to branches of %s" % ctx.repo)
            return 1
        ref = info["head"]["ref"]
    else:
        with open(os.path.join(session_dir, "state.json"), "rb") as f:
            ref = "rehearse/" + json.loads(f.read().decode("utf-8"))["session"]
        _git(ctx, "checkout", "-q", "-B", ref)
    remote = "refs/remotes/origin/%s" % ref
    for last in (False, False, True):
        if _git(ctx, "fetch", "-q", "--depth=50", "origin", "+refs/heads/%s:%s" % (ref, remote), check=bool(pr)).returncode == 0:
            current = _git(ctx, "rev-parse", "--abbrev-ref", "HEAD", check=False).stdout.strip()
            if current != ref:
                _git(ctx, "checkout", "-q", "-B", ref, remote)
            else:
                _git(ctx, "merge", "-q", "--ff-only", remote, check=False)
        ctx.records.clear()
        sid, cdir = export(session_dir, ctx.root, set(_git(ctx, "ls-files", "-z").stdout.split("\0")))
        session = PRSession(ctx, cdir, ref)
        pend = [u for u in session.units.values() if u["status"] in PENDING]
        body, complete = render(session, {}, {})
        if len(body) > MAX_COMMENT:
            raise Refusal("This changeset has {:,} changes, and a pull request's comment has room for about {:,}, so it wasn't published. Let "
                          "the agent do the work in parts, or approve it where the agent ran, with `rehearse review`.".format(
                              len(pend), len(pend) * MAX_COMMENT // len(body) // 50 * 50))
        if complete:
            shutil.rmtree(os.path.join(cdir, "pages"), ignore_errors=True)
        else:
            _pages(session)
        try:
            commit_and_push(ctx, ref, [".rehearse/.gitattributes"] + session.persist_paths()[:1],
                            "Rehearse: changeset %s (%d change%s to review)" % (
                sid, len(pend), "" if len(pend) == 1 else "s"), own=session.folder)
            break
        except Elsewhere:  # it is being approved at this moment: publish on top of what has happened
            if last:
                raise Refusal("The changeset kept changing on GitHub while it was being published. Publish it again.")
            _git(ctx, "reset", "-q", "--keep", "HEAD~1")
    if not pr:
        base = ctx.env.get("REHEARSE_BASE") or (ctx.event.get("repository") or {}).get("default_branch") or "main"
        title = "Rehearse: %d change%s from an agent run" % (len(pend), "" if len(pend) == 1 else "s")
        try:
            made = ctx.gh.request("POST", ctx.gh.r("/pulls"), {
                "title": title, "head": ref, "base": base, "body": OPENED})
        except GitHubError as e:
            why = re.search(r'"message":\s*"([^"]+)"', str(e))
            link = "%s/%s/compare/%s...%s?expand=1&title=%s" % (ctx.server, ctx.repo, *map(urllib.parse.quote, (base, ref, title)))
            raise Refusal("The changeset is ready in the branch `%s`, but this run couldn't open a pull request for it (%s). Open it here, "
                          "and Rehearse posts the changeset on it: %s\n\nTo let runs open it themselves, tick \"Allow GitHub Actions to create and "
                          "approve pull requests\" under Settings, Actions, General." % (ref, why.group(1).rstrip(".") if why else e, link))
        pr, created = made["number"], True
    plan, problem = licence(ctx, ctx.private)
    _post(ctx, session, pr, _from_here(session, session.check()), licence_text(problem) if plan is None and problem != "no key" else None,
          created)
    return 0


def _post(ctx, session, pr, checks, licence_note, created=False):
    """Put the changeset on its pull request, in place of the one that was there."""
    sid, pend = session.state["session"], [u for u in session.units.values() if u["status"] in PENDING]
    try:  # shown on the changeset, so a reviewer sees what is left before approving
        session.policy = load_policy(ctx, ctx.gh.pull(pr)["base"]["ref"])
        session.shared = repository_budget(ctx, session.policy)
    except (Refusal, GitHubError) as e:
        ctx.say(str(e))
    existing = find_changeset_comment(ctx, pr)
    body = compose(session, {}, {"checks": checks, "marker": {"published": ctx.gh.now()}, "licence": licence_note})
    if existing and existing[1].get("sid") == sid:
        posted = ctx.gh.edit(existing[0]["id"], body)
    else:
        if existing and existing[1].get("pending"):
            old = existing[1]
            ctx.gh.edit(existing[0]["id"], "### Rehearse: replaced\n\nThe agent ran again; its newer changeset is below. " + (
                "Nothing more from this one will be applied. What had been applied is in `.rehearse/%s/receipt.txt`." % old["sid"]
                if set(_uses(old)) - set(_numbers(old["pending"])) else "Nothing from this one was applied."))
        posted = ctx.gh.comment(pr, body)
    ctx.gh.status(head_sha(ctx), "pending", "%d change%s waiting for approval" % (
        len(pend), "" if len(pend) == 1 else "s"), posted.get("html_url"))
    ctx.say("published changeset %s to pull request #%d%s" % (sid, pr, " (opened it)" if created else ""))
    events.emit("github.published", repository=ctx.repo, pull_request=pr, session=sid,
                changes=[session.notice_change(u) for u in sorted(session.units.values(), key=lambda x: x["n"])
                         if u["status"] in PENDING],
                actor={"type": "agent", "name": "agent", "via": "github"})
    ctx.summary("Rehearse published %d change%s for review on #%d." % (len(pend), "" if len(pend) == 1 else "s", pr))


def post_waiting(ctx, n, pr):
    """An agent's run that may not open pull requests leaves its changeset in a branch of its own. Once a person has opened the
    pull request, the changeset is posted there, as that run would have done."""
    ref = pr["head"]["ref"]
    m = re.fullmatch(r"rehearse/(\w[\w-]*)", ref)
    if not m or (pr["head"].get("repo") or {}).get("full_name") != ctx.repo or find_changeset_comment(ctx, n):
        return False
    if ctx.event.get("action") == "opened" and (pr.get("body") or "").startswith(OPENED):
        return False  # the run that has just opened it is about to
    checkout(ctx, ref)
    cdir = os.path.join(ctx.root, ".rehearse", m.group(1))
    if not os.path.exists(os.path.join(cdir, "state.json")):
        return False
    verify_blobs(cdir)
    session = PRSession(ctx, cdir, ref)
    if not any(u["status"] in PENDING for u in session.units.values()):
        return False
    plan, problem = licence(ctx, ctx.private)
    _post(ctx, session, n, session.check(), licence_text(problem) if plan is None else None)
    return True


# reacting to events

def run(ctx):
    ev, name = ctx.event, ctx.event_name
    if name == "issue_comment":
        if "pull_request" not in (ev.get("issue") or {}):
            return 0
        n = int(ev["issue"]["number"])
        comment = ev["comment"]
        if ev.get("action") == "edited" and read_marker(comment.get("body")):
            if (comment.get("user") or {}).get("type") == "Bot" and (ev.get("sender") or {}).get("type") == "Bot":
                return 0
            return sync(ctx, n, comment, (ev.get("changes") or {}).get("body", {}).get("from", "")) if ctx.gh.is_ours(comment) else 0
        if ev.get("action") != "created" or (comment.get("user") or {}).get("type") == "Bot":
            return 0
        if read_marker(comment.get("body")) or REPLY in (comment.get("body") or ""):
            return 0  # Rehearse's own words, which can quote the agent's, posted with a person's token
        cmd = parse_command(comment.get("body"))
        if not cmd:
            return 0
        return command(ctx, n, dict(cmd, at=comment.get("created_at")), comment["user"]["login"], comment["id"])
    if name == "pull_request_review":
        review, n = ev.get("review") or {}, int(ev["pull_request"]["number"])
        who = review.get("user") or {}
        if (review.get("state") or "").lower() != "approved" or who.get("type") == "Bot":
            return 0
        found = find_changeset_comment(ctx, n)
        if not found or not found[1].get("pending"):
            return 0  # an ordinary review, of a pull request with nothing waiting
        verb = "apply" if "review" in ctx.apply_on else "approve"
        if verb == "approve" or not ctx.gh.can_write(who.get("login")):  # it counts where a policy asks for approvals
            base = ctx.gh.pull(n)["base"]["ref"]
            policy = load_policy(ctx, base)
            if not approval_rules(policy):
                return 0
            approvers = Approvers(ctx, policy, base)
            try:
                if not approvers.may_approve(who.get("login")) and not approvers.is_owner(who.get("login")) and not approvers.stands_in(
                        who.get("login"), _seconds(found[1].get("published"))):
                    return 0
            except CantSee:
                pass  # the command says what the run can't see
        return command(ctx, n, {"verb": verb, "numbers": [], "all": False, "anyway": False, "at": review.get("submitted_at")},
                       who["login"], None)
    if name == "pull_request":
        pr = ev["pull_request"]
        n = int(pr["number"])
        if ev.get("action") == "closed":
            if not pr.get("merged") or "merge" not in ctx.apply_on or not find_changeset_comment(ctx, n):
                return 0
            return command(ctx, n, {"verb": "apply", "numbers": [], "all": False, "anyway": False, "merged": True, "at": pr.get("merged_at")},
                           (pr.get("merged_by") or {}).get("login"), None)
        return 0 if post_waiting(ctx, n, pr) else keep_status(ctx, n, pr["head"]["sha"])
    if name in ("schedule", "workflow_run", "workflow_dispatch"):
        return tend(ctx)
    ctx.say("nothing to do for %s events" % name)
    return 0


def keep_status(ctx, n, sha_):
    """Say on every pull request, and after every push to it, whether an agent's changes still wait. That lets a
    repository require the "rehearse" check before merging without holding up pull requests that have no changeset."""
    found = find_changeset_comment(ctx, n)
    waiting = len(_numbers(found[1].get("pending"))) if found else 0
    ctx.gh.status(sha_, "pending" if waiting else "success", "%d change%s waiting for approval" % (
        waiting, " is" if waiting == 1 else "s are") if waiting else "No agent changes are waiting",
        found[0].get("html_url") if found else None)
    return 0


def sync(ctx, n, comment, before):
    """A box was ticked or unticked: tick what a ticked change uses, untick what uses an unticked change."""
    asked, was = ticks(comment["body"]), ticks(before)
    changed = [k for k in asked if asked[k] != was.get(k, asked[k])]
    if not changed:
        return 0
    seen, comment = read_marker(comment["body"]), ctx.gh.get(comment["id"])  # it may have been ticked again since
    info, now = read_marker(comment["body"]) or {}, ticks(comment["body"])
    if info.get("digest") != seen.get("digest"):
        return 0
    deps, pending = _uses(info), set(_numbers(info.get("pending")))
    changed = [k for k in changed if now.get(k) == asked[k]]
    users = {k: [j for j, ds in deps.items() if k in ds] for k in deps}
    notes = []
    for k in changed:
        todo, also = [k], []
        while todo:
            x = todo.pop()
            nxt = deps.get(x, []) if now[k] else users.get(x, [])
            for y in nxt:
                if y in pending and now.get(y) != now[k]:
                    now[y] = now[k]
                    also.append(y)
                    todo.append(y)
        if also:
            names = _names(sorted(also))
            if now[k]:
                notes.append("Ticking %s also ticked %s, which it uses." % (_no(k), names))
            else:
                notes.append("Unticking %s also unticked %s, which use%s its result." % (
                    _no(k), names, "" if len(also) > 1 else "s"))
    body = retick(comment["body"], now, " ".join(notes) or None)
    if body != comment["body"]:
        ctx.gh.edit(comment["id"], body)
    return 0


def _reply(ctx, n, text, comment_id=None, reaction=None):
    if comment_id and reaction:
        ctx.gh.react(comment_id, reaction)
    ctx.gh.comment(n, text + "\n\n" + REPLY)


def command(ctx, n, cmd, actor, comment_id):
    verb = cmd["verb"]
    what_if = re.match(r"what[\s-]*if\b(.*)", cmd.get("text") or "", re.I | re.S)
    if what_if:
        cmd, verb = dict(cmd, verb="what if", text=what_if.group(1)), "what if"
    if verb == "help":
        _reply(ctx, n, HELP, comment_id, "eyes")
        return 0
    if verb not in ("apply", "approve", "stop", "discard", "check", "undo", "what if", "advise"):
        _reply(ctx, n, "I don't know `/rehearse %s`.\n\n%s" % (verb, HELP), comment_id, "confused")
        return 0
    if verb == "stop":  # the run that waits has heard it, or there is none
        if not (ctx.gh.get(comment_id).get("reactions") or {}).get("+1"):
            _reply(ctx, n, "Nothing that was approved is waiting here, so there was nothing to stop.", comment_id, "confused")
        return 0
    if comment_id:
        ctx.gh.react(comment_id, "eyes")
    who = {"type": "person", "name": actor or "a merge", "via": "github", "pull_request": n}
    try:
        events.emit("github.command", repository=ctx.repo, pull_request=n, command=verb, actor=who)
        with events.acting(who):
            for last in (False, False, True):
                try:
                    return _command(ctx, n, cmd, actor, comment_id)
                except Elsewhere:  # nothing of this round has happened without being on record: look again
                    if last:
                        raise Refusal("Other approvals kept changing this changeset at the same moment, so this one stopped. "
                                      "Look at the list, then comment again.")
                    ctx.say("another run is working on this changeset; looking again")
    except CantSee as e:
        text = ("Nothing was applied: this repository's approvers include a team, and the run's token can't see who is in it "
                "(`%s`). Give the Rehearse step an `org-token` that may read the organization's members." % str(e)[:200])
        events.emit("github.refused", repository=ctx.repo, pull_request=n, command=verb, reason=text[:300], actor=who)
        _reply(ctx, n, text, comment_id, "confused")
        return 1
    except GitHubError as e:
        ctx.say(str(e))
        return _stopped(ctx, n, _trouble(e) + (". That is a problem on GitHub's side. What had happened by then is on record in the branch: comment "
                                          "`/rehearse check` to see where things are." if isinstance(e, Unwell) else ""), comment_id)
    except Refusal as e:
        events.emit("github.refused", repository=ctx.repo, pull_request=n, command=verb, reason=str(e).replace(QUIET, "")[:300],
                    actor=who)
        _reply(ctx, n, str(e), comment_id, "confused")
        return 1
    except SystemExit as e:  # what stops Rehearse on a computer too, such as a database that no plugin here knows
        why = re.sub(r"\Arehearse: ", "", str(e))
        ctx.say(why)
        return _stopped(ctx, n, _plain(why[:500]), comment_id)
    except Exception as e:  # noqa: BLE001 - such as a changeset that was broken in the branch: a person has to know
        traceback.print_exc()
        return _stopped(ctx, n, _plain(("%s: %s" % (type(e).__name__, e))[:500]), comment_id)
    finally:
        if ctx.pushed and ctx.gh.checked != ctx.pushed:  # the check belongs to one commit, and a discard or an undo adds another
            try:
                keep_status(ctx, n, ctx.pushed)
            except GitHubError as e:
                ctx.say(str(e))


def _stopped(ctx, n, why, comment_id):
    try:
        _reply(ctx, n, "⛔ This run stopped: " + why, comment_id, "confused")
    except GitHubError:
        pass
    return 1


HELP = ("**Rehearse commands** (on this pull request, by anyone with write access):\n\n"
        "- `/rehearse apply`: apply the ticked changes\n"
        "- `/rehearse apply 1 3`: apply these, and whatever they use\n"
        "- `/rehearse apply anyway`: apply even though something changed since the rehearsal\n"
        "- `/rehearse approve`: add your approval, where the repository asks for more than one\n"
        "- `/rehearse stop`: stop what was approved and still waits, where the repository leaves time to change your mind\n"
        "- `/rehearse discard 2`: discard changes for good, and whatever uses them\n"
        "- `/rehearse check`: check again whether anything has moved\n"
        "- `/rehearse advise`: ask your own AI judge, where the repository has one; it only advises\n"
        "- `/rehearse what if 1.total=50`: see what would happen with a pretend result; nothing is sent\n"
        "- `/rehearse undo 2`: take back something that happened, where that's possible")


def _pretend(text):
    """'1.total=50 2._status=404' -> {"1": {"total": 50}, "2": {"_status": 404}}"""
    out = {}
    try:
        words = shlex.split(re.sub("[\u201c\u201d]", '"', text))  # phones type curly quotes
    except ValueError:
        raise Refusal("There's a quote without its other half in that.")
    for w in words:
        m = re.match(r"#?(\d+)(?:\.([^=]+))?=(.*)\Z", w, re.S)
        if not m:
            raise Refusal("Say what each result would be, such as `/rehearse what if 1.total=50 2._status=404`.")
        out.setdefault(m.group(1), {})[m.group(2) or ""] = whatif.typed(m.group(3))
    return out


def _under_way(cdir):
    """Whether another run is applying this changeset at this moment, as far as the branch tells. One that was cut off stops
    counting after a while: a web request can take a minute, and another server's tool five."""
    with open(os.path.join(cdir, "state.json"), "rb") as f:
        state = json.loads(f.read().decode("utf-8"))
    tool = any(u["status"] == APPLYING and u["kind"] == "tool" for u in state["units"].values())
    return bool(state.get("round")) and time.time() - float(state["round"]) < (330 if tool else 90)


def _find(ctx, n, ref):
    """The changeset's comment and its folder, once no other run is in the middle of it."""
    waited, idle = 0, False
    while True:
        found = find_changeset_comment(ctx, n, needed=True)
        checkout(ctx, ref)
        cdir = os.path.join(ctx.root, ".rehearse", found[1]["sid"])
        if not os.path.exists(os.path.join(cdir, "state.json")):
            raise Refusal("The changeset `%s` isn't in the branch any more." % found[1]["sid"])
        busy = _under_way(cdir) and waited < 400
        if not busy and (idle or not waited):  # after a wait, look twice: the other run writes the comment last
            return found + (cdir,)
        if not waited:
            ctx.say("another approval is being carried out; waiting for it")
        waited, idle = waited + 5, not busy
        time.sleep(LOOK_AGAIN)


def _held_back(session, chosen):
    """{number: the unticked changes it uses} for the ticked changes that have to wait with them."""
    held, again = {}, True
    while again:
        again = False
        for u in (session.units[i] for i in list(chosen)):
            missing = [d for d in session.deps(u) if session.units[d]["status"] in PENDING and d not in chosen]
            if missing:
                chosen.discard(u["id"])
                held[u["n"]] = sorted({x for d in missing for x in held.get(session.units[d]["n"], [session.units[d]["n"]])})
                again = True
    return held


def _command(ctx, n, cmd, actor, comment_id):
    verb = cmd["verb"]
    pr = ctx.gh.pull(n)
    if pr["head"]["repo"]["full_name"] != ctx.repo:
        raise Refusal("Rehearse doesn't apply changesets from forks: the changes would run with this repository's "
                      "secrets.")
    since = _seconds(find_changeset_comment(ctx, n, needed=True)[1].get("published"))
    policy = load_policy(ctx, pr["base"]["ref"])
    who = Approvers(ctx, policy, pr["base"]["ref"])
    if actor and not who.may_approve(actor) and not (verb in ("approve", "check", "what if") and who.is_owner(actor)) and not (
            verb in ("approve", "check", "what if", "advise", "apply") and who.stands_in(actor, since)):
        raise Refusal("@%s, only %s can %s here." % (actor, who.named() if who.names else "people with write access",
                                                     "do that" if who.rules else "use Rehearse commands"))
    if (policy or {}).get("code_owners") and not who.rules:
        raise Refusal("`.github/rehearse.json` asks for the approval of code owners, but the repository has no CODEOWNERS file that says "
                      "who they are, so nothing was done.")
    plan = None
    if verb in ("apply", "approve", "undo") or policy:
        plan, problem = licence(ctx, ctx.private)
        if plan is None and verb in ("apply", "undo"):
            raise Refusal(licence_text(problem))
        if cmd.get("merged") and plan and not plans.includes(plan, "merge"):
            raise Refusal("The merge is in, but nothing was applied. %s Without it, approve with a comment before you merge."
                          % plans.missing("merge", on_github=True))
        if approval_rules(policy) and plan and not plans.includes(plan, "policies"):
            raise Refusal("This repository has an approval policy (`.github/rehearse.json`), which needs the Team plan. " + (
                "Start its 14-day free trial at %s, or delete that file." if plan == "free" else
                "Upgrade at %s, or keep only `budgets` in it.") % (CHECKOUT.get("team") or SITE))
        if plan and plan_problem(policy, plan):
            raise Refusal("Nothing was done: `.github/rehearse.json` uses something that this plan doesn't have. " + plan_problem(policy, plan))
        if verb == "undo" and not plans.includes(plan, "undo"):
            raise Refusal(plans.missing("undo", on_github=True))
    ref = pr["base"]["ref"] if cmd.get("merged") else pr["head"]["ref"]  # once merged, its branch may be gone
    comment, info, cdir = _find(ctx, n, ref)
    if verb not in ("check", "what if") and max(info.get("published") or "", comment.get("created_at") or "") > (cmd.get("at") or "9"):
        raise Refusal("This changeset was published after you wrote that, so nothing was done. Look at it, then comment again.")
    verify_blobs(cdir)
    session = PRSession(ctx, cdir, ref)
    session.shared, session.has = repository_budget(ctx, policy), plan or "free"
    if verb in ("apply", "undo") and (session.database or "").split("://", 1)[0].lower() in plugins.POSTGRES:
        if not plans.includes(session.has, "postgres"):
            raise Refusal(plans.missing("postgres", on_github=True))
    session.policy, session.pull = policy, n
    if not unchanged(session, info):
        raise Refusal("The changeset in the branch no longer matches what this comment shows (someone changed "
                      "`.rehearse/%s/`), so nothing was applied. Run the agent again to publish a fresh one."
                      % info["sid"])
    demo = os.path.join(cdir, "demo.json")
    if os.path.exists(demo):
        _start_demo_world(ctx, demo)
    by_n = {u["n"]: u for u in session.units.values()}
    pending = {k: u for k, u in by_n.items() if u["status"] in PENDING}
    marker = {"published": info.get("published") or ctx.gh.now(), "approved": {p: _numbers(ns) for p, ns in (info.get("approved") or {}).items()}}
    marker.update({k: info[k] for k in ("tried", "told", "judged") if k in info})

    def show(**more):
        """Write the comment again, with its boxes as they are at this moment."""
        boxes = ticks(ctx.gh.get(comment["id"])["body"])
        return ctx.gh.edit(comment["id"], compose(session, {k: boxes.get(k, False) for k in pending}, dict(more, marker=marker)))

    def show_what_happened(**more):
        """The same, once something has happened. What did has to be said even when GitHub won't take the comment."""
        try:
            show(**more)
            return []
        except GitHubError as e:
            ctx.say(str(e))
            return ["The list above isn't up to date: GitHub didn't take it (%s). Comment `/rehearse check` to write it again." % _trouble(e)]
    if verb == "check":
        show(checks=session.check())
        if comment_id:
            ctx.gh.react(comment_id, "+1")
        return 0
    if verb == "advise":
        found = session.advise()
        _reply(ctx, n, _opinion(found), comment_id, "confused" if found.get("problem") else "+1")
        return 1 if found.get("problem") else 0
    if verb == "what if":
        assume = _pretend(cmd["text"])
        if not assume:
            used = ["%s: %s" % (_no(session.units[i]["n"]), ", ".join("`%s`" % (f["field"] or "id") for f in fields))
                    for i, fields in session.fields_used().items()]
            raise Refusal("Say what a result would be, such as `/rehearse what if 1.total=50`. " + (
                "Results that later changes use: " + "; ".join(used) if used else "No change here uses another's result."))
        try:
            outcome = session.whatif(assume)
        except ValueError as e:
            raise Refusal(str(e))
        _reply(ctx, n, "With those pretend results (nothing was sent):\n\n" + _fence("\n".join(_more(
            whatif.lines(outcome), "more", 400))[:MAX_COMMENT - 2000]), comment_id, "+1")
        return 0
    if cmd.get("tend"):
        return _tend(ctx, n, session, who, info, marker, show, since)
    if not pending and verb != "undo":
        raise Refusal("There is nothing left to do here: everything in this changeset has been dealt with.")
    if not shows(comment["body"], session) and _bare(show().get("body") or "") != _bare(comment["body"]):
        wrote = re.search(r"\[Rehearse\]\([^)]*\) (\d[\w.]*)</sub>", comment["body"])
        raise Refusal("Nothing was done: the changeset comment didn't show the changeset exactly as it is in the branch%s. It has "
                      "been written again. Look at it, then comment again." % (
                          ", because an older version of Rehearse wrote it" if info.get("v", 1) < 2 else
                          "; Rehearse %s wrote it, and this is %s" % (wrote.group(1), __version__) if wrote and wrote.group(1) != __version__ else ""))
    if verb == "discard":
        nums = [k for k in by_n if by_n[k]["status"] in PENDING] if cmd["all"] else cmd["numbers"]
        if not nums:
            raise Refusal("Say which changes to discard, such as `/rehearse discard 2`, or `/rehearse discard all`.")
        out = session.discard([by_n[k]["id"] for k in nums if k in by_n])
        gone = [session.units[i]["n"] for i in out["discarded"]]
        session.record("Rehearse: discarded " + _in_commit(gone))
        late = show_what_happened()
        if late:
            _reply(ctx, n, "Discarded %s. %s" % (_names(gone), late[0]), comment_id, "+1")
        elif comment_id:
            ctx.gh.react(comment_id, "+1")
        return 0
    if verb == "undo":
        done = {k: u for k, u in by_n.items() if u["status"] == APPLIED and not u.get("undone")}
        nums = list(done) if cmd["all"] else [k for k in cmd["numbers"] if k in done]
        if not nums:
            already = [k for k in (sorted(by_n) if cmd["all"] else cmd["numbers"]) if k in by_n and by_n[k].get("undone")]
            if already:
                raise Refusal("%s %s undone already." % (_names(already), "was" if len(already) == 1 else "were"))
            raise Refusal("Nothing here has happened yet, so there is nothing to undo." if cmd["all"] else
                          "Say which changes that happened to undo, such as `/rehearse undo 2`, or `/rehearse undo all`.")
        session.live = True
        out = session.undo([done[k]["id"] for k in nums], possible=bool(cmd["all"]))
        session.live = False
        session.state.pop("round", None)
        session.save()
        undid = [session.units[i]["n"] for i in out["undone"]]
        session.record("Rehearse: undid %s (by %s)" % (_in_commit(undid), actor))
        late = show_what_happened()
        said, left = ["↩️ Undid %s." % _names(undid)] if undid else [], {}
        if out["stopped"]:
            said.append("⛔ %s can't be undone here: %s." % (_no(out["stopped"]["n"]), _plain(out["stopped"]["error"].rstrip("."))))
        for x in out.get("left") or []:
            left.setdefault(x["why"].rstrip("."), []).append(x["n"])
        said += ["%s %s as %s: %s." % (_names(sorted(ns)), *(("stays", "it is") if len(ns) == 1 else ("stay", "they are")), _plain(why))
                 for why, ns in sorted(left.items(), key=lambda x: min(x[1]))]
        worked = bool(undid) and not out["stopped"]
        _reply(ctx, n, "\n".join(said + late), comment_id, "rocket" if worked else "confused")
        return 0 if worked else 1
    current, held = ticks(comment["body"]), {}
    if cmd["numbers"] or cmd["all"]:  # these, and whatever they use
        ids, todo = set(), [pending[k]["id"] for k in (cmd["numbers"] or pending) if k in pending]
        while todo:
            uid = todo.pop()
            if uid not in ids and session.units[uid]["status"] in PENDING:
                ids.add(uid)
                todo += session.deps(session.units[uid])
    else:  # the ticked ones; what uses an unticked change waits with it, and a change that isn't in the list isn't approved
        ids = {u["id"] for k, u in pending.items() if current.get(k)}
        held = _held_back(session, ids)
    waiting = "".join("\n" + x for x in _more(["- %s waits: it uses %s, which %s ticked." % (
        _no(k), _names(v), "isn't" if len(v) == 1 else "aren't") for k, v in sorted(held.items())], "more that wait with them", 20))
    if policy:
        chosen = sorted((session.units[i] for i in ids), key=lambda u: u["n"])
        g = session._governance()
        verdicts = {u["id"]: session._judged(u, g) for u in chosen}
        blocked = ["- %s: %s." % (_no(u["n"]), _plain(verdicts[u["id"]].why())) for u in chosen if verdicts[u["id"]].blocked]
        if blocked and verb == "apply":
            raise Refusal("Nothing was applied. Untick these, or have the agent do them another way:\n\n" + "\n".join(_more(blocked, "more", 20)))
        need = approvals_needed(policy, chosen)  # also for what a rule allows: it is here because that rule didn't do it
        this = {u["n"] for u in chosen}
        given = marker["approved"]  # an approval covers what was ticked when it was given
        if actor:
            given[actor] = sorted(this | set(given.get(actor, []) if cmd["numbers"] else []))
        said_yes = approvals_so_far(ctx, n, marker["published"]) | ({actor} if actor else set())
        covers = {p: set(given.get(p, this)) for p in said_yes}
        partly = sorted(p for p in said_yes if not this <= covers[p])
        have = who.counted(said_yes - set(partly), need, reached(g.escalate, since))
        lacking = []  # what the rules ask for beyond that
        for r in g.rules:
            about = [u for u in chosen if r in verdicts[u["id"]].asks]
            if about and (r.approvals > 1 or r.approvers):
                also = reached(g.escalate if r.escalate is None else r.escalate, since)
                yes = who.for_rule(r, also, {p for p in said_yes if all(u["n"] in covers[p] for u in about)})
                if len(yes) < r.approvals:
                    lacking.append("- %s: the rule \"%s\" asks for %d approval%s%s, and has %d%s." % (
                        _names([u["n"] for u in about]), _plain(r.name), r.approvals, "" if r.approvals == 1 else "s",
                        " from " + who.named(r.approvers + also) if r.approvers else "", len(yes),
                        " (%s)" % ", ".join("@" + p for p in sorted(yes)) if yes else ""))
        owners = who.missing_owners(lambda u: {p for p in said_yes if u["n"] in covers[p]}, chosen)  # and an owner's, their own files only
        if verb == "approve" or len(have) < need or owners or lacking:
            show(approvals=(need, have), owners=[(u["n"], who.named(names)) for u, names in owners])
            ctx.gh.status(head_sha(ctx), "pending", "Rehearse: %d of %d approvals%s" % (
                len(have), need, ", and code owners" if owners else ", and what the rules ask for" if lacking else ""), comment.get("html_url"))
            if verb == "approve":
                ctx.gh.react(comment_id, "+1") if comment_id else None
                return 0
            if owners:
                raise Refusal("These files need approval from one of their code owners first. They can comment "
                              "`/rehearse approve`.\n\n" + "\n".join(_more(["- %s %s: %s" % (
                                  _no(u["n"]), _code(u["payload"]["path"]), who.named(names)) for u, names in owners], "more files", 20)))
            if lacking and len(have) >= need:
                raise Refusal("The rules ask for more first. The people they name can comment `/rehearse approve`.\n\n" + "\n".join(_more(lacking, "more", 20)))
            raise Refusal("This needs %d approval%s under the repository's policy, and has %d%s. Others can comment "
                          "`/rehearse approve`.%s" % (need, "" if need == 1 else "s", len(have),
                                                      " (%s)" % ", ".join("@" + h for h in sorted(have)) if have else "",
                                                      "".join(" @%s approved fewer changes than this." % p for p in partly)))
    elif verb == "approve":
        ctx.gh.react(comment_id, "+1") if comment_id else None
        return 0
    if not ids:
        raise Refusal("Nothing was applied." + waiting if held else "Nothing is ticked, so there's nothing to apply.")
    session.live = True
    if cmd.get("merged"):  # make sure the outcome can be recorded there before anything happens
        session.state["merged"] = _now()
        try:
            session.save()
        except GitHubError as e:
            raise Refusal("The merge is in, but nothing was applied: Rehearse can't write to `%s` (%s). Let the workflow "
                          "bypass that branch's rules, or approve before merging instead." % (ref, _trouble(e, 200)))
    wait = "over" if cmd.get("waited") else None  # as the repository's settings say, and only once
    report = session.apply(sorted(ids), wait=wait)
    if (report["problems"] or {}).get("rules"):  # nor around these
        show()
        ctx.gh.status(head_sha(ctx), "failure", "The repository's rules stopped it", comment.get("html_url"))
        raise Refusal(_plain(report["problems"]["rules"]))
    if (report["problems"] or {}).get("budget"):  # nothing was touched, and "anyway" is no way around it
        show()
        ctx.gh.status(head_sha(ctx), "failure", "Over the budget across agents", comment.get("html_url"))
        raise Refusal(report["problems"]["budget"])
    if report["problems"] and cmd.get("anyway"):
        accept = [d["key"] for d in report["problems"]["drift"]]
        force = list(report["problems"]["units"])
        report = session.apply(sorted(ids), accept=accept, force=force, wait=wait)
    later = report.get("later")
    if later:
        ids -= set(later["ids"])
    session.live = False
    session.state.pop("round", None)
    session.save()
    names = lambda ids_: _names([session.units[i]["n"] for i in ids_])  # noqa: E731
    receipt = []
    for u in sorted(session.units.values(), key=lambda u: u["n"]):
        if u["id"] in ids or u["id"] in report["applied"]:
            receipt.append("%s %s %s: %s" % (EMOJI.get(u["status"], ""), _no(u["n"]), _plain(_short(session._title(u), 200)), u["status"]))
    receipt.append("Applied by %s on %s%s.%s" % ("@" + actor if actor else "a merge", _now().replace("T", " ").replace("Z", " UTC"),
                                                  (" ([run](%s))" % ctx.run_url) if ctx.run_url else "",
                                                  " The rules in `.github/rehearse.json` were version %s." % policy["version"] if policy else ""))
    really = [i for i in report["applied"] if session.units[i]["status"] == APPLIED]  # without those whose condition didn't hold
    session.record("Rehearse: applied %s (by %s)" % (_in_commit([session.units[i]["n"] for i in really]), actor or "merge"))
    late = show_what_happened(receipt=receipt, checks=report["problems"])
    sha_ = head_sha(ctx)
    if report["problems"]:
        units_ = report["problems"].get("units") or {}
        setup = [p["message"] for p in units_.values() if p.get("type") == "setup"]
        if setup and len(setup) == len(units_) and not report["problems"].get("drift"):
            ctx.gh.status(sha_, "failure", "Not set up yet", comment.get("html_url"))
            _reply(ctx, n, "Nothing was applied yet: %s" % _plain(setup[0]), comment_id, "confused")
            return 1
        ctx.gh.status(sha_, "failure", "Something changed since the rehearsal", comment.get("html_url"))
        _reply(ctx, n, "\n".join(["Nothing was applied: something changed since the rehearsal. It's shown in the changeset "
                                  "comment. Comment `/rehearse apply anyway` to apply regardless."] + late), comment_id, "confused")
        return 1
    skipped = [u for u in session.units.values() if u["id"] in ids and u["status"] == SKIPPED]
    lines = []
    if report["applied"]:
        ok = [i for i in report["applied"] if session.units[i]["status"] == APPLIED]
        if ok:
            lines.append("✅ Applied %s." % names(ok))
    if skipped:
        lines.append("⏭️ Skipped %s: %s" % (names([u["id"] for u in skipped]),
                                           "its condition did not hold." if len(skipped) == 1 else
                                           "their conditions did not hold."))
    if report["stopped"]:
        lines.append("⛔ Stopped at %s: %s" % (_no(report["stopped"]["n"]), _plain(report["stopped"]["error"])))
        if report["not_applied"]:
            lines.append("Not applied: %s." % names(report["not_applied"]))
        back = [session.units[i]["n"] for i in (session.partway() or {}).get("ids", [])
                if (session.undo_plan(session.units[i]) or {}).get("can")]
        if back:
            lines.append("To take back what had already happened, comment `/rehearse undo %s`." % (
                " ".join(str(k) for k in back)))
    if later:
        many, there = len(later["ids"]) > 1, time.strftime("%H:%M UTC", time.gmtime(later["until"]))
        lines.append("⏳ %s can't be taken back, so %s until **%s** in case somebody changes their mind. Comment `/rehearse stop` to stop %s, or untick %s in the list." % (
            names(later["ids"]), "they wait" if many else "it waits", there, "them" if many else "it", "one of them" if many else "it"))
    if waiting:
        lines.append(waiting.lstrip("\n"))
    lines += [_plain(x) for x in report.get("after") or []]
    lines += late
    left = [u for u in session.units.values() if u["status"] in PENDING]
    state = "failure" if report["stopped"] else "success" if not left else "pending"
    ctx.gh.status(sha_, state, "Rehearse: %d applied, %d waiting" % (
        sum(1 for u in session.units.values() if u["status"] == APPLIED), len(left)), comment.get("html_url"))
    _reply(ctx, n, "\n".join(lines) + "\n\nThe receipt is in %s`.rehearse/%s/`.%s" % (
        "" if late else "the changeset comment and in ", info["sid"], "\n\n" + COMPANIES if plan == "free" and ctx.organization else ""),
        comment_id, "rocket" if not report["stopped"] else "confused")
    ctx.summary("\n".join(lines))
    if later:
        return _give_time(ctx, n, cmd, actor, comment_id, [session.units[i]["n"] for i in later["ids"]], later["until"])
    return 1 if report["stopped"] else 0


def _give_time(ctx, n, cmd, actor, comment_id, numbers, until):
    """Time to change one's mind (grace.py): this run waits, and then does the rest like a second approval, with every check once more. Whoever may
    approve here can stop it with a word. Their own comment starts a run too, but that one only comes when this one is over."""
    base, heard, over = ctx.gh.pull(n)["base"]["ref"], set(), False
    who = Approvers(ctx, load_policy(ctx, base), base)
    while not over:
        over = time.time() >= until  # and one last look
        time.sleep(0 if over else min(LOOK_FOR_STOP, max(0.05, until - time.time())))
        for c in ctx.gh.comments(n):
            newer = c["id"] > comment_id if comment_id else (c.get("created_at") or "") >= (cmd.get("at") or "")
            said = parse_command(c.get("body")) if newer and c["id"] not in heard else None
            heard.add(c["id"])
            by = (c.get("user") or {}).get("login")
            if said and said["verb"] in ("stop", "discard", "undo") and REPLY not in (c.get("body") or "") and ctx.gh.own_words(c) and (
                    actor == by or who.may_approve(by) or who.is_owner(by)):
                if said["verb"] == "stop":
                    ctx.gh.react(c["id"], "+1")
                events.emit("apply.called_off", repository=ctx.repo, pull_request=n, changes=numbers, actor={"type": "person", "name": by, "via": "github", "pull_request": n})
                _reply(ctx, n, "✋ Stopped by @%s: %s didn't happen. %s still in the list." % (by, _names(numbers), "They're" if len(numbers) > 1 else "It's"))
                return 0
    found = find_changeset_comment(ctx, n)
    boxes = ticks(found[0]["body"]) if found else {}
    left = [k for k in numbers if boxes.get(k)]  # an unticked one was stopped as well
    if not left:
        _reply(ctx, n, "✋ %s didn't happen, because %s unticked meanwhile." % (_names(numbers), "they were" if len(numbers) > 1 else "it was"))
        return 0
    ctx.say("the time to change one's mind is over")
    return _command(ctx, n, dict(cmd, numbers=left, all=False, waited=True), actor, comment_id)


def _opinion(found):
    """What the judge said, as an opinion."""
    if found.get("problem"):
        return "Your AI judge couldn't say anything: %s" % _plain(found["problem"])
    says = {"reject": "leave it out", "look": "look closely", "fine": "looks fine"}
    lines = ["- %s: **%s**%s" % (_no(k), says[x["say"]], ". " + _plain(x["why"]) if x["why"] else "") for k, x in sorted(
        found["changes"].items(), key=lambda kv: (("reject", "look", "fine").index(kv[1]["say"]), kv[0]))]
    return "**A second opinion from your AI judge.** It decides nothing and can be wrong: it read what the agent wrote, which can sway it.\n\n" + \
        "\n".join(([_plain(found["summary"]) + "\n"] if found["summary"] else []) + _more(lines, "more", 40))


# by the clock: nobody has to comment for this

def tend(ctx):
    """Look at every open pull request with changes waiting: tell the next people when it has taken too long, do what the rules
    allow by themselves, and ask the judge once. For the events schedule, workflow_run and workflow_dispatch."""
    page, bad = 1, 0
    while page:
        found = ctx.gh.request("GET", "/repos/%s/pulls?state=open&per_page=100&page=%d" % (ctx.repo, page)) or []
        for pr in found:
            n = int(pr["number"])
            try:
                if (pr["head"].get("repo") or {}).get("full_name") != ctx.repo:
                    continue
                at = find_changeset_comment(ctx, n)
                if not at or not at[1].get("pending") or not governance_of(load_policy(ctx, pr["base"]["ref"])):
                    continue
                with events.acting({"type": "rule", "name": "the clock", "via": "github", "pull_request": n}):
                    _command(ctx, n, {"verb": "apply", "numbers": [], "all": False, "anyway": False, "tend": True, "at": None}, None, None)
            except (GitHubError, Refusal, CantSee, Elsewhere, SystemExit) as e:  # a person who comments is told the same
                ctx.say("#%d: %s" % (n, e))
            except Exception:  # noqa: BLE001 - one broken changeset must not keep the others waiting
                traceback.print_exc()
                bad = 1
        page = page + 1 if len(found) == 100 else 0
    return bad


def _tend(ctx, n, session, who, info, marker, show, since):
    g, now = session._governance(), time.time()
    waiting = lambda: [u for u in sorted(session.units.values(), key=lambda u: u["n"]) if u["status"] in PENDING]  # noqa: E731
    # what is allowed in advance happens first, so that nobody is called for it. Each change gets one try: after that it waits
    tried, done = set(_numbers(marker.get("tried"))), []
    again = session._lets() and any(r.do == "allow" for r in g.all()) or any(p.limits for p in g.policies)
    while again:
        again = False
        for u in waiting():
            if u["n"] in tried or u["status"] != STAGED or any(session.units[d]["status"] != APPLIED for d in session.deps(u)):
                continue
            verdict = session._judged(u, g)
            if not verdict.allowed or session.doubts(u) or who.missing_owners(lambda _: set(), [u]):
                continue
            tried.add(u["n"])
            marker["tried"] = _packed(sorted(tried))
            show()  # on record before anything happens
            session.live = True
            try:
                said = session._by_rule(u, verdict)
            finally:
                session.live = False
                session.state.pop("round", None)
                session.save()
            if said:
                done.append((u, u.get("by_rule")))
                again = True  # its result may be what another change was waiting for
    if done:
        session.record("Rehearse: applied %s, as the rules allow" % _in_commit([u["n"] for u, _ in done]))
        show()
        _reply(ctx, n, "\n".join("%s %s %s" % (EMOJI.get(u["status"], ""), _no(u["n"]), "happened: \"%s\" allows it in advance." % _plain(rule) if rule else
                                                "was allowed in advance, but waits for a person: %s" % _plain(_short(u.get("error") or "something changed since the rehearsal", 300)))
                                 for u, rule in done))
    left = waiting()
    if left:
        verdicts = {u["id"]: session._judged(u, g) for u in left}
        due = {(s, tuple(p)): None for s, p in g.escalate}  # who is told, after how long, and about which changes
        for r in g.rules:
            about = [u["n"] for u in left if r in verdicts[u["id"]].asks]
            if r.escalate and about:
                due.update({(s, tuple(p)): about for s, p in r.escalate})
        told = list(info.get("told") or [])
        for (seconds, people), about in sorted(due.items(), key=lambda kv: kv[0]):
            mark = "%d:%s" % (seconds, ",".join(people))
            if now - since < seconds or mark in told:
                continue
            told.append(mark)
            marker["told"] = told
            show()
            ns = about or [u["n"] for u in left]
            _reply(ctx, n, "⏰ %s: %s been waiting for %s. Your approval counts here now as well: comment `/rehearse approve`, or `/rehearse apply`." % (
                " ".join("@" + p.lstrip("@") for p in people), _names(ns) + (" has" if len(ns) == 1 else " have"), alerts.about(seconds)))
            events.emit("approval.escalated", repository=ctx.repo, pull_request=n, after=alerts.about(seconds), to=list(people), changes=ns)
        if g.judge and not info.get("judged"):
            marker["judged"] = True
            show()
            _reply(ctx, n, _opinion(session.advise()))
    if done:
        ctx.gh.status(head_sha(ctx), "pending" if left else "success", "%d change%s waiting for approval" % (
            len(left), " is" if len(left) == 1 else "s are") if left else "Everything in the changeset is dealt with")
    return 0


def _start_demo_world(ctx, path):
    """The demo's pretend helpdesk, on the port the demo agent used."""
    with open(path, "rb") as f:
        demo = json.loads(f.read().decode("utf-8"))
    from .demo import Helpdesk
    try:
        Helpdesk(ctx.say, port=int(demo.get("helpdesk_port", 8765)))
    except OSError:
        pass
    if demo.get("email_dir"):
        os.environ["REHEARSE_EMAIL_DIR"] = os.path.join(ctx.root, demo["email_dir"])


# the demo agent, for this repository's own demo pull requests

def demo_agent(ctx):
    from .demo import Helpdesk, make_world, scripted_agent
    from .mcpclient import MCPClient
    base = os.path.join(ctx.root, "demo")
    ws, db = os.path.join(base, "workspace"), os.path.join(base, "workspace", "shop.db")
    if not os.path.exists(db):
        make_world(base)
    desk = Helpdesk(ctx.say, port=8765)
    home = tempfile.mkdtemp(prefix="rehearse-demo-")
    env = dict(os.environ, REHEARSE_HOME=home, PYTHONPATH=os.pathsep.join(
        filter(None, [os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.environ.get("PYTHONPATH")])))
    client = MCPClient([sys.executable, "-m", "rehearse", "serve", "--workspace", ws, "--sqlite", db,
                        "--no-apply-now", "--new"], env=env)
    try:
        client.start()
        scripted_agent(client, desk.url, ctx.say)
    finally:
        client.close()
    session_dir = _latest_session(home, workflow_run())
    with open(os.path.join(session_dir, "demo.json"), "w", encoding="utf-8") as f:
        json.dump({"helpdesk_port": 8765, "email_dir": "demo/outbox"}, f)
    os.environ["REHEARSE_EMAIL_DIR"] = os.path.join(ctx.root, "demo", "outbox")  # as the apply will have it
    return publish(ctx, session_dir)


WORKFLOW = """\
# Rehearse: review what an AI agent wants to do on the pull request, then apply exactly what you approve, once.
# Approve with a comment such as `/rehearse apply`, from anywhere, including the GitHub mobile app.
name: Rehearse
on:
  issue_comment:
    types: [created, edited]
  pull_request_review:
    types: [submitted]
  # Reports the "rehearse" check on every pull request, so you can require it before merging
  # (Settings, Rules, Require status checks to pass, rehearse).
  pull_request:
    types: [opened, reopened, synchronize, closed]
  # With `rules` or `escalate` in .github/rehearse.json: look at what is waiting without anyone commenting, on time and as soon as
  # the agent's own workflow is done. On a private repository each look takes a minute of your GitHub Actions allowance:
  # about 260 a month like this, hourly on workdays (UTC), and about 720 for every hour of every day. Public ones pay nothing.
  # schedule:
  #   - cron: "7 7-18 * * 1-5"
  # workflow_run:
  #   workflows: ["Agent"]  # the name of your agent's workflow
  #   types: [completed]
  merge_group:  # a merge queue waits for this workflow when the check is required
permissions:
  contents: write
  pull-requests: write
  issues: write
  statuses: write
concurrency:  # one at a time for each pull request, and none is dropped
  group: rehearse-${{ github.event.issue.number || github.event.pull_request.number || github.ref }}
  queue: max
jobs:
  rehearse:
    if: ${{ github.event.pull_request || (github.event.issue.pull_request && contains(github.event.comment.body, 'rehearse')) || github.event.schedule || github.event.workflow_run }}
    runs-on: ubuntu-latest
    steps:
      - uses: dennisgbay22-rgb/rehearse@v1
        with:
          # The key of your plan. Without one, a public repository has what is free for noncommercial use: %s
          license-key: ${{ secrets.REHEARSE_LICENSE_KEY }}
          # When to apply: comment (/rehearse apply). Add review to apply on an approving review too, or merge to apply
          # once the pull request is merged (Pro and up): comment,review,merge
          apply-on: comment
          # Only when approvers or CODEOWNERS name teams, such as @acme/payments: a token that may read your
          # organization's members. The run's own token can't.
          # org-token: ${{ secrets.ORG_READ_TOKEN }}
          # Secrets the agent may use, each bound to the hosts it may be sent to:
          # secrets: |
          #   STRIPE_KEY@api.stripe.com
        # env:
        #   STRIPE_KEY: ${{ secrets.STRIPE_KEY }}
""" % SITE


def init(root):
    path = os.path.join(root, ".github", "workflows", "rehearse.yml")
    if os.path.exists(path):
        print("%s already exists" % path)
        return 1
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(WORKFLOW)
    print("Wrote %s" % path)
    print("Commit it, then end your agent's workflow with:")
    print("    - uses: dennisgbay22-rgb/rehearse@v1")
    print("      with:")
    print("        mode: publish")
    return 0


def main(mode, env=None):
    if mode == "init":
        return init(os.getcwd())
    ctx = Context(env)
    if mode == "run":
        # the pull request is checked out apart from the workflow's own workspace, which may hold the action itself
        ctx.root = os.path.abspath(ctx.env.get("REHEARSE_WORKDIR") or os.path.join(
            ctx.env.get("RUNNER_TEMP") or tempfile.gettempdir(), "rehearse-pr-%d" % os.getpid()))
    if not ctx.repo or not ctx.token:
        print("rehearse github %s runs inside GitHub Actions (GITHUB_REPOSITORY and GITHUB_TOKEN are needed)" % mode)
        return 2
    tell = alerts.start(where=ctx.repo, plan=lambda: licence(ctx, ctx.private)[0], log=ctx.say,
                        or_else=" If you have it, give this step your key too, in `license-key`.")
    try:
        if mode == "publish":
            return publish(ctx)
        if mode == "demo-agent":
            return demo_agent(ctx)
        return run(ctx)
    except (GitHubError, Refusal) as e:
        ctx.say(str(e))
        ctx.summary("Rehearse: %s" % (_trouble(e) if isinstance(e, GitHubError) else e))
        return 1
    finally:
        if tell:
            tell.close()
