"""Sees an approval through when the agent's app is closed, and Rehearse with it, while something approved still waits (grace.py).

It is a second program that does nothing as long as the first one lives: it only listens to the line between them. If that line breaks before
everything has happened, it opens the same changeset at the same address with the same key. So a review page that is open goes on working,
Stop still stops, and what nobody stopped happens when its time is up. Once nothing waits any more and nobody looks at the page, it ends.

What it has to know for that, keys and passwords included, comes over the line and is never written down.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time

BEGIN = ("import json, sys\n"
         "line = sys.stdin.buffer\n"
         "given = json.loads(line.readline())\n"
         "sys.path[:] = given['path']\n"
         "from rehearse import keeper\n"
         "keeper.stand_by(line, given)\n")
# Windows can end a program together with everything it has started. One that was started by a program that is gone already isn't found that way.
STEP_BETWEEN = "import subprocess, sys; subprocess.Popen(sys.argv[1:], stdin=sys.stdin, creationflags=%d)"
ALONE = 0x08000000 | 0x00000200  # no window, and a Ctrl+C in the first program's window isn't meant for this one


class Keeper:
    """The first program's end of the line."""

    def __init__(self, session):
        self.session, self.line = session, None

    def begin(self):
        """Something waits: have the second program there, unless it is already."""
        if self.line is not None:
            return
        me = [sys.executable, "-I", "-B", "-c", BEGIN]
        try:
            with open(os.path.join(self.session.dir, "keeper.log"), "ab") as log:
                more = {"start_new_session": True} if os.name != "nt" else {"creationflags": ALONE}
                p = subprocess.Popen(me if os.name != "nt" else [sys.executable, "-I", "-B", "-c", STEP_BETWEEN % ALONE] + me, stdin=subprocess.PIPE,
                                     stdout=log, stderr=log, cwd=self.session.home, **more)
            p.stdin.write(json.dumps(handed_over(self.session)).encode("utf-8") + b"\n")
            p.stdin.flush()
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            self.session.log("if you close this before %s, nothing of what waits will happen (%s)" % (
                time.strftime("%H:%M", time.localtime(max(g["until"] for g in self.session.state["grace"]))), e))
            return
        self.line = p.stdin
        threading.Thread(target=p.wait, daemon=True, name="rehearse-keeper").start()

    def end(self):
        """Nothing waits any more."""
        line, self.line = self.line, None
        if line is None:
            return
        try:
            line.write(b"done\n")
            line.close()
        except OSError:
            pass


def handed_over(session):
    """What it takes to go on with this changeset somewhere else."""
    here, review = os.path.dirname(os.path.dirname(os.path.abspath(__file__))), session.review
    args = {k: v for k, v in vars(session.plugin_args or argparse.Namespace()).items() if isinstance(v, (str, int, float, bool, list, type(None)))}
    away = {"", os.path.abspath(os.curdir), session.root}  # the agent works there, so no program is taken from there
    from .core import WORDS
    return {"path": [here] + [p for p in sys.path if p != here and p not in away], "words": dict(WORDS), "key": review.key, "port": review.port,
            "once": review.once, "plugin_args": args, "shown": {k: v for k, v in session.changes().items() if k == "key_how"},
            "session": dict(session._given, home=session.home, session_dir=session.dir, upstream_env=session.upstream_env, secret_hosts=session.secrets,
                            tests=session.tests, websites=session.websites, wait=session.wait, programs=session.programs, wall=session.wall_given, seal_key=session.seal_key.hex())}


# the second program's end

def stand_by(line, given):
    for said in iter(line.readline, b""):
        if said.strip() == b"done":
            return
    go_on(given)  # the line broke, so the first program is gone


def _anything_waits(folder):
    try:
        with open(os.path.join(folder, "state.json"), "rb") as f:
            return bool(json.loads(f.read().decode("utf-8")).get("grace"))
    except (OSError, ValueError):
        return False


def go_on(given, quiet=60):
    if not _anything_waits(given["session"]["session_dir"]):
        return
    from . import plans, plugins
    from .core import WORDS, Busy
    from .session import Session
    WORDS.update(given["words"])
    os.environ["REHEARSE_NO_UPDATE_CHECK"] = "1"
    plans.use_saved(given["session"]["home"])
    plugins.load()

    class Kept(Session):
        opens_once = given["once"]

        def changes(self):
            return dict(super().changes(), **given["shown"])
    try:
        session = Kept(review_port=given["port"], review_key=given["key"], plugin_args=argparse.Namespace(**given["plugin_args"]), kept=True, watch_outside=False,
                       **given["session"])
    except Busy:  # somebody has opened it in the meantime
        return
    last = time.time()
    while time.time() - last < quiet:
        time.sleep(0.5)
        if session.state.get("grace") or session._going or session.review.watched():
            last = time.time()
