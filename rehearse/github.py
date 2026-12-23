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
import copy
import email.utils
import hashlib
import html
import importlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

from . import __version__, budgets, events, plugins
from .applying import seal
from .core import (APPLIED, APPLYING, CONFLICT, DISCARDED, FAILED, PENDING, SECRET_HEADERS, SECRET_RE, SKIPPED, STAGED,
                   TOKEN_RE, UNKNOWN, Store, _opener, atomic_write, parse_secrets, refs_in, sha, visible)
from .session import Session, workflow_run

POLAR_ORG = "6ad1602a-1bff-4794-9052-2145dcfc4c48"
BENEFITS = {"team": "68b94b96-18b7-4a6e-ba37-6959bcd5f7e6",   # licence-key benefits in Polar
            "pro": "8282adce-18a8-45b8-b50b-7a08349cc4c0",
            "enterprise": "25f8a995-e970-4a57-a9db-c5b23826cd12"}
CHECKOUT = {"pro": "https://buy.polar.sh/polar_cl_buRpG90vXmcnqbZq9JffFkeUCGAQgHeAO1yZs19Ixm4",
            "team": "https://buy.polar.sh/polar_cl_YCtrZ85fBdFu9W3hNIzDXRnG8SD7ScCYkxeHy3H0IVj"}
