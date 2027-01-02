"""Which wall programs run behind, and how another wall than Rehearse's own takes its place.

A wall only holds programs. What they change behind it waits for the person, like every other change, whichever wall it is. Rehearse brings a
small one of its own (wall.py). Another one is a command that keeps to the contract below: a stronger sandbox, a small computer of its own, or
one that runs a program several times and compares.

The contract, version 1. Rehearse calls the wall's command with more words behind it:

    COMMAND check       It prints one JSON object: {"version": 1, "name": "what people call it"}, and with "problem" in it, in words for a person,
                        when it can't hold anything here. "same_place": true says that it can't show a folder under another name. "forks": 2 says
                        that it runs every program in that many forks, and decides only at the end which of them counts, or none. Then nothing of
                        a run is to be seen before that. Without it, what a program changes is in the folder at once.
    COMMAND --forks 2 check, COMMAND --forks 2 run JOB
                        The same, where a person has asked for that many forks. A wall that has none doesn't take these words.
    COMMAND run JOB     It runs one program, prints what the program prints, and ends when everything that the program started has ended.
                        JOB is a file with one JSON object:

        command         what to run, as a list, such as ["/bin/bash", "-c", "npm test"]. On Windows, the words make the command line as they are, with a
                        space between them
        files, at       a folder, and where the program sees it. It is the only one that the program may change, and what is in it at the end is
                        what the person will be asked about
        folder          where in it the program starts
        home, home_at   a home folder of its own, and where the program sees it. What it leaves there is kept with the folder
        shown           [[a file or folder, where the program sees it], ...]: only to read. The system's own folders are the wall's business
        hidden          folders that it must never see, even if they lie in one that is shown
        environment     all of its environment variables
        seconds         how long it may take, or null. Then the wall ends it
        terminal        true: the program gets the terminal that the wall itself was started in
        doors           [{"port": 3128, "socket": "/..."} or {"port": 3128, "address": "127.0.0.1:5000"}, ...]: behind the wall, 127.0.0.1:PORT
                        leads to this socket or address outside. There is no other way out. "each": [...] in the place of "socket" has one
                        socket for every fork. "kind": "tools" says that what goes through is Rehearse's tools, one JSON message in a line, so
                        that the wall can read what a program asks the world outside for. Rehearse holds all of it back
        answer          a file for the wall's own answer, one JSON object:
                            code      how the program ended: its exit code
                            late      true, if its time was up
                            drawn     with forks: which one counts. The first is 1
                            said      [sentences about this run for the person, such as "It ran in two forks, and nothing was flagged."]
                            refused   why nothing of this run may be kept, in words for the person. Left out when all is well
                            problem   why nothing was run at all

Without an answer, nothing is kept. What the program sees never tells it what the wall thought of it: the person hears that, and the agent
only that nothing was kept.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from . import wall
from .hooks import environment
from .wall import NoWall, Ran

VERSION = 1


def words(given):
    """The command of a wall as a list, from what a person wrote."""
    given = given.strip()
    return [given] if os.path.isfile(given) else [x.strip('"') for x in shlex.split(given, posix=False)] if os.name == "nt" else shlex.split(given)


def chosen(given, secrets=()):
    """The wall that somebody named, or Rehearse's own. secrets: names of environment variables that no other program gets."""
    return Outside(words(given), secrets) if (given or "").strip() else Own()


class Own:
    """Rehearse's own wall: Bubblewrap on Linux, the system's sandbox on a Mac."""

    name = None  # nobody has to be told about it
    forks = None  # what happens behind it can be seen at once

    def in_forks(self, many):
        raise NoWall("Rehearse's own wall runs an app once. Forks need another one, with --wall.")

    @property
    def same_place(self):
        return wall.system() == "macos"  # there, nothing can be shown under another name

    def there(self):
        """Whether this system has such a wall at all. Whether it works here is what problem() says."""
        return bool(wall.system())

    def problem(self):
        return wall.problem()

    def run(self, command, copy, own_home, seen_as, folder=".", seconds=120, shown=(), hide=(), stop=None, on_output=None, way=None):
        return wall.run(command, copy, own_home, seen_as, folder, seconds, shown, hide, None, stop, on_output, way)


