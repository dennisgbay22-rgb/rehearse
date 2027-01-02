"""Programs and tests in a rehearsal.

They run behind a wall (wall.py), in a copy of the workspace that has the rehearsal's changes in it. What a program changes there is staged
like what the agent changes itself, and waits for the person. What it leaves on the side (caches, installed packages, whatever git
ignores) stays in the copy, which is thrown away in the end.

Everything in the copy was written by programs that an AI chose. So no link in it is followed, nothing but ordinary files is opened,
and a name from it gets the same checks as a name from the agent.
"""
from __future__ import annotations

import errno
import fnmatch
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time

from . import events, plans, wall, walls
from .rules import RuleError
from .websites import Way
from .core import MB, PENDING, SECRET_RE, ToolError, atomic_write, sha, sqlite_ro, text_in, visible

SECONDS, MOST_SECONDS, WAIT = 120, 1800, 45  # a program's time, the longest one, and how long one call waits for it
TASTE = 5             # runs a day without a plan
MOST_FILES = 100      # that one run can change and have kept: more than that, nobody looks at
ROOM = 4 * 1024 * MB  # the largest workspace that is copied
SHOWN = 20000         # characters of the output that the agent gets
NOFOLLOW, NONBLOCK = getattr(os, "O_NOFOLLOW", 0), getattr(os, "O_NONBLOCK", 0)

# what programs leave on the side: never kept
BESIDE = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".hypothesis", ".tox", ".nox", ".eggs", "node_modules", ".venv", "venv", ".cache",
          ".parcel-cache", ".turbo", ".next", ".nuxt", ".svelte-kit", ".angular", ".gradle", ".kotlin", ".nyc_output", ".ipynb_checkpoints",
          ".terraform", ".dart_tool"}
BESIDE_FILES = ("*.py[co]", ".coverage", ".coverage.*", ".DS_Store", ".eslintcache", ".stylelintcache", "*.tsbuildinfo", "npm-debug.log*")
# what a build makes: not kept if git ignores it, or if nothing here says what git ignores
BUILT = {"target", "build", "dist", "out", "coverage", "htmlcov", "obj"}
# folders that a program can make again: left out of the copy when they are large
REBUILT = BUILT | {".next", ".nuxt", ".turbo", ".cache", ".parcel-cache", ".gradle", ".tox", ".nox", ".terraform", "DerivedData"}
LARGE = 300 * MB
SIDES = ("", "-wal", "-shm", "-journal")  # a SQLite database, and the files that it keeps beside it


def look(top, leave=None, open_up=False):
    """{relative path: lstat} of everything under top, folders too. No link is followed. open_up: also into folders that a program has locked."""
    out, todo = {}, [""]
    while todo:
        folder = todo.pop()
        try:
            with os.scandir(os.path.join(top, folder)) as entries:
                for e in entries:
                    name = folder + "/" + e.name if folder else e.name
                    try:
                        st = e.stat(follow_symlinks=False)
                        if leave and leave(name, st):
                            continue
                        if stat.S_ISDIR(st.st_mode):
                            if open_up and st.st_mode & 0o700 != 0o700:
                                os.chmod(e.path, 0o700)
                            todo.append(name)
                    except OSError:
                        continue
                    out[name] = st
        except OSError:
            continue
    return out


def _seen(st):
    """How a file looked. Whatever changes it later moves its ctime, which no program can set."""
    return st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_mode


def throw_away(folder):
    """Delete a folder that programs have written in, whatever they left there."""
    for locked in (False, True):
        try:
            if not stat.S_ISDIR(os.lstat(folder).st_mode):
                return os.unlink(folder)
            if locked:
                os.chmod(folder, 0o700)
                look(folder, open_up=True)
        except OSError:
            return
        shutil.rmtree(folder, ignore_errors=True)