SITE = "https://dennisgbay22-rgb.github.io/rehearse/"
VALIDATE_URL = "https://api.polar.sh/v1/customer-portal/license-keys/validate"
BOT_NAME = "github-actions[bot]"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
MARK_RE = re.compile(r"<!-- rehearse:changeset ([A-Za-z0-9+/=]+) -->")
TICK_RE = re.compile(r"^- \[( |x|X)\] \*\*#(\d+)\b", re.M)
FENCED_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^ {0,3}\1[`~]*[ \t]*$|\Z)", re.M | re.S)
CMD_RE = re.compile(r"^[ \t]*/rehearse\b([^\n]*)", re.M | re.I)
REPLY = "<!-- rehearse:reply -->"
LIST_START, LIST_END = "<!-- rehearse:list %s -->", "<!-- rehearse:end %s -->"
EMOJI = {STAGED: "⏳", CONFLICT: "⛔", FAILED: "⛔", UNKNOWN: "❓", APPLIED: "✅", SKIPPED: "⏭️", APPLYING: "🔄"}
PROGRESS = ("applying_hash",)  # what approving adds to a change's payload
KIND = {"file": "File", "db": "Database", "web": "Web request", "email": "Email", "tool": "Tool"}
MAX_COMMENT = 60000
LOOK_AGAIN = 5  # seconds between two looks while another run is working on the same changeset


class GitHubError(Exception):
    pass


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

    def request(self, method, path, body=None, ok404=False):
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
            raise GitHubError("%s %s: HTTP %d %s" % (method, path.split("?")[0], e.code,
                                                     e.read()[:300].decode("utf-8", "replace")))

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
        return self.request("POST", self.r("/issues/%d/comments" % n), {"body": body})

    def get(self, comment_id):
        return self.request("GET", self.r("/issues/comments/%d" % comment_id))

    def own_words(self, comment):
        """Whether a comment still says what its author wrote. On GitHub, everyone with write access can edit it."""
        if (comment.get("updated_at") or comment.get("created_at")) == comment.get("created_at"):
            return True
        try:
            found = self.request("POST", self.graphql, {"variables": {"id": comment.get("node_id")}, "query": (
                "query($id: ID!) { node(id: $id) { ... on IssueComment { lastEditedAt editor { login } } } }")})
            node = found["data"]["node"]
            return not node["lastEditedAt"] or node["editor"]["login"] == comment["user"]["login"]
        except (GitHubError, KeyError, TypeError):
            return False

    def edit(self, comment_id, body):
        return self.request("PATCH", self.r("/issues/comments/%d" % comment_id), {"body": body})

    def react(self, comment_id, content):
        try:
            made = self.request("POST", self.r("/issues/comments/%d/reactions" % comment_id), {"content": content})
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

    def status(self, sha_, state, description, url=None):
        body = {"state": state, "context": "rehearse", "description": description[:140]}
        if url:
            body["target_url"] = url
        try:
            self.request("POST", self.r("/statuses/%s" % sha_), body)
        except GitHubError:
            pass

    def can_write(self, user):
        try:
            p = self.request("GET", self.r("/collaborators/%s/permission" % urllib.parse.quote(user)))
        except GitHubError:
            return False
        return p.get("permission") in ("admin", "write") or p.get("role_name") in ("admin", "maintain", "write")


# the run's surroundings

class Context:
    def __init__(self, env=None):
        env = dict(os.environ if env is None else env)
        self.env = env
        self.repo = env.get("GITHUB_REPOSITORY", "")
        self.token = env.get("GITHUB_TOKEN", "")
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
        run_id = env.get("GITHUB_RUN_ID")
        self.run_url = "%s/%s/actions/runs/%s" % (self.server, self.repo, run_id) if run_id else None

    def say(self, msg=""):
        print("rehearse: " + msg if msg else "", flush=True)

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


# git, with the run's token sent as a header and never written to disk

def _git(ctx, *args, check=True, input=None):
    cmd = ["git"]
    if ctx.token and ctx.remote.startswith("http"):
        auth = base64.b64encode(("x-access-token:" + ctx.token).encode("utf-8")).decode("ascii")
        cmd += ["-c", "http.%s/.extraheader=AUTHORIZATION: basic %s" % (ctx.server, auth)]
    # bytes in, not text: on Windows, Python would turn every \n on the way into \r\n
    r = subprocess.run(cmd + list(args), cwd=ctx.root, capture_output=True,
                       input=None if input is None else input.encode("utf-8"))
    r.stdout, r.stderr = (x.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
                          for x in (r.stdout, r.stderr))
    if check and r.returncode != 0:
        raise GitHubError("git %s failed: %s" % (args[0], (r.stderr or r.stdout).strip()[-400:]))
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


def commit_and_push(ctx, ref, paths, message, own=None):
    """Commit these paths and push them, on top of whatever others pushed meanwhile. own is the changeset's folder. Only one
    run at a time may write there: if it has changed on GitHub since this run read it, nothing is pushed (Elsewhere)."""
    remote = "refs/remotes/origin/%s" % ref

    def record(at):
        return _git(ctx, "rev-parse", "-q", "--verify", "%s:%s" % (at, own), check=False).stdout.strip()
    read = ctx.records.setdefault(own, record(remote)) if own else None
    present = [p for p in paths if os.path.exists(os.path.join(ctx.root, p))]
    gone = [p for p in paths if p not in present]
    if present:
        _git(ctx, "add", "-A", "--", *present)
    if gone:
        _git(ctx, "rm", "-q", "-r", "--cached", "--ignore-unmatch", "--", *gone)
    if _git(ctx, "diff", "--cached", "--quiet", check=False).returncode == 0:
        return False
    _git(ctx, "commit", "-q", "-m", message)
    for _ in range(3):
        pushed = _git(ctx, "push", "-q", "origin", "HEAD:refs/heads/%s" % ref, check=False)
        if pushed.returncode == 0:
            _git(ctx, "update-ref", remote, "HEAD")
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
        for name in (u["payload"].get("base_blob"), u["payload"].get("final_blob")) if u["kind"] == "file" else ():
            if name and not os.path.exists(os.path.join(dest, "blobs", name)):
                Store(dest).put_blob(source.blob(name))
    for name in ("receipt.txt", "demo.json"):
        if os.path.exists(os.path.join(session_dir, name)) and not os.path.exists(os.path.join(dest, name)):
            shutil.copyfile(os.path.join(session_dir, name), os.path.join(dest, name))
    for u in state["units"].values():  # a credential typed into a header would end up in the repository
        if u["kind"] == "web" and u["status"] in PENDING:
            for k, v in (u["payload"].get("headers") or {}).items():
                if k.lower() in SECRET_HEADERS and not SECRET_RE.search(str(v)):
                    raise Refusal("Change #%d has a credential typed straight into its %s header, and Rehearse "
                                  "won't commit credentials to the repository. Give the agent the secret with "
                                  "`secrets:` in the workflow, and have it write ${secret:NAME} instead."
                                  % (u["n"], k))
    state["reads"] = [r for r in state.get("reads", []) if not any(
        k.lower() in SECRET_HEADERS and not SECRET_RE.search(str(v)) for k, v in (r.get("headers") or {}).items())]
    atomic_write(os.path.join(dest, "state.json"), json.dumps(state, indent=1, ensure_ascii=False).encode("utf-8"),
                 0o644)
    return state["session"], dest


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
            raise Refusal("Change #%d was already dealt with on the pull request (%s), and the agent has changed it since, "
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
        with open(os.path.join(blobs, name), "rb") as f:
            if sha(f.read()) != name:
                raise Refusal("The changeset's stored content `%s` was changed after it was published, so nothing "
                              "was applied. Run the agent again to publish a fresh changeset." % name[:12])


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
        self.folder = _rel(os.path.abspath(cdir), ctx.root)
        self.recorded = {}  # each change's status, as the branch has it
        self.shared = None  # the budget every agent in the repository shares (repository_budget)
        self._tmp_home = tempfile.mkdtemp(prefix="rehearse-home-")
        super().__init__(home=self._tmp_home, session_dir=cdir, start_review=False, log=ctx.say,
                         secret_hosts=ctx.secret_hosts, apply_now=False, watch_outside=False,
                         read_tools=(ctx.env.get("REHEARSE_READ_TOOLS") or "").replace(",", " ").split())
        self.recorded = {i: u["status"] for i, u in self.units.items()}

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

    def save(self):
        if self.live:
            self.state["round"] = time.time()  # for another run that looks at this moment
        atomic_write(os.path.join(self.dir, "state.json"), json.dumps(
            relativize(self.state, self.ctx.root), indent=1, ensure_ascii=False).encode("utf-8"), 0o644)
        if self.live and self.ref:
            self.record("Rehearse: progress on changeset %s" % self.state["session"])

    def record(self, message):
        """Put the changeset's state in the branch. If that can't be done after something happened, say what did."""
        try:
            commit_and_push(self.ctx, self.ref, self.persist_paths(), message, own=self.folder)
        except (GitHubError, Elsewhere) as e:
            lost = [u for u in self.units.values() if u["status"] in (APPLIED, UNKNOWN) and self.recorded.get(u["id"]) != u["status"]
                    and not (u["kind"] == "file" or u["kind"] == "db" and self.sqlite and _inside(self.sqlite, self.ctx.root))]
            if not lost:
                raise
            raise GitHubError("%s This could not be recorded in the branch (%s). Before you approve anything else here, discard %s: "
                              "`/rehearse discard %s`." % (" ".join("#%d %s." % (u["n"], (
                                  "was done (%s)" % _result_line(u) if _result_line(u) else "was done") if u["status"] == APPLIED
                                  else "may or may not have been done") for u in lost),
                                  "another run changed it at the same moment" if isinstance(e, Elsewhere) else _plain(e),
                                  "it" if len(lost) == 1 else "them", " ".join(str(u["n"]) for u in lost)))
        self.recorded = {i: u["status"] for i, u in self.units.items()}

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
            "all": "all" in rest, "anyway": "anyway" in rest}


def _fence(text, lang=""):
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    ticks_ = "`" * max(3, longest + 1)
    return "%s%s\n%s\n%s" % (ticks_, lang, text.rstrip("\n"), ticks_)


def _short(v, n=120):
    t = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    t = " ".join(t.split())  # on one line, so that it can't start a line of its own
    return t if len(t) <= n else t[:n] + "…"


def _plain(text):
    """Text from the agent or a service, shown exactly as it is: nothing in it formats, links, hides or notifies."""
    words = []
    for w in str(text).split():
        w = w.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        if not w.startswith(("http://", "https://")):
            w = re.sub(r"([\\`*_~\[\]|])", r"\\\1", w)
        words.append(re.sub(r"(?<![\w.+/-])@(?=\w)", "@<!-- -->", w))
    return " ".join(words)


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


def _result_line(u):
    r = u.get("result")
    if u["status"] == SKIPPED:
        return _plain(u.get("error") or "Skipped.")
    if r is None:
        return ""
    if isinstance(r, dict):
        keys = [k for k in ("id", "number", "url", "html_url", "location", "message_id", "path", "changes")
                if k in r]
        if keys:
            return ", ".join("%s %s" % (k, _plain(_short(r[k], 80))) for k in keys[:3])
    return _plain(_short(r, 100))


def _details(u, resolved, starts):
    d = u["detail"]
    out = []
    if u["kind"] == "file":
        out.append("%s %s" % ({"create": "Creates", "edit": "Edits", "delete": "Deletes"}[d["action"]], _code(d["path"])))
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


def _pieces(session, ticked):
    """What every changeset comment shows: (what the session holds, the diagram, the list, what is done, each change in
    full)."""
    ch = session.changes()
    units = ch["units"]
    root = getattr(getattr(session, "ctx", None), "root", None)
    for u in units:
        if u["kind"] == "db" and root:
            u["detail"] = dict(u["detail"], database=_rel(u["detail"]["database"], root))
        kind = KIND.get(u["kind"], "")
        if u["title"].startswith(kind + ": "):
            u["title"] = u["title"][len(kind) + 2:]
    pend = [u for u in units if u["status"] in PENDING]
    done = [u for u in units if u["status"] in (APPLIED, SKIPPED, APPLYING)]
    by_id = {u["id"]: u for u in units}
    rows = []
    for u in pend:
        uses = [by_id[d]["n"] for d in u["deps"] if d in by_id]
        rows.append("- [%s] **#%d %s:** %s %s%s" % (
            "x" if ticked.get(u["n"], True) else " ", u["n"], KIND.get(u["kind"], u["kind"]),
            _plain(_short(u["title"], 90)), EMOJI.get(u["status"], ""),
            " (uses %s)" % ", ".join("#%d" % n for n in uses) if uses else ""))
    finished = []
    for u in done:
        line = "- %s **#%d %s:** %s" % (EMOJI.get(u["status"], ""), u["n"], KIND.get(u["kind"], u["kind"]),
                                       _plain(_short(u["title"], 90)))
        res = _result_line(u)
        finished.append(line + (" → " + res if res else ""))
    details = ["<details><summary>#%d %s</summary>\n\n%s\n\n</details>" % (
        u["n"], re.sub(r"(?<![\w.+/-])@(?=\w)", "@<!-- -->", html.escape(_short(u["title"], 100), quote=False)),
        _details(u, ch["resolved"], session.upstream_cmds)) for u in pend + done]
    return ch, visible(_graph(units)), visible("\n".join(rows)), visible("\n".join(finished)), [visible(d) for d in details]


def _bare(text):
    """A comment's text without its boxes and white space, which can change without changing what it says."""
    return "".join(re.sub(r"^- \[[ xX]\] (?=\*\*#)", "- ", text.replace("\r\n", "\n"), flags=re.M).split())


def shows(body, session):
    """Whether a changeset comment shows exactly what is in the branch: the whole list, what is done, and every change in
    full, with nothing around them that could hide or imitate them. Everyone with write access can edit a comment."""
    info = read_marker(body) or {}
    if info.get("v", 1) < 2:  # posted by Rehearse 0.3.4 or older, where the agent's text could look like the list
        return False
    rest = _bare(MARK_RE.sub("", body, count=1))
    _, graph, rows, finished, details = _pieces(session, {})
    for k, piece in enumerate([graph, rows, finished] + details):
        if _bare(piece) not in rest:
            if k > 2 and len(body) + len(piece) + 600 > MAX_COMMENT:
                break  # the last details are left out when they don't fit
            return False
        rest = rest.replace(_bare(piece), "", 1)
    for mark in (LIST_START, LIST_END):
        rest = rest.replace(_bare(mark % info.get("digest")), "", 1)
    rest = re.sub(r"<sub>[^<]*</sub>", "", rest.replace("@<!---->", ""))
    return "<" not in rest and not re.search(r"[-+*.)]\[[xX]?\]", rest)


def render(session, ticked, info):
    """The changeset comment."""
    ch, graph, rows, finished, details = _pieces(session, ticked)
    units = ch["units"]
    pend = [u for u in units if u["status"] in PENDING]
    by_id = {u["id"]: u for u in units}
    marker = dict(info.get("marker") or {})
    marker.update({"sid": ch["session"], "digest": session_digest(session), "reads": reads_digest(session), "v": 2,
                   "deps": {str(u["n"]): [by_id[d]["n"] for d in u["deps"] if d in by_id] for u in units},
                   "pending": [u["n"] for u in pend]})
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
        if not drift and not problems:
            parts.append("✅ Checked: nothing the agent read or changed has moved since the rehearsal.")
        if setup:
            parts.append("> [!NOTE]\n> **Before these can be applied:**" + "".join(
                "\n> - #%d: %s" % (by_id[uid]["n"], _plain(p["message"])) for uid, p in setup.items() if uid in by_id))
        if drift or problems:
            lines = ["> [!WARNING]\n> **Something changed since the rehearsal.** Nothing will be applied until you "
                     "look. Comment `/rehearse apply anyway` to apply regardless."]
            for d in drift[:10]:
                lines.append(">\n> - %s: %s" % (_plain(_short(d["what"], 80)), _plain(d["message"])))
                for path, then, now in (d.get("diffs") or [])[:3]:
                    lines.append(">   - %s: %s" % (_plain(path), "changed" if then is None and now is None else "%s then, %s now" % tuple(
                        "something else" if x is None else "“%s”" % _plain(_short(x, 60)) for x in (then, now))))
            for uid, p in list(problems.items())[:10]:
                if uid in by_id:
                    lines.append(">\n> - #%d: %s" % (by_id[uid]["n"], _plain(p["message"])))
            parts.append("\n".join(lines))
        if checks.get("outside"):
            parts.append("> [!CAUTION]\n> %d file(s) changed outside Rehearse while the agent worked: %s. Those "
                         "changes are already real and not part of this changeset." % (
                             len(checks["outside"]), ", ".join(_plain(o["path"]) for o in checks["outside"][:8])))
    if info.get("approvals") is not None:
        need, have = info["approvals"]
        parts.append("**Approvals:** %d of %d needed%s." % (len(have), need, (": " + ", ".join(
            "@" + h for h in sorted(have))) if have else ""))
    if ch.get("across"):
        parts.append(re.sub(r"^(Budget across agents:)", r"**\1**", ch["across"]))
    if graph:
        parts.append(graph)
    if rows:
        name = marker["digest"]
        parts.append("%s\n\n%s\n\n%s" % (LIST_START % name, rows, LIST_END % name))
    if finished:
        parts.append("**Done**\n\n" + finished)
    if info.get("receipt"):
        parts.append("**Receipt**\n\n" + "\n".join("- " + r for r in info["receipt"]))
    footer = ("<sub>Commands: `/rehearse apply` (the ticked changes), `/rehearse apply 1 3`, `/rehearse apply anyway`, "
              "`/rehearse approve`, `/rehearse discard 2`, `/rehearse check`. They work from the GitHub mobile app "
              "too. [Rehearse](%s) %s</sub>" % (SITE, __version__))
    parts = [visible(p) for p in parts]
    body = "\n\n".join(parts + details + [footer])
    while len(body) > MAX_COMMENT and details:
        details.pop()
        body = "\n\n".join(parts + details + ["<sub>Some details were left out to fit in a comment; they are in "
                                              "`.rehearse/%s/`.</sub>" % ch["session"], footer])
    return body


def retick(body, ticked, note=None):
    """Change only the boxes (and the note) of a changeset comment."""
    def box(m):
        n = int(m.group(2))
        return "- [%s] **#%d" % ("x" if ticked.get(n, m.group(1).lower() == "x") else " ", n)
    start, end = _list_in(body)
    body = body[:start] + TICK_RE.sub(box, body[start:end]) + body[end:]
    body = re.sub(r"\n\n> (Unticking|Ticking|Also)[^\n]*", "", body)
    if note:
        body = re.sub(r"(Unticking a change also unticks everything that uses its result\.)",
                      r"\1\n\n> " + note.replace("\\", "\\\\"), body, count=1)
    return body


# licences

def licence(ctx, private):
    """(plan, problem). Public repositories need no licence. Polar is asked directly; there is no licence server."""
    if not private:
        return "public", None
    plan, problem = signed_licence(ctx)
    if plan:
        return plan, None
    if not ctx.license_key:
        return None, problem or "no key"
    url = ctx.env.get("REHEARSE_LICENSE_URL") or VALIDATE_URL
    reached = False
    for plan in ("team", "pro", "enterprise"):
        body = {"key": ctx.license_key, "organization_id": POLAR_ORG}
        if BENEFITS.get(plan):
            body["benefit_id"] = BENEFITS[plan]
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json",
                                              "User-Agent": "rehearse/" + __version__})
        try:
            with _opener(url).open(req, timeout=15) as r:
                if r.status == 200:
                    return plan, None
        except urllib.error.HTTPError as e:
            if e.code in (400, 404, 422):
                reached = True
                continue
        except (urllib.error.URLError, OSError, ValueError):
            pass
    if reached:
        return None, "not valid"
    return "unverified", None  # Polar could not be reached: never block a team's work on our account