class Outside:
    """A wall that is a program of its own."""

    def __init__(self, command, secrets=()):
        self.command, self.secrets, self._about, self._lock = command, secrets, None, threading.Lock()

    def in_forks(self, many):
        """The same wall, told to run a program in that many forks."""
        it = Outside(self.command + ["--forks", str(many)], self.secrets)
        if not it.problem() and it.forks != many:
            raise NoWall("%s can't run a program in %d forks." % (it.name, many))
        return it

    def there(self):
        return True

    def about(self):
        """What the wall says about itself. It is asked once."""
        with self._lock:
            if self._about is None:
                self._about = self._ask()
            return self._about

    def _ask(self):
        called = " ".join(self.command)[:200]
        try:
            r = subprocess.run(self.command + ["check"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, env=environment(self.secrets))
        except FileNotFoundError:
            return {"problem": "The wall that was chosen for programs isn't installed here: %s." % called}
        except (OSError, subprocess.SubprocessError) as e:
            return {"problem": "The wall that was chosen for programs (%s) doesn't answer: %s" % (called, str(e)[:200])}
        try:
            found = json.loads(r.stdout.decode("utf-8").strip().splitlines()[-1])
            if not isinstance(found, dict) or type(found.get("version")) is not int or not isinstance(found.get("name"), str):
                raise ValueError
        except (ValueError, IndexError):
            said = (r.stderr or r.stdout).decode("utf-8", "replace").strip()
            return {"problem": "%s isn't a wall that Rehearse can use: `%s check` didn't say who it is.%s" % (called, called, " It said: " + said[-300:] if said else "")}
        if found["version"] != VERSION:
            return {"problem": "%s speaks version %d of the contract between Rehearse and a wall, and this Rehearse speaks version %d. Bring the older one up to date."
                               % (found["name"][:80], found["version"], VERSION)}
        return found

    @property
    def name(self):
        return str(self.about().get("name") or "")[:80] or None

    @property
    def same_place(self):
        return self.about().get("same_place") is True

    @property
    def forks(self):
        """In how many forks it runs a program before it decides, or None: what happens behind it can be seen at once."""
        n = self.about().get("forks")
        return n if type(n) is int and 1 <= n <= 64 else None

    def problem(self):
        why = str(self.about().get("problem") or "").strip()[:600]
        return None if not why else why if why[-1] in ".!?)" else why + "."

    def run(self, command, copy, own_home, seen_as, folder=".", seconds=120, shown=(), hide=(), stop=None, on_output=None, way=None):
        job = self.job(shell(command), copy, own_home, seen_as, folder, shown, hide, way.environment() if way else {}, [way.door()] if way else [])
        return self.do(dict(job, seconds=seconds), seconds, stop, on_output)

    def job(self, command, copy, own_home, seen_as, folder=".", shown=(), hide=(), more=None, doors=()):
        """What the wall is asked to do, with the tools that programs need here."""
        home = wall.home_folder()
        home_at = own_home if self.same_place else home
        needs = _windows_tools(home) if os.name == "nt" else wall.tools(home) + sorted(set(wall.certificates().values()))
        return {"command": command, "files": copy, "at": seen_as, "folder": folder, "home": own_home, "home_at": home_at,
                "shown": [[p, p] for p in needs] + [[a, b or a] for a, b in shown], "hidden": list(hide), "seconds": None, "terminal": False, "doors": list(doors),
                "environment": {k: v for k, v in dict(_windows_environment(home_at) if os.name == "nt" else wall.environment(home_at), **(more or {})).items() if v is not None}}

    def do(self, job, seconds=None, stop=None, on_output=None, attend=None):
        """Have the wall run this job. attend: what looks after a program that has a terminal, in the place of the one that gathers what it prints."""
        if self.problem():
            raise NoWall(self.problem())
        private = tempfile.mkdtemp(prefix="rehearse-job-")
        try:
            job = dict(job, version=VERSION, answer=os.path.join(private, "answer.json"))
            at = os.path.join(private, "job.json")
            with open(at, "w", encoding="utf-8") as f:
                json.dump(job, f)
            line = self.command + ["run", at]
            # the wall itself ends a program whose time is up, and gets a little longer to say so
            env = environment(self.secrets)
            ran = attend(line, env) if attend else _gathered(line, env, None if seconds is None else seconds + 20, stop, on_output, job["files"], self.forks or 1)
            return self._heard(job["answer"], ran)
        finally:
            shutil.rmtree(private, ignore_errors=True)

    def _heard(self, at, ran):
        try:
            with open(at, "rb") as f:
                said = json.loads(f.read(1024 * 1024).decode("utf-8"))
            if not isinstance(said, dict):
                raise ValueError
        except (OSError, ValueError):
            if ran.stopped:
                ran.refused_why = ran.hungry or "It was stopped before %s was done with it." % (self.name or "the wall")
                return ran
            raise NoWall("%s ended without saying how the program went, so nothing of it is kept.%s" % (
                self.name or "The wall", " It printed: " + ran.output.decode("utf-8", "replace").strip()[-300:] if ran.output.strip() else ""))
        if said.get("problem"):
            raise NoWall("%s didn't run it: %s" % (self.name or "The wall", str(said["problem"]).strip()[:600]))
        if type(said.get("code")) is not int:
            raise NoWall("%s didn't say how the program ended, so nothing of it is kept." % (self.name or "The wall"))
        ran.code, ran.late = said["code"], ran.late or said.get("late") is True
        ran.said = [str(x)[:500] for x in said.get("said") or [] if x][:10] if isinstance(said.get("said"), list) else []
        ran.refused_why = str(said["refused"])[:1000] if said.get("refused") else None
        if self.forks and not ran.refused_why:
            ran.drawn = said.get("drawn")
            if type(ran.drawn) is not int or not 1 <= ran.drawn <= self.forks:
                raise NoWall("%s didn't say which fork counts, so nothing of it is kept." % (self.name or "The wall"))
        return ran


def shell(command):
    return ["cmd.exe", "/d", "/s", "/c", '"%s"' % command] if os.name == "nt" else wall.shell(command)


def _windows_tools(home):
    """Folders with languages and tools in the person's own folder, by the list that Windows looks through for programs."""
    inside = os.path.normcase(home.rstrip("\\")) + "\\"
    found = [sys.base_prefix] + (os.environ.get("PATH") or "").split(os.pathsep)
    return list(dict.fromkeys(p for p in (os.path.normpath(x.strip('"')) for x in found if x.strip()) if os.path.isabs(p) and os.path.isdir(p)
                              and os.path.normcase(p).startswith(inside)))


def _windows_environment(home):
    keep = ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE", "OS", "LANG", "TZ")
    out = {k: v for k, v in os.environ.items() if k.upper() in keep}
    temp = os.path.join(home, "AppData", "Local", "Temp")
    return dict(out, USERPROFILE=home, HOME=home, LOCALAPPDATA=os.path.join(home, "AppData", "Local"), APPDATA=os.path.join(home, "AppData", "Roaming"), TEMP=temp, TMP=temp,
                REHEARSAL="1", NO_COLOR="1", PYTHONDONTWRITEBYTECODE="1", GIT_TERMINAL_PROMPT="0")


def _gathered(line, env, seconds, stop, on_output, folder, copies):
    """Run the wall and gather what it prints."""
    if os.name != "nt":
        from .hunger import Hunger
        return wall._watch(line, env, [], None, 10 ** 9 if seconds is None else seconds, stop, on_output, Hunger(folder, copies))
    began, kept, state = time.monotonic(), [b""], {"late": False, "stopped": False}
    p = subprocess.Popen(line, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, creationflags=0x00000200)

    def read():
        for data in iter(lambda: p.stdout.read1(65536), b""):
            kept[0] = (kept[0] + data)[-4 * wall.KEPT:]
            if on_output:
                on_output(data)
    t = threading.Thread(target=read, daemon=True)
    t.start()
    while p.poll() is None:
        if stop is not None and stop.is_set() or seconds is not None and time.monotonic() - began > seconds:
            state["stopped" if stop is not None and stop.is_set() else "late"] = True
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            break
        time.sleep(0.05)
    p.wait()
    t.join(2)
    return Ran(p.returncode, kept[0], time.monotonic() - began, **state)