class Copy:
    """The workspace as the rehearsal has it, in a folder of its own. It is kept between runs, and brought up to date before each."""

    def __init__(self, root, folder, leave=None, same_place=None):
        self.root, self.folder, self.leave = root, folder, leave or (lambda name, st: False)
        self.path, self.home = os.path.join(folder, "copy"), os.path.join(folder, "home")
        # Where nothing can be shown under another name, as on macOS, a program sees the copy where it is, under a name that it has only while
        # the program runs: a program that lives on behind the wall can't reach it under the other one, so nothing changes while Rehearse works in it.
        self.seen_at = os.path.join(folder, "workspace") if (wall.system() == "macos" if same_place is None else same_place) else None
        self.python = set()  # its environments for Python, which hold their own path
        self.known, self.beside, self.sources = {}, {}, {}  # {path: (what its content is, how it looked)}, {path: how it looked}, {path: file}
        self.left_out, self._sure, self._shares, self.made_of = [], set(), True, {}
        self.forbids, self.forbidden = None, set()  # what the agent may not read (reading.py), and what of that there is

    # bringing it up to date

    def _wanted(self, staged, database):
        """{path: (what the content is, a file with it, its mode, its time)} and the folders, as the rehearsal has them now."""
        want, folders, self.forbidden = {}, [], set()
        for name, st in look(self.root, self._leaves).items():
            at = os.path.join(self.root, name)
            if stat.S_ISREG(st.st_mode):
                want[name] = (("file",) + _seen(st)[:3] + (st.st_mode,), at, stat.S_IMODE(st.st_mode), st.st_mtime_ns)
            elif stat.S_ISLNK(st.st_mode):
                try:
                    want[name] = (("link", os.readlink(at)), None, None, None)
                except OSError:
                    pass
            elif stat.S_ISDIR(st.st_mode):
                folders.append(name)
        if database:
            for x in SIDES:
                want.pop(database + x, None)
        for name, (source, mode) in staged.items():
            old = want.pop(name, None)
            if source:
                mode = old[2] if old and old[2] is not None else mode or 0o644
                want[name] = (("staged", os.path.basename(source), mode), source, mode, None)
        return want, folders

    def update(self, staged, database=None):
        """staged: {path: (a file with its content, or None if it is deleted, and its mode)}. database: the path of one, for put_database()."""
        for p in (self.folder, self.path, self.home):
            os.makedirs(p, 0o700, exist_ok=True)
        want, folders = self._wanted(staged, database)
        self._fit(want)
        self.made_of = {name: w[0] for name, w in want.items()}
        self.python = {name.rpartition("/")[0] for name in want if name.endswith("/pyvenv.cfg")} if self.seen_at else set()
        here = look(self.path, open_up=True)
        self._sure = set()
        for name in [n for n in self.known if n not in want and n != database]:
            self._remove(name)
        for name in sorted(folders):
            if name not in here or not stat.S_ISDIR(here[name].st_mode):
                self._parents(name + "/x")
        for name, (key, source, mode, mtime) in want.items():
            known = self.known.get(name)
            if known and known[0] == key and name in here and _seen(here[name]) == known[1]:
                continue
            self._put(name, key, source, mode, mtime)
        self.sources = {name: w[1] for name, w in want.items()}

    def current(self, staged, database=None):
        """Whether the copy would still be made of the same files."""
        return {name: w[0] for name, w in self._wanted(staged, database)[0].items()} == self.made_of

    def put_back(self):
        """Take out what a program made there that nobody asked for, so that it isn't taken for the next one's."""
        new, gone = self.changed()
        beside = self.ignored(list(new) + gone)
        for name in list(new) + gone:
            if name in beside:
                self.settled(name)
            elif self.known.pop(name, None) is None:
                self._sure = set()
                self._parents(name)
                self._clear(os.path.join(self.path, name))

    def _leaves(self, name, st):
        base = name.rsplit("/", 1)[-1]
        if base == ".git" and stat.S_ISDIR(st.st_mode) or base.lower() == ".git-credentials":
            return True
        if self.forbids and self.forbids(name, st):
            self.forbidden.add(name)
            return True
        return name in self.left_out or self.leave(name, st)

    def _fit(self, want):
        """A copy that is too large helps nobody. Folders that a program can make again stay behind first."""
        def total():
            return sum(w[0][2] for w in want.values() if w[0][0] == "file")
        size = total()
        if size > LARGE:
            sizes = {}
            for name, w in want.items():
                parts = name.split("/")
                top = next((k for k, p in enumerate(parts[:-1]) if p in REBUILT), None)
                if top is not None and w[0][0] == "file":
                    folder = "/".join(parts[:top + 1])
                    sizes[folder] = sizes.get(folder, 0) + w[0][2]
            for folder in [f for f, n in sizes.items() if n > LARGE]:
                self.left_out.append(folder)
                for name in [n for n in want if n.startswith(folder + "/")]:
                    del want[name]
            size = total()
        new = sum(w[0][2] for name, w in want.items() if w[0][0] == "file" and (self.known.get(name) or (None,))[0] != w[0])
        if size > ROOM or new > shutil.disk_usage(self.folder).free - 512 * MB:
            tops = {}
            for name, w in want.items():
                if w[0][0] == "file":
                    tops[name.split("/")[0]] = tops.get(name.split("/")[0], 0) + w[0][2]
            from .bigfiles import nice
            raise ToolError("Programs run in a copy of the workspace, and this one is too large to copy (%s: above all %s)." % (nice(size), ", ".join(
                "%s, %s" % (n, nice(s)) for n, s in sorted(tops.items(), key=lambda x: -x[1])[:3])))

    def _parents(self, name):
        """Make sure that a path's folders are real ones: a program may have put a link in their place."""
        done = ""
        for part in name.split("/")[:-1]:
            done = done + "/" + part if done else part
            if done in self._sure:
                continue
            at = os.path.join(self.path, done)
            try:
                there = stat.S_ISDIR(os.lstat(at).st_mode)
                if not there:
                    os.unlink(at)
            except FileNotFoundError:
                there = False
            if not there:
                os.mkdir(at, 0o755)
            self._sure.add(done)

    def _clear(self, at):
        try:
            if stat.S_ISDIR(os.lstat(at).st_mode):
                throw_away(at)
            else:
                os.unlink(at)
        except FileNotFoundError:
            pass

    def _remove(self, name):
        self.known.pop(name, None)
        try:
            self._parents(name)
        except OSError:
            return
        self._clear(os.path.join(self.path, name))
        folder = name.rpartition("/")[0]
        while folder and not os.path.isdir(os.path.join(self.root, folder)):
            try:
                os.rmdir(os.path.join(self.path, folder))
            except OSError:
                break
            self._sure.discard(folder)
            folder = folder.rpartition("/")[0]

    def _put(self, name, key, source, mode, mtime):
        at = os.path.join(self.path, name)
        self._parents(name)
        self._clear(at)
        try:
            if key[0] == "link":
                os.symlink(key[1] if not self.seen_at or not wall.inside(key[1], self.root) else self.seen_at + key[1][len(self.root):], at)
            else:
                if not self._moved(name, source, at):
                    self._content(source, at)
                os.chmod(at, mode)
                if mtime is not None:
                    os.utime(at, ns=(mtime, mtime))
        except OSError as e:
            if e.errno in (errno.ENOSPC, errno.EDQUOT):
                raise ToolError("There isn't enough room on this disk for a copy of the workspace.")
            self.known.pop(name, None)  # it can't be read, or it has just gone
            self._clear(at)
            return
        self.known[name] = (key, _seen(os.lstat(at)))
        self.beside.pop(name, None)

    def _moved(self, name, source, at):
        """Python writes the path of an environment into its programs and into the notes about projects that are installed from their folder. Where
        the copy has a path of its own, those must lead to the copy: otherwise the tests would test the real folder."""
        env = next((e for e in self.python if name.startswith(e + "/")), None)
        if env is None or not re.search(r"/bin/[^/]+$|\.pth$|/__editable__[^/]*$|/direct_url\.json$|\.egg-link$", name) or os.path.getsize(source) > MB:
            return False
        with open(source, "rb") as f:
            data = f.read()
        root = os.fsencode(self.root)
        if root not in data:
            return False
        with os.fdopen(os.open(at, os.O_WRONLY | os.O_CREAT | os.O_EXCL | NOFOLLOW, 0o600), "wb") as out:
            out.write(data.replace(root, os.fsencode(self.seen_at)))
        return True

    def _content(self, source, at):
        """Where the disk can share the content of two files until one of them changes, that takes no time and no room."""
        if self._shares:
            self._shares = wall.share(source, at)
            if self._shares:
                return
        with open(source, "rb") as f, os.fdopen(os.open(at, os.O_WRONLY | os.O_CREAT | os.O_EXCL | NOFOLLOW, 0o600), "wb") as out:
            shutil.copyfileobj(f, out, MB)

    def put_database(self, name, source):
        """A SQLite database as the rehearsal has it. It is copied by SQLite itself, since another program may be writing in it."""
        key = ("database", source) + tuple(_seen(os.stat(p))[:3] if os.path.exists(p) else None for p in (source, source + "-wal"))
        at = os.path.join(self.path, name)
        known = self.known.get(name)
        try:
            if known and known[0] == key and _seen(os.lstat(at)) == known[1] and not os.path.lexists(at + "-wal"):
                return
        except OSError:
            pass
        self._parents(name)
        for x in SIDES:
            self._clear(at + x)
        if not os.path.exists(source):
            return
        have, to = sqlite_ro(source), sqlite3.connect(at)
        try:
            have.backup(to)
        finally:
            have.close()
            to.close()
        self.known[name] = (key, _seen(os.lstat(at)))

    # what a program did there

    def changed(self):
        """({path: lstat} of what is new or different, [what is gone]) since the last update."""
        now = look(self.path, lambda name, st: name == ".git", open_up=True)
        new = {}
        for name, st in now.items():
            known = self.known.get(name)
            if stat.S_ISDIR(st.st_mode) or known and known[1] == _seen(st) or self.beside.get(name) == _seen(st):
                continue
            new[name] = st
        return new, sorted(n for n in self.known if n not in now)

    def read(self, name, most):
        """The bytes of an ordinary file in the copy, or None if it isn't one or is too large."""
        try:
            fd = os.open(os.path.join(self.path, name), os.O_RDONLY | NOFOLLOW | NONBLOCK)
        except OSError:
            return None
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            return f.read(most + 1) if stat.S_ISREG(st.st_mode) and st.st_size <= most else None

    def same(self, name, data):
        """Whether this is what the file held before the program ran."""
        source = self.sources.get(name)
        try:
            if not source or os.path.getsize(source) != len(data):
                return False
            with open(source, "rb") as f:
                return f.read() == data
        except OSError:
            return False

    def settled(self, name, key=None):
        """What is in the copy now is what the rehearsal has too (key), or something that isn't kept."""
        try:
            seen = _seen(os.lstat(os.path.join(self.path, name)))
        except OSError:
            self.known.pop(name, None)
            return
        if key:
            self.known[name] = (key, seen)
        elif name in self.known:
            self.known[name] = (self.known[name][0], seen)
        else:
            self.beside[name] = seen

    def dropped(self, name):
        """What a program made of this isn't kept. A file of the workspace is put back with the next update."""
        if self.known.pop(name, None) is None:
            self.settled(name)

    def ignored(self, names):
        """Which of these programs leave on the side: what git ignores, and what everybody ignores."""
        out = {n for n in names if any(p in BESIDE for p in n.split("/")) or any(fnmatch.fnmatchcase(n.rsplit("/", 1)[-1], x) for x in BESIDE_FILES)}
        rest = [n for n in names if n not in out]
        made = {n.rpartition("/")[0] + "/" for n in rest if n.endswith("/pyvenv.cfg")}  # Python's own environments, whatever they are called
        out |= {n for n in rest if any(n.startswith(m) for m in made)}
        rest = [n for n in rest if n not in out]
        if not rest:
            return out
        says = os.path.exists(os.path.join(self.root, ".git")) or any(n == ".gitignore" or n.endswith("/.gitignore") for n in self.known)
        if not says:
            return out | {n for n in rest if any(p in BUILT for p in n.split("/")[:-1])}
        found = self._git_ignores(rest)
        return out | (found if found is not None else {n for n in rest if any(p in BUILT for p in n.split("/")[:-1])})

    def _git_ignores(self, names):
        """As git sees it. It works with an empty repository of its own beside the copy, so nothing that a program left there steers it."""
        git, env = git_here()
        if not git:
            return None
        tmp = tempfile.mkdtemp(prefix="git-", dir=self.folder)
        try:
            common = dict(env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
            subprocess.run([git, "init", "-q", "--bare", tmp], check=True, cwd=tmp, **common)
            r = subprocess.run([git, "--git-dir=" + tmp, "--work-tree=" + self.path, "-c", "core.bare=false", "-c", "core.fsmonitor=false", "check-ignore", "--no-index",
                                "--stdin", "-z"], input=b"\0".join(os.fsencode(n) for n in names) + b"\0", cwd=self.path, **common)
            return {os.fsdecode(n) for n in r.stdout.split(b"\0") if n} if r.returncode in (0, 1) else None
        except (OSError, subprocess.SubprocessError):
            return None
        finally:
            throw_away(tmp)


def git_here():
    """(git, or None without one; the environment to start it in)"""
    git = shutil.which("git")
    if git and wall.system() == "macos" and not os.path.exists("/Library/Developer/CommandLineTools/usr/bin/git") and not os.path.isdir("/Applications/Xcode.app"):
        git = None  # on a Mac without its developer tools, `git` opens a window that offers them
    return git, {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def plain(data):
    """What a program printed, as text without colours and moving lines."""
    text = data.decode("utf-8", "replace")
    text = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-_()][0-9A-Z]?", "", text).replace("\r\n", "\n")
    if "\r" in text:  # a progress bar writes the same line again and again
        text = "\n".join(line.rstrip("\r").rsplit("\r", 1)[-1] for line in text.split("\n"))
    return visible(re.sub(r"[^\S\n\t]+\n", "\n", text))


def shortened(text, most=SHOWN):
    if len(text) <= most:
        return text
    head = most // 5
    return "%s\n[... %d characters are left out here ...]\n%s" % (text[:head], len(text) - most, text[head - most:])


def lasted(seconds):
    return "%.1f s" % max(seconds, 0.1) if seconds < 10 else "%d s" % round(seconds) if seconds < 120 else "%d min %d s" % divmod(round(seconds), 60)


class Program:
    """One run: what was asked for, and later what came of it."""

    def __init__(self, command, folder, seconds):
        self.command, self.folder, self.seconds = command, folder, seconds
        self.asked = self.began = time.time()
        self.done, self.stop, self.lines = threading.Event(), threading.Event(), b""
        self.ran = self.problem = self.record = None
        self.new, self.gone, self.beside, self.others = [], [], [], []  # [(path, blob, mode, what it was)], [(path, what it was)], paths
        self.database = False  # whether it changed the rehearsal's database, in its copy

    def printed(self, data):
        self.lines = (self.lines + data)[-4000:]


class Programs:
    """The part of a Session (session.py) that runs programs."""

    programs = True
    websites = {}  # that programs may reach: {host: port}
    wall = walls.Own()  # or another one, in its place: see walls.py
    _program = None

    def _stage_folder(self):
        return os.path.join(self.dir, "stage")

    @property
    def _stage_copy(self):
        if "_the_copy" not in self.__dict__:
            throw_away(self._stage_folder())
            self._the_copy = Copy(self.root, self._stage_folder(), lambda name, st: stat.S_ISDIR(st.st_mode) and self._is_ours(
                os.path.join(self.root, name)) or not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode)),
                self.wall.same_place)
        return self._the_copy

    def clear_stage(self):
        """The copy goes with the rehearsal: the next run makes a new one."""
        now = self._program
        if now and not now.done.is_set():
            now.stop.set()
            now.done.wait(5)
        self.__dict__.pop("_the_copy", None)
        throw_away(self._stage_folder())

    # what the copy holds

    def _as_staged(self, ids=None):
        """{path: (a file with its content, or None if it is deleted; its mode)} for the waiting changes, or for some of them."""
        out = {}
        for u in sorted(self.units.values(), key=lambda u: u["n"]):
            if u["kind"] == "file" and (u["status"] in PENDING if ids is None else u["id"] in ids):
                p = u["payload"]
                out[p["path"]] = (self.store.path(p["final_blob"]) if p.get("final_blob") else None, p.get("mode"))
        return out

    def _database_there(self, ids=None):
        """(where the rehearsal's SQLite database is in the workspace, the file that holds it as it is now, or as it would be after these changes)"""
        if not self.sqlite:
            return None
        at = os.path.realpath(self.sqlite)
        name = os.path.relpath(at, self.root).replace(os.sep, "/")
        if self.limits().about("sql"):  # a program could read all of it there
            return None
        rehearsed = self.state["sql"]["shadow"] and (ids is None or any(self.units[i]["kind"] == "db" for i in ids))
        return None if name.startswith("../") or os.path.isabs(name) else (name, self._shadow() if rehearsed else at)

    def files_mark(self, ids=None):
        """Changes whenever the waiting file changes do: whether a program ran on what is there now."""
        return sha(json.dumps(sorted((k, os.path.basename(v[0]) if v[0] else None) for k, v in self._as_staged(ids).items())))[:16]

    def forbids(self):
        """What isn't in a copy of the folder, because the agent may not read it: a test for (name, lstat), or None."""
        limits = self.limits()
        if not limits.about("files") and not (limits.about("sql") and self.sqlite):
            return None
        database = os.path.relpath(os.path.realpath(self.sqlite), self.root).replace(os.sep, "/") if limits.about("sql") and self.sqlite else None

        def forbids(name, st):
            no = limits.file(name)
            return bool(no and (no.never or not stat.S_ISDIR(st.st_mode))) or database is not None and name in [database + x for x in SIDES]
        return forbids

    def _refresh_copy(self, ids=None):
        """Bring the copy up to date without holding the page up. If something changes meanwhile, look again."""
        self._stage_copy.forbids = self.forbids()
        for _ in range(5):
            with self.lock:
                staged, mark, database = self._as_staged(ids), self.files_mark(ids), self._database_there(ids)
            self._stage_copy.update(staged, database and database[0])
            with self.lock:
                if mark == self.files_mark(ids):
                    if database:
                        self._stage_copy.put_database(*self._database_there(ids))
                    return mark
        raise ToolError("The files keep changing. Try again in a moment.")

    def _git_folders(self):
        """The folders with the repository: the workspace's own first, and the one that it shares with others, if there is one."""
        if self._history_tells():
            return []
        git = os.path.join(self.root, ".git")
        if os.path.isfile(git):  # a second working folder, or a repository inside another: this file says where its .git is
            try:
                with open(git, encoding="utf-8") as f:
                    own = os.path.normpath(os.path.join(self.root, f.read(4096).partition("gitdir:")[2].strip()))
                common = own
                if os.path.exists(os.path.join(own, "commondir")):
                    with open(os.path.join(own, "commondir"), encoding="utf-8") as f:
                        common = os.path.normpath(os.path.join(own, f.read(4096).strip()))
                if not os.path.isfile(os.path.join(common, "HEAD")):
                    return []
                return [own, common]
            except (OSError, UnicodeDecodeError):
                return []
        return [git, git] if os.path.isdir(git) and not os.path.islink(git) else []

    def _history_tells(self):
        """Whether Git's history holds a file that the agent may not read. Then no program in a copy gets to see the history."""
        limits, at = self.limits(), os.path.join(self.root, ".git")
        if not limits.about("files") or not os.path.lexists(at):
            return False
        git, env = git_here()
        if not git:
            return True
        start = [git, "-c", "core.fsmonitor=false", "-c", "core.quotepath=false", "--no-optional-locks", "-C", self.root]
        common = dict(env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=30)
        try:
            now = [subprocess.run(start + x, **common).stdout for x in (["for-each-ref", "--format=%(objectname)"], ["rev-parse", "HEAD"], ["ls-files", "-z"])]
            key = sha(repr((now, limits.lines())))
            if self.__dict__.get("_history", (None,))[0] != key:
                r = subprocess.run(start + ["rev-list", "--all", "--reflog", "--objects"], check=True, **common)
                names = {os.fsdecode(n) for n in now[2].split(b"\0") + [line.partition(b" ")[2] for line in r.stdout.split(b"\n")] if n}
                folders = {"/".join(p[:k]) for p in (n.split("/") for n in names) for k in range(1, len(p))}
                found = ((n, limits.file(n)) for n in names)
                self._history = key, any(no and (no.never or n not in folders) for n, no in found)
            return self._history[1]
        except (OSError, subprocess.SubprocessError):  # it takes too long, or it can't be told
            return True

    def _git_there(self, folder=None):
        """The repository, only to look things up in, and without the passwords that its settings can hold: [(file or folder, where a program sees it)]"""
        shown, folder = [], folder or self._stage_copy.folder
        for k, source in enumerate(sorted(set(self._git_folders()), key=len)):
            if not any(source.startswith(x[0] + "/") for x in shown):
                shown.append((source, source))
            for name in sorted(os.listdir(source)):
                if name.lower() == "config" or name.lower().startswith("config."):
                    clean = os.path.join(folder, "git-config-%d-%s" % (k, name))
                    self._clean_config(os.path.join(source, name), clean)
                    shown.append((clean, os.path.join(source, name)))
                elif name.lower().startswith("credential"):
                    shown.append((os.devnull, os.path.join(source, name)))
        return shown

    @staticmethod
    def _clean_config(source, at):
        with open(source, "rb") as f:
            text = f.read(MB).decode("utf-8", "replace")
        atomic_write(at, without_passwords(text).encode("utf-8"))

    def _git_beside(self, copy=None):
        """Where nothing can be shown under another name: a small repository in the copy, which takes its history from the real one."""
        at = os.path.join((copy or self._stage_copy).path, ".git")
        throw_away(at)
        folders = self._git_folders()
        if not folders:
            return []
        own, common = folders
        os.makedirs(os.path.join(at, "objects", "info"), 0o700)
        with open(os.path.join(at, "objects", "info", "alternates"), "w", encoding="utf-8") as f:
            f.write(os.path.join(common, "objects") + "\n")
        for source, names in ((common, ("packed-refs", "shallow", "refs", "info")), (own, ("HEAD", "index"))):
            for name in names:
                p = os.path.join(source, name)
                if os.path.isdir(p):
                    shutil.copytree(p, os.path.join(at, name), symlinks=True)
                elif os.path.isfile(p):
                    shutil.copyfile(p, os.path.join(at, name))
        if os.path.isfile(os.path.join(common, "config")):
            self._clean_config(os.path.join(common, "config"), os.path.join(at, "config"))
        return [(os.path.join(common, "objects"), None)]

    def _behind_the_wall(self, command, folder, seconds, stop=None, on_output=None):
        copy, here = self._stage_copy, self._stage_copy.seen_at
        way = Way(self.websites, unix=not here and os.name != "nt") if self.websites else None
        try:
            shown = self._git_beside() if here else self._git_there()
            if here:
                command = command.replace(self.root, here)
                throw_away(here)
                os.rename(copy.path, here)
            try:
                ran = self.wall.run(command, here or copy.path, copy.home, here or self.root, folder, seconds, shown, [self.home, self.dir], stop, on_output, way)
            finally:
                if here:
                    os.rename(here, copy.path)
            if here:  # what it says about its folder is about the workspace
                ran.output = ran.output.replace(os.fsencode(here), os.fsencode(self.root))
        finally:
            if way:
                way.close()
        ran.reached, ran.refused = (way.reached, way.refused) if way else ({}, {})
        return ran

    # for the agent

    def _program_first(self, args):
        """Start a program, or go on waiting for the one that runs. No lock is held meanwhile, so the review page goes on working."""
        command, folder, stop = args.get("command"), args.get("folder") or ".", args.get("stop") is True
        now = self._program
        if stop:
            if now is None or now.done.is_set():
                raise ToolError("No program is running.")
            now.stop.set()
            now.done.wait(10)
            return
        if not isinstance(command, str) or not command.strip():
            raise ToolError("give a command, such as npm test")
        if len(command) > 100000 or "\0" in command:
            raise ToolError("that command is too long, or holds a character that no command can")
        if SECRET_RE.search(command):
            raise ToolError("A program can't get a secret: it could print it. Use http_request for what needs one.")
        rel = self._rel(folder, allow_root=True)
        if now is not None and (now.command, now.folder) == (command, rel):
            if not now.done.is_set() or now.record is None:
                now.done.wait(WAIT)
                return
        elif now is not None and not now.done.is_set():
            raise ToolError("Another program is still running: %s (for %s now). Call run_program with that command again to wait for it, or with "
                            "stop=true to end it." % (now.command[:200], lasted(time.time() - now.began)))
        if self.wall.problem():
            raise ToolError("Nothing was run. %s Tell the user, and go on without it meanwhile." % self.wall.problem())
        seconds = SECONDS if args.get("seconds") is None else args["seconds"]
        if type(seconds) not in (int, float) or not 1 <= seconds <= MOST_SECONDS:
            raise ToolError("seconds is a number from 1 to %d" % MOST_SECONDS)
        if wall.inside(os.path.realpath(os.path.expanduser("~")), self.root):
            raise ToolError("Nothing was run. The workspace holds the user's whole home folder, and a program would get a copy of all of it. Tell the user "
                            "to start in the project's own folder.")
        left = self._taste()
        self._program = now = Program(command, rel, float(seconds))
        now.left = left
        threading.Thread(target=self._go, args=(now,), daemon=True, name="rehearse-program").start()
        now.done.wait(WAIT)

    _wanted = None  # the day on which a program was asked for after the last free run

    def _ran_today(self):
        """How many of today's free runs are used, or None where there is no limit."""
        if plans.includes(self.tier(wait=False), "programs"):
            return None
        try:
            with open(os.path.join(self.home, "programs.json"), "rb") as f:
                had = json.loads(f.read().decode("utf-8"))
            return min(TASTE, max(0, int(had["runs"]))) if had.get("day") == time.strftime("%Y-%m-%d") else 0
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return 0

    def _taste(self):
        """Without a plan there are a few runs a day, to see what it is like. Returns how many are left, or None for no limit."""
        n, today = self._ran_today(), time.strftime("%Y-%m-%d")
        if n is None:
            return None
        if n >= TASTE:
            self._wanted = today
            raise ToolError("Nothing was run: without a plan, programs and tests can run %d times a day, and today's runs are used up. They run again from midnight "
                            "on. Tell the user: %s Go on without running it meanwhile." % (TASTE, plans.missing("programs", in_a_run=bool(self.state.get("run")))))
        atomic_write(os.path.join(self.home, "programs.json"), json.dumps({"day": today, "runs": n + 1}).encode("utf-8"))
        return TASTE - n - 1

    def free_runs(self):
        """For the review page, so that nobody is surprised when they end. None where there is no limit."""
        n = self._ran_today() if self.programs else None
        return None if n is None else dict(plans.offer("programs"), of=TASTE, left=TASTE - n, wanted=self._wanted == time.strftime("%Y-%m-%d"))

    def _copying(self):
        """The copy is for one at a time. Always taken before the session's own lock, never after it."""
        return self.__dict__.setdefault("_one_at_a_time", threading.RLock())

    def _go(self, now):
        try:
            with self._copying():
                now.mark = self._refresh_copy()
                if now.folder != "." and not os.path.isdir(os.path.join(self._stage_copy.path, now.folder)):
                    raise ToolError("%s: no such folder" % now.folder)
                now.began = time.time()
                now.ran = self._behind_the_wall(now.command, now.folder, now.seconds, now.stop, now.printed)
                if now.ran.hungry:  # it may have filled the disk, so nothing of it stays. The next run makes a new copy
                    self.__dict__.pop("_the_copy", None)
                    throw_away(self._stage_folder())
                elif now.ran.refused_why:  # by another wall than ours, which has looked at what it did
                    self._stage_copy.put_back()
                else:
                    self._gather(now)
        except (wall.NoWall, ToolError) as e:
            now.problem = str(e)
        except Exception as e:  # noqa: BLE001 - whatever it was, the agent has to hear it
            now.problem = "The program couldn't be run: %s: %s" % (type(e).__name__, e)
        finally:
            now.done.set()

    def _gather(self, now):
        """Set aside what the program changed, before the copy is used again."""
        copy = self._stage_copy
        new, gone = copy.changed()
        names = [n for n in list(new) + gone if not _speakable(n)]
        for n in names:
            copy.dropped(n)
            now.others.append((ascii(n), "no file can be staged under that name"))
        database = self._database_there()
        own = {database[0] + x for x in SIDES} if database else set()
        real = [n for n in list(new) + gone if n not in names and n not in own]
        beside = copy.ignored(real)
        now.database = bool(own & (set(new) | set(gone)))
        now.beside = sorted(beside)
        for name in real:
            if name in beside:
                copy.settled(name)
                continue
            was = copy.known.get(name, (None,))[0]
            if name not in new:
                now.gone.append((name, was))
                continue
            st = new[name]
            data = copy.read(name, self.max_file)
            if data is None:
                copy.dropped(name)
                now.others.append((name, "it is a link" if stat.S_ISLNK(st.st_mode) else "it is too large" if stat.S_ISREG(st.st_mode) else "it isn't an ordinary file"))
            elif copy.same(name, data):
                if stat.S_IMODE(st.st_mode) & 0o111 != was[-1] & 0o111:
                    now.others.append((name, "only the right to run it changed"))
                copy.settled(name)
            else:
                now.new.append((name, data, stat.S_IMODE(st.st_mode), was))
            if len(now.new) + len(now.gone) > MOST_FILES:
                break
        if len(now.new) + len(now.gone) <= MOST_FILES:
            now.new = [(name, self.store.put_bytes(data), mode, was) for name, data, mode, was in now.new]
            for name, blob, mode, _ in now.new:
                copy.settled(name, ("staged", blob, mode))
        else:  # they stay in the copy for the next program, and nobody asks about them again
            for name in real:
                if name not in beside:
                    copy.dropped(name)

    def tool_run_program(self, command=None, folder=None, seconds=None, stop=None):
        now = self._program
        if not now.done.is_set():
            shown = plain(now.lines).strip()
            return "`%s` is still running, for %s now. Call run_program with the same command again to go on waiting, or with stop=true to end it.%s" % (
                now.command, lasted(time.time() - now.began), "\nIts last lines:\n" + shown[-2000:] if shown else "")
        if now.problem:
            self._program = None
            raise ToolError(now.problem)
        ran, output = now.ran, plain(now.ran.output)
        self.saw(["programs"], shortened(output))
        ended = "was stopped after %s. " + ran.hungry if ran.hungry else "was stopped after %s" if ran.stopped else "was ended after %s, because its time was up (`seconds` gives it more)" if ran.late else (
            "ended well (exit code 0) after %s" if ran.code == 0 else "failed (exit code " + str(ran.code) + ") after %s")
        said = ["`%s` %s" % (now.command, ended % lasted(ran.seconds)) + ("" if ran.hungry else ", in a copy of the workspace that has your staged changes in it."),
                shortened(output).strip() or "(It printed nothing.)"]
        kept = self._keep(now, said)
        if ran.refused_why or ran.hungry:  # the reason is for the person, on the page
            said.append("Nothing that it changed is kept.")
        if ran.refused:
            said.append("It wanted to reach %s, which it may not. The user has allowed programs only %s." % (
                ", ".join(visible(x)[:100] for x in list(ran.refused)[:5]), ", ".join(sorted(self.websites))))
        elif ran.code != 0 and NO_NETWORK.search(output) and not self.websites:
            said.append("There is no internet in here, and no service of this computer. Use http_request for web requests.")
        if sys.platform == "darwin" and ran.code != 0 and "Operation not permitted" in output and re.search(r"(?<![\w.])/tmp\b", now.command + output):
            said.append("On a Mac, /tmp is closed to programs in here. Their temporary folder is $TMPDIR.")
        if self._stage_copy.left_out:
            said.append("Not in the copy, because they are large and a program can make them again: %s." % ", ".join(self._stage_copy.left_out[:5]))
        if self._stage_copy.forbidden:
            said.append("Not in the copy, because the user doesn't let you read %s: %s." % ("it" if len(self._stage_copy.forbidden) == 1 else "them", ", ".join(
                sorted(self._stage_copy.forbidden)[:10])))
        if now.left == 0:
            said.append("That was the last of today's %d runs without a plan. Tell the user: %s" % (TASTE, plans.missing("programs", in_a_run=bool(self.state.get("run")))))
        elif now.left:
            said.append("Without a plan, programs run %d times a day. %s left today." % (TASTE, "1 run is" if now.left == 1 else "%d runs are" % now.left))
        now.record = self._record_run(now.command, now.folder, ran, output, now.began, self.files_mark(), kept=kept)
        return "\n\n".join(said)

    def _record_run(self, command, folder, ran, output, began, mark, **more):
        runs = self.state.setdefault("runs", [])
        record = dict({"n": (runs[-1]["n"] if runs else 0) + 1, "command": command, "folder": folder, "code": ran.code, "seconds": max(0.1, round(ran.seconds, 1)),
                       "ended": "stopped" if ran.stopped else "late" if ran.late else "ended", "at": began, "output": self.store.put_blob(shortened(output, MB)),
                       "kept": [], "mark": mark, "reached": sorted(ran.reached)[:20]}, **more)
        if self.wall.name:
            record.update(wall=self.wall.name, said=ran.said, refused=ran.refused_why)
        runs.append(record)
        del runs[:-50]
        self.save()
        events.emit("program.ran", session=self.state["session"], command=visible(command)[:500], code=ran.code, seconds=round(ran.seconds, 1),
                    changes=more.get("before"), reached=record["reached"] or None, wall=record.get("wall"), refused=record.get("refused"),
                    **({} if more.get("before") else {"actor": events.AGENT}))
        return record

    def _keep(self, now, said):
        """Stage what the program changed. Returns the numbers of the changes."""
        if len(now.new) + len(now.gone) > MOST_FILES:
            said.append("It changed more than %d files, which is more than a person can look at. None of them is kept." % MOST_FILES)
            return []
        units, other_names = [], set()
        for name, blob, mode, was in now.new + [(name, None, None, was) for name, was in now.gone]:
            try:
                real = self._rel(name)
                if real != name:
                    other_names.add(real)
                    raise ToolError("on this disk that is the same file as %s" % real if real.casefold() == name.casefold() else "it leads somewhere else")
                if blob is None and name in other_names:  # only the capitals of its name have changed, and it isn't deleted for that
                    continue
                staged = self._staged_file(name)
                if (staged["payload"]["final_blob"] if staged else None) != (was[1] if was and was[0] == "staged" else None):
                    raise ToolError("it was changed in the rehearsal meanwhile")
                if blob is None and self._file_view(name)[0] is None:
                    continue
                u = self._file_unit(name)
                text = text_in(self.store.path(blob)) if blob else None
                changes = self._set_final(u, text) if text is not None or blob is None else self._set_raw(u, blob)
                if changes:
                    u["payload"].update({"by": now.command[:200]}, **({"mode": mode} if mode is not None and u["payload"]["base"] is None else {}))
                    units.append(u)
            except ToolError as e:
                now.others.append((name, str(e)))
        if units:
            self.save()
            said.append("It changed %s, staged like changes of your own: %s." % (
                "a file" if len(units) == 1 else "%d files" % len(units), ", ".join("#%d %s" % (u["n"], u["payload"]["path"]) for u in units)))
        if now.beside:
            tops = set()
            for name in now.beside:
                parts = name.split("/")
                k = next((k for k, p in enumerate(parts[:-1]) if p in BESIDE | BUILT), None)
                tops.add("/".join(parts[:k + 1]) + "/" if k is not None else name)
            told = self.__dict__.setdefault("_told_beside", set())
            tops = sorted(set(tops) - told)  # once is enough
            told.update(tops)
            if tops:
                said.append("Not kept, because programs make them again: %s%s." % (", ".join(tops[:5]), " and %d more" % (len(tops) - 5) if len(tops) > 5 else ""))
        if now.database:
            said.append("What it changed in the database isn't kept. Use the sql tool for that.")
        if now.others:
            said.append("Not kept: %s." % "; ".join("%s (%s)" % x for x in now.others[:10]))
        return [u["n"] for u in units]

    # nothing happens unless the tests pass

    tests, testing = (), None  # commands from the settings; what runs right now before an approval

    def tests_needed(self, chosen=()):
        """[(command, folder)] that must pass before any change to a file happens: those from the settings, and the runs that the person ticked."""
        out = [(c, ".") for c in list(self.tests) + list(self._governance().tests)]
        runs = {r["n"]: r for r in self.state.get("runs", [])}
        return list(dict.fromkeys(out + [(runs[n]["command"], runs[n]["folder"]) for n in chosen or () if n in runs]))

    def _files_in(self, order):
        return [i for i in order if self.units[i]["kind"] == "file"]

    def _prove(self, ids, request, seen, chosen):
        """Run the tests on exactly the changes that are about to happen. (What _not_proved() looks at, or None; the report if one failed.) No lock
        is held while they run, so the page and the agent go on. If either changes something meanwhile, the proof is worth nothing."""
        def no(why, run=None):
            events.emit("apply.stopped", session=self.state["session"], reason=why[:300], changes=[self.units[i]["n"] for i in order])
            return None, {"applied": [], "held": [], "problems": {"drift": [], "units": {}, "rules": why}, "stopped": None, "not_applied": order, "run": run}
        with self.lock:
            order, _ = self.plan(self._with_request(ids, request))
            try:
                needed = self.tests_needed(chosen)
            except RuleError:  # _apply() says it
                return None, None
            if not needed or not self._files_in(order) or seen is not None and any(seen.get(i) != self.version(self.units[i]) for i in order):
                return None, None
        if not plans.includes(self.tier(), "tests"):
            return no("Nothing was applied. " + plans.missing("tests"))
        if self.wall.problem():
            return no("Nothing was applied, because the tests that have to pass first can't run. " + self.wall.problem())
        now = self._program
        if now is not None and not now.done.is_set():  # the person comes first
            now.stop.set()
        numbers = [self.units[i]["n"] for i in order]
        try:
            with self._copying():
                for _ in range(3):
                    mark = self._refresh_copy(order)
                    for command, folder in needed:
                        self.testing = {"command": command, "since": time.time(), "changes": len(order)}
                        ran = self._behind_the_wall(command, folder, MOST_SECONDS)
                        with self.lock:
                            record = self._record_run(command, folder, ran, plain(ran.output), self.testing["since"], mark, before=numbers)
                        self._stage_copy.put_back()
                        if ran.refused_why:
                            return no("Nothing was applied: %s didn't let %s pass. %s" % (self.wall.name, visible(command)[:200], visible(ran.refused_why)), record["n"])
                        if ran.code != 0:
                            return no("Nothing was applied: %s failed on exactly these changes (exit code %s). What it printed is under Programs." % (
                                visible(command)[:200], ran.code) if not ran.late else "Nothing was applied: %s took longer than %s." % (
                                visible(command)[:200], lasted(MOST_SECONDS)), record["n"])
                    with self.lock:
                        staged, database = self._as_staged(order), self._database_there(order)
                    if self._stage_copy.current(staged, database and database[0]):
                        return mark, None
                return no("Nothing was applied: files in the workspace keep changing while the tests run.")
        except (wall.NoWall, ToolError, OSError) as e:
            return no("Nothing was applied, because the tests that have to pass first couldn't run: %s" % e)
        finally:
            self.testing = None

    def _not_proved(self, order, chosen, proof):
        """Why these changes can't happen yet, or None: asked at the last moment, with the session's lock held."""
        files = self._files_in(order)
        if not files or not self.tests_needed(chosen) or proof is not None and proof == self.files_mark(order):
            return None
        return ("Nothing was applied: the changes are no longer the ones that the tests ran on. Apply them again." if proof else
                "Nothing was applied: the tests have to pass first, and they run when a person applies this")

    # for the person

    def runs(self):
        """What ran, for the review page: the newest last, without what it printed."""
        mark = self.files_mark()
        return [dict({k: r.get(k) for k in ("n", "command", "folder", "code", "seconds", "ended", "at", "kept", "before", "reached", "wall", "said", "refused")}, now=r["mark"] == mark)
                for r in self.state.get("runs", [])[-20:]]

    inside = None  # the AI app that works behind the wall now (inside.py)
    over = False  # that app has ended and Rehearse ends with it, so nobody will answer the page any more

    def inside_shown(self):
        """For the review page: that app, or the last one that did."""
        last = self.state.get("inside")
        return dict(last, running=self.inside is not None) if last else None

    def tests_shown(self):
        """For the review page: which tests must pass whatever is ticked, and which plan it takes to ask for one."""
        try:
            needed = [c for c, _ in self.tests_needed()]
        except RuleError:
            needed = []
        return {"needed": needed, "offer": None if plans.includes(self.tier(wait=False), "tests") else plans.offer("tests")}

    def last_failed(self):
        """What to tell the agent if the person wanted to apply its changes and the tests said no."""
        r = next(iter(self.state.get("runs", [])[-1:]), None)
        if not r or not r.get("before") or r["code"] == 0:
            return ""
        return "\nThe user wanted to apply %s, but %s failed on exactly those changes (exit code %s), so nothing was applied. Repair that. It printed:\n%s" % (
            ", ".join("#%d" % n for n in r["before"]), r["command"], r["code"], shortened(self.store.blob(r["output"]), 6000))

    def run_output(self, n):
        with self.lock:
            r = next((r for r in self.state.get("runs", []) if r["n"] == n), None)
            return {"output": self.store.blob(r["output"])} if r else {}


NO_NETWORK = re.compile(r"ENOTFOUND|EAI_AGAIN|ENETUNREACH|ECONNREFUSED|Could not resolve host|name resolution|Name or service not known|Network is unreachable|"
                        r"Connection refused|getaddrinfo|nodename nor servname", re.I)


def _speakable(name):
    try:
        name.encode("utf-8")
        return "\n" not in name and "\0" not in name
    except UnicodeEncodeError:
        return False


def without_passwords(config):
    """A repository's settings without what could be a password in them."""
    lines = [x for x in config.replace("\\\n", "").split("\n") if not re.match(r"\s*[\w.-]*(extraheader|passw|token|secret|sslkey|sslcert|cookie)[\w.-]*\s*=", x, re.I)]
    return re.sub(r"(://)[^/@\s\"]+@", r"\1", "\n".join(lines))