def signed_licence(ctx):
    """(plan, problem) from a signed Rehearse Enterprise licence. The Enterprise package checks it, with no network."""
    if not ((ctx.env.get("REHEARSE_LICENSE") or "").strip() or ctx.env.get("REHEARSE_LICENSE_FILE")):
        return None, None
    if plugins.ENTERPRISE not in plugins.load().names:
        return None, ("A signed licence needs the Rehearse Enterprise package: unpack it in the workflow, and name its "
                      "folder in the Action's `enterprise-path`.")
    check = importlib.import_module(plugins.ENTERPRISE + ".licence")
    try:
        lic = check.current()
        if lic is None:
            return None, None
        check.require(lic.features[0])  # GitHub comes with every Enterprise licence, so any feature it names will do
    except check.LicenceError as e:
        return None, str(e)
    return "enterprise", None


def licence_text(problem):
    if problem not in ("no key", "not valid"):
        return ("This private repository's Rehearse Enterprise licence can't be used, so changes can be reviewed here but "
                "not applied. %s" % problem)
    links = []
    if CHECKOUT.get("pro"):
        links.append("[Pro](%s)" % CHECKOUT["pro"])
    if CHECKOUT.get("team"):
        links.append("[Team](%s)" % CHECKOUT["team"])
    trial = (" Start a 7-day free trial of %s, then" % " or ".join(links)) if links else " Get a licence at %s, then" % SITE
    what = "has no licence key" if problem == "no key" else "has a licence key that isn't valid"
    return ("Rehearse is free on public repositories. This private repository %s, so changes can be reviewed here "
            "but not applied.%s add the key as the repository secret `REHEARSE_LICENSE_KEY`." % (what, trial))


