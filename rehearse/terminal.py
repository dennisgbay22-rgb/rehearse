"""The person's terminal for an app behind a wall.

The app doesn't get the terminal itself, in which the person goes on working afterwards. It gets one of its own, and what it writes there and
what the person types is passed on. Where there is no terminal, in a script for example, it reads and writes what Rehearse was given.
"""
from __future__ import annotations

import os
import select
import signal
import subprocess
import sys
import time

from . import wall
from .hunger import Hunger, end_all

# Runs behind the wall, between it and an app that has a terminal. Ctrl+C has to reach the app alone, and not the wall around it: so the app is
# a group of its own, the one that the terminal belongs to. And an app that puts itself to sleep (Ctrl+Z) is woken again, because there is no
# shell here that could do it.
FRONT = """import os, signal, sys
signal.signal(signal.SIGTTOU, signal.SIG_IGN)
app = os.fork()
if not app:
    os.setpgid(0, 0); os.tcsetpgrp(0, os.getpid())
    for s in (signal.SIGINT, signal.SIGQUIT, signal.SIGTERM, signal.SIGHUP, signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU, signal.SIGPIPE, signal.SIGXFSZ):
        signal.signal(s, signal.SIG_DFL)
    os.execvp(sys.argv[1], sys.argv[1:])
for s in (signal.SIGINT, signal.SIGQUIT, signal.SIGTSTP, signal.SIGTTIN): signal.signal(s, signal.SIG_IGN)
while True:
    how = os.waitpid(app, os.WUNTRACED)[1]
    if not os.WIFSTOPPED(how): break
    os.tcsetpgrp(0, app); os.killpg(app, signal.SIGCONT)
try: os.killpg(app, signal.SIGKILL)
except OSError: pass
os._exit(os.WEXITSTATUS(how) if os.WIFEXITED(how) else 128 + os.WTERMSIG(how))
"""


def there():
    return os.name != "nt" and sys.stdin.isatty() and sys.stdout.isatty()


def attend(line, env, fds=(), cwd=None, hunger=None):
    """Run an app until it ends. Returns how it ended (wall.Ran)."""
    return _until_it_ends(_with_a_terminal if there() else _as_it_is, line, env, fds, cwd, hunger)


def without(line, env, fds=(), cwd=None, hunger=None):
    """The same for an app that nobody types into, also where there is a terminal."""
    return _until_it_ends(_as_it_is, line, env, fds, cwd, hunger)


def _until_it_ends(how, line, env, fds, cwd, hunger):
    began = time.monotonic()
    if hunger is None and os.name != "nt":
        hunger = Hunger(cwd or os.curdir)
    ran = wall.Ran(how(line, env, fds, cwd, hunger), b"", time.monotonic() - began)
    ran.hungry = hunger.why if hunger else None
    return ran


def _as_it_is(line, env, fds, cwd, hunger):
    more = {} if os.name == "nt" else {"pass_fds": fds, "preexec_fn": hunger.begin, "start_new_session": True}
    p = subprocess.Popen(line, env=env, cwd=cwd, **more)
    if hunger:
        hunger.watch(p, _end)
    try:
        return p.wait()
    finally:  # also after Ctrl+C, or a signal that ends Rehearse
        _end(p, hunger)


def _end(p, hunger=None):
    """End it with whatever it has left running, as far as the system knows that it belongs to it."""
    if p.poll() is None:
        wall.end_inside(p)
    end_all(p.pid, hunger.own if hunger else ())
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (AttributeError, ProcessLookupError, PermissionError):
        if p.poll() is None:
            p.kill()
    p.wait()


def _with_a_terminal(line, env, fds, cwd, hunger):
    import fcntl
    import pty
    import termios
    import tty
    here, out = sys.stdin.fileno(), sys.stdout.fileno()
    ours, theirs = pty.openpty()

    def same_size(*_):
        try:
            fcntl.ioctl(ours, termios.TIOCSWINSZ, fcntl.ioctl(here, termios.TIOCGWINSZ, b"\0" * 8))
        except OSError:
            pass

    def take_it():
        hunger.begin()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    same_size()
    p = subprocess.Popen(line, stdin=theirs, stdout=theirs, stderr=theirs, env=env, cwd=cwd, pass_fds=fds, start_new_session=True, preexec_fn=take_it)
    hunger.watch(p, _end)
    os.close(theirs)
    before, resized = termios.tcgetattr(here), signal.signal(signal.SIGWINCH, same_size)
    try:
        tty.setraw(here)
        _pass_on(p, here, out, ours)
    finally:
        termios.tcsetattr(here, termios.TCSAFLUSH, before)
        signal.signal(signal.SIGWINCH, resized)
        _end(p, hunger)
        os.close(ours)
    return p.wait()


def _pass_on(p, here, out, ours):
    """What the person types goes in, and what the app writes comes out, until the app has ended."""
    typing = True
    while True:
        ready = select.select([ours] + ([here] if typing else []), [], [], 0.2)[0]
        if here in ready:
            data = os.read(here, 65536)
            if data:
                _all(ours, data)
            else:
                typing = False
        if ours in ready:
            try:
                data = os.read(ours, 65536)
            except OSError:  # Linux says so when nobody holds the other end any more
                data = b""
            if not data:
                p.wait()
                return
            _all(out, data)
        elif p.poll() is not None:
            return


def _all(fd, data):
    while data:
        data = data[os.write(fd, data):]