# policies

def load_policy(ctx, base_ref):
    """The approval policy. It comes from the base branch, so a pull request can't change its own rules, and from the
    default branch as well, so that pointing the pull request at another branch doesn't loosen them."""
    found = [p for p in (_policy_on(ctx, r) for r in dict.fromkeys([base_ref, ctx.default_branch])) if p]
    if len(found) < 2:
        return found[0] if found else None
    mine, main = found
    out = dict(main, **mine)
    if approval_rules(mine) or approval_rules(main):  # the stricter of the two, each time
        out["required_approvals"] = max(int(p.get("required_approvals") or 1) for p in found)
        kinds = [p.get("required_approvals_for") or {} for p in found]
        out["required_approvals_for"] = {k: max(int(x.get(k) or 0) for x in kinds) for k in {**kinds[0], **kinds[1]}}
        lists = [p["approvers"] for p in found if p.get("approvers")]
        out["approvers"] = [a for a in lists[0] if a in lists[-1]] if lists else []
        if lists and not out["approvers"]:
            raise Refusal("`.github/rehearse.json` on %s and on %s name no approver in common, so nobody can approve here."
                          % (base_ref, ctx.default_branch))
    limits = [p["budgets"] for p in found if p.get("budgets")]
    if len(limits) == 2 and all(isinstance(x, dict) for x in limits):  # every limit counts
        out["budgets"] = {k: ", ".join(str(x[k]) for x in limits if k in x) for k in {**limits[0], **limits[1]}}
    return out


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
    wrong = sorted(set(out) - {"approvers", "required_approvals", "required_approvals_for", "budgets"})
    if wrong:
        raise Refusal("%s has `%s`, which isn't a setting, so nothing was applied. The settings are `approvers`, `required_approvals`, "
                      "`required_approvals_for` and `budgets`." % (where, _short(wrong[0], 40)))
    people, kinds = out.get("approvers") or [], out.get("required_approvals_for") or {}
    if not isinstance(people, list) or not all(isinstance(a, str) and a.strip("@ ") for a in people):
        raise Refusal("%s: `approvers` must be a list of GitHub names, such as `[\"alice\", \"bob\"]`." % where)
    if not number(out.get("required_approvals") or 0) or not isinstance(kinds, dict) or not all(map(number, kinds.values())):
        raise Refusal("%s: the numbers of approvals must be whole numbers, such as `\"required_approvals_for\": {\"web\": 2}`." % where)
    try:
        kinds = {POLICY_KINDS[budgets.kind_of(k)]: v for k, v in kinds.items()}
    except ValueError:
        raise Refusal("%s: `required_approvals_for` has a kind of change that doesn't exist. The kinds are file, db, web, email and tool." % where)
    if "approvers" in out:
        out["approvers"] = [a.strip("@ ").lower() for a in people]  # GitHub takes names whatever their case
    if "required_approvals_for" in out:
        out["required_approvals_for"] = kinds
    return out


def approval_rules(policy):
    """Whether the policy says who must approve (Team and up), rather than only a budget (every paid plan)."""
    return any(k in (policy or {}) for k in ("approvers", "required_approvals", "required_approvals_for"))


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


def approvers_so_far(ctx, n, since, policy):
    """Who has approved since the changeset was published, going by each person's latest word. A bot's word doesn't count,
    nor does a comment that someone else has edited."""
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
    return {who for who, yes in latest.items() if yes and may_command(ctx, policy, who)}


def may_command(ctx, policy, who):
    allowed = set((policy or {}).get("approvers") or [])
    return bool(who) and (who.lower() in allowed if allowed else ctx.gh.can_write(who))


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


# publish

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
        try:
            made = ctx.gh.request("POST", ctx.gh.r("/pulls"), {
                "title": "Rehearse: %d change%s from an agent run" % (len(pend), "" if len(pend) == 1 else "s"),
                "head": ref, "base": base,
                "body": "An agent worked through Rehearse. Its changes are below, waiting for review."})
        except GitHubError as e:
            ctx.say("pushed the changeset to the branch %s, but could not open a pull request (%s). In the "
                    "repository settings, allow GitHub Actions to create pull requests, or open one by hand." % (
                        ref, e))
            return 1
        pr, created = made["number"], True
    plan, problem = licence(ctx, ctx.private)
    try:  # shown on the changeset, so a reviewer sees what is left before approving
        session.shared = repository_budget(ctx, load_policy(ctx, ctx.gh.pull(pr)["base"]["ref"]))
    except (Refusal, GitHubError) as e:
        ctx.say(str(e))
    checks = session.check()
    existing = find_changeset_comment(ctx, pr)
    body = render(session, {}, {"checks": checks, "marker": {"published": ctx.gh.now()},
                                "licence": licence_text(problem) if plan is None else None})
    if existing and existing[1].get("sid") == sid:
        posted = ctx.gh.edit(existing[0]["id"], body)
    else:
        if existing and existing[1].get("pending"):
            old = existing[1]
            ctx.gh.edit(existing[0]["id"], "### Rehearse: replaced\n\nThe agent ran again; its newer changeset is below. " + (
                "Nothing more from this one will be applied. What had been applied is in `.rehearse/%s/receipt.txt`." % old["sid"]
                if set(old.get("deps") or {}) - {str(k) for k in old["pending"]} else "Nothing from this one was applied."))
        posted = ctx.gh.comment(pr, body)
    ctx.gh.status(head_sha(ctx), "pending", "%d change%s waiting for approval" % (
        len(pend), "" if len(pend) == 1 else "s"), posted.get("html_url"))
    ctx.say("published changeset %s to pull request #%d%s" % (sid, pr, " (opened it)" if created else ""))
    events.emit("github.published", repository=ctx.repo, pull_request=pr, session=sid,
                changes=[session.notice_change(u) for u in sorted(session.units.values(), key=lambda x: x["n"])
                         if u["status"] in PENDING],
                actor={"type": "agent", "name": "agent", "via": "github"})
    ctx.summary("Rehearse published %d change%s for review on #%d." % (len(pend), "" if len(pend) == 1 else "s", pr))
    return 0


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
            policy = load_policy(ctx, ctx.gh.pull(n)["base"]["ref"])
            if not approval_rules(policy) or not may_command(ctx, policy, who.get("login")):
                return 0
        return command(ctx, n, {"verb": verb, "numbers": [], "all": False, "anyway": False, "at": review.get("submitted_at")},
                       who["login"], None)
    ctx.say("nothing to do for %s events" % name)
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
    deps = {int(k): v for k, v in (info.get("deps") or {}).items()}
    pending = set(info.get("pending") or [])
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
            names = ", ".join("#%d" % y for y in sorted(also))
            if now[k]:
                notes.append("Ticking #%d also ticked %s, which it uses." % (k, names))
            else:
                notes.append("Unticking #%d also unticked %s, which use%s its result." % (
                    k, names, "" if len(also) > 1 else "s"))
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
    if verb == "help":
        _reply(ctx, n, HELP, comment_id, "eyes")
        return 0
    if verb not in ("apply", "approve", "discard", "check"):
        _reply(ctx, n, "I don't know `/rehearse %s`.\n\n%s" % (verb, HELP), comment_id, "confused")
        return 0
    if comment_id:
        ctx.gh.react(comment_id, "eyes")
    who = {"type": "person", "name": actor or "a merge", "via": "github", "pull_request": n}
    events.emit("github.command", repository=ctx.repo, pull_request=n, command=verb, actor=who)
    try:
        with events.acting(who):
            for last in (False, False, True):
                try:
                    return _command(ctx, n, cmd, actor, comment_id)
                except Elsewhere:  # nothing of this round has happened without being on record: look again
                    if last:
                        raise Refusal("Other approvals kept changing this changeset at the same moment, so this one stopped. "
                                      "Look at the list, then comment again.")
                    ctx.say("another run is working on this changeset; looking again")
    except GitHubError as e:
        ctx.say(str(e))
        return _stopped(ctx, n, str(e), comment_id)
    except Refusal as e:
        events.emit("github.refused", repository=ctx.repo, pull_request=n, command=verb, reason=str(e)[:300],
                    actor=who)
        _reply(ctx, n, str(e), comment_id, "confused")
        return 1
    except Exception as e:  # noqa: BLE001 - such as a changeset that was broken in the branch: a person has to know
        traceback.print_exc()
        return _stopped(ctx, n, _plain("%s: %s" % (type(e).__name__, e))[:500], comment_id)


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
        "- `/rehearse discard 2`: discard changes for good, and whatever uses them\n"
        "- `/rehearse check`: check again whether anything has moved")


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
    find_changeset_comment(ctx, n, needed=True)
    policy = load_policy(ctx, pr["base"]["ref"])
    allowed = set((policy or {}).get("approvers") or [])
    if actor and not may_command(ctx, policy, actor):
        raise Refusal("@%s, only %s can use Rehearse commands here." % (
            actor, ", ".join("@" + a for a in sorted(allowed)) if allowed else "people with write access"))
    if verb in ("apply", "approve") or policy:
        plan, problem = licence(ctx, ctx.private)
        if plan is None and verb == "apply":
            raise Refusal(licence_text(problem))
        if approval_rules(policy) and plan == "pro":
            raise Refusal("This repository has an approval policy (`.github/rehearse.json`), which needs the Team "
                          "plan. Upgrade at %s, or keep only `budgets` in it." % (CHECKOUT.get("team") or SITE))
    comment, info, cdir = _find(ctx, n, pr["head"]["ref"])
    if verb != "check" and max(info.get("published") or "", comment.get("created_at") or "") > (cmd.get("at") or "9"):
        raise Refusal("This changeset was published after you wrote that, so nothing was done. Look at it, then comment again.")
    verify_blobs(cdir)
    session = PRSession(ctx, cdir, pr["head"]["ref"])
    session.shared = repository_budget(ctx, policy)
    if not unchanged(session, info):
        raise Refusal("The changeset in the branch no longer matches what this comment shows (someone changed "
                      "`.rehearse/%s/`), so nothing was applied. Run the agent again to publish a fresh one."
                      % info["sid"])
    demo = os.path.join(cdir, "demo.json")
    if os.path.exists(demo):
        _start_demo_world(ctx, demo)
    by_n = {u["n"]: u for u in session.units.values()}
    pending = {k: u for k, u in by_n.items() if u["status"] in PENDING}
    marker = {"published": info.get("published") or ctx.gh.now(), "approved": info.get("approved") or {}}

    def show(**more):
        """Write the comment again, with its boxes as they are at this moment."""
        boxes = ticks(ctx.gh.get(comment["id"])["body"])
        return ctx.gh.edit(comment["id"], render(session, {k: boxes.get(k, False) for k in pending}, dict(more, marker=marker)))
    if verb == "check":
        show(checks=session.check())
        if comment_id:
            ctx.gh.react(comment_id, "+1")
        return 0
    if not pending:
        raise Refusal("There is nothing left to do here: everything in this changeset has been dealt with.")
    if not shows(comment["body"], session) and _bare(show().get("body") or "") != _bare(comment["body"]):
        raise Refusal("Nothing was done: the changeset comment didn't show the changeset exactly as it is in the branch%s. It has "
                      "been written again. Look at it, then comment again." % (
                          "" if info.get("v", 1) > 1 else ", because an older version of Rehearse wrote it"))
    if verb == "discard":
        nums = [k for k in by_n if by_n[k]["status"] in PENDING] if cmd["all"] else cmd["numbers"]
        if not nums:
            raise Refusal("Say which changes to discard, such as `/rehearse discard 2`, or `/rehearse discard all`.")
        out = session.discard([by_n[k]["id"] for k in nums if k in by_n])
        session.record("Rehearse: discarded %s" % ", ".join("#%d" % session.units[i]["n"] for i in out["discarded"]))
        show()
        ctx.gh.react(comment_id, "+1") if comment_id else None
        return 0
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
    waiting = "".join("\n- #%d waits: it uses %s, which %s ticked." % (k, ", ".join("#%d" % x for x in v), "isn't" if len(v) == 1 else "aren't")
                      for k, v in sorted(held.items()))
    if policy:
        need = approvals_needed(policy, [session.units[i] for i in ids])
        this = {session.units[i]["n"] for i in ids}
        given, partly = marker["approved"], []
        have = approvers_so_far(ctx, n, marker["published"], policy)
        for who in sorted(have - {actor}):  # an approval covers what was ticked when it was given
            if not this <= set(given.get(who, this)):
                have.discard(who)
                partly.append(who)
        if actor:
            have.add(actor)
            given[actor] = sorted(this | set(given.get(actor, []) if cmd["numbers"] else []))
        if verb == "approve" or len(have) < need:
            show(approvals=(need, have))
            if verb == "approve":
                ctx.gh.react(comment_id, "+1") if comment_id else None
                return 0
            raise Refusal("This needs %d approvals under the repository's policy, and has %d (%s). Others can comment "
                          "`/rehearse approve`.%s" % (need, len(have), ", ".join("@" + h for h in sorted(have)), "".join(
                              " @%s approved fewer changes than this." % who for who in partly)))
    elif verb == "approve":
        ctx.gh.react(comment_id, "+1") if comment_id else None
        return 0
    if not ids:
        raise Refusal("Nothing was applied." + waiting if held else "Nothing is ticked, so there's nothing to apply.")
    session.live = True
    report = session.apply(sorted(ids))
    if (report["problems"] or {}).get("budget"):  # nothing was touched, and "anyway" is no way around it
        show()
        ctx.gh.status(head_sha(ctx), "failure", "Over the budget across agents", comment.get("html_url"))
        raise Refusal(report["problems"]["budget"])
    if report["problems"] and cmd.get("anyway"):
        accept = [d["key"] for d in report["problems"]["drift"]]
        force = list(report["problems"]["units"])
        report = session.apply(sorted(ids), accept=accept, force=force)
    session.live = False
    session.state.pop("round", None)
    session.save()
    names = lambda ids_: ", ".join("#%d" % session.units[i]["n"] for i in ids_)  # noqa: E731
    receipt = []
    for u in sorted(session.units.values(), key=lambda u: u["n"]):
        if u["id"] in ids or u["id"] in report["applied"]:
            receipt.append("%s #%d %s: %s" % (EMOJI.get(u["status"], ""), u["n"], _plain(_short(session._title(u), 200)), u["status"]))
    receipt.append("Applied by @%s on %s%s." % (actor or "a merge", _now().replace("T", " ").replace("Z", " UTC"),
                                                (" ([run](%s))" % ctx.run_url) if ctx.run_url else ""))
    session.record("Rehearse: applied %s (by %s)" % (names(report["applied"]) or "nothing", actor or "merge"))
    show(receipt=receipt, checks=report["problems"])
    sha_ = head_sha(ctx)
    if report["problems"]:
        units_ = report["problems"].get("units") or {}
        setup = [p["message"] for p in units_.values() if p.get("type") == "setup"]
        if setup and len(setup) == len(units_) and not report["problems"].get("drift"):
            ctx.gh.status(sha_, "failure", "Not set up yet", comment.get("html_url"))
            _reply(ctx, n, "Nothing was applied yet: %s" % _plain(setup[0]), comment_id, "confused")
            return 1
        ctx.gh.status(sha_, "failure", "Something changed since the rehearsal", comment.get("html_url"))
        _reply(ctx, n, "Nothing was applied: something changed since the rehearsal. It's shown in the changeset "
                       "comment. Comment `/rehearse apply anyway` to apply regardless.", comment_id, "confused")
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
        lines.append("⛔ Stopped at #%d: %s" % (report["stopped"]["n"], _plain(report["stopped"]["error"])))
        if report["not_applied"]:
            lines.append("Not applied: %s." % names(report["not_applied"]))
    if waiting:
        lines.append(waiting.lstrip("\n"))
    left = [u for u in session.units.values() if u["status"] in PENDING]
    state = "failure" if report["stopped"] else "success" if not left else "pending"
    ctx.gh.status(sha_, state, "Rehearse: %d applied, %d waiting" % (
        sum(1 for u in session.units.values() if u["status"] == APPLIED), len(left)), comment.get("html_url"))
    _reply(ctx, n, "\n".join(lines) + "\n\nThe receipt is in the changeset comment and in `.rehearse/%s/`." %
           info["sid"], comment_id, "rocket" if not report["stopped"] else "confused")
    ctx.summary("\n".join(lines))
    return 1 if report["stopped"] else 0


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
permissions:
  contents: write
  pull-requests: write
  issues: write
  statuses: write
concurrency:  # one at a time for each pull request, and none is dropped
  group: rehearse-${{ github.event.issue.number || github.event.pull_request.number }}
  queue: max
jobs:
  rehearse:
    if: ${{ github.event.review || (github.event.issue.pull_request && contains(github.event.comment.body, 'rehearse')) }}
    runs-on: ubuntu-latest
    steps:
      - uses: dennisgbay22-rgb/rehearse@v0
        with:
          # Free on public repositories. Private repositories need a licence key: %s
          license-key: ${{ secrets.REHEARSE_LICENSE_KEY }}
          # When to apply: comment (/rehearse apply), or comment,review to apply on an approving review too.
          apply-on: comment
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
    print("    - uses: dennisgbay22-rgb/rehearse@v0")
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
    try:
        if mode == "publish":
            return publish(ctx)
        if mode == "demo-agent":
            return demo_agent(ctx)
        return run(ctx)
    except (GitHubError, Refusal) as e:
        ctx.say(str(e))
        ctx.summary("Rehearse: %s" % e)
        return 1
