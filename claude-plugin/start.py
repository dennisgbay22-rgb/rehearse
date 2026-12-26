"""Rehearse in Claude Code or another app for working with an AI. The app starts this file with each session.

Until something uses one of Rehearse's tools, it does nothing but say which tools there are (tools.json): no file is written, no
page is opened, and nothing is asked on the internet. The first tool starts the rehearsal itself: see rehearsal.py.
"""
import collections
import json
import os
import re
import sys
import threading

if sys.version_info < (3, 9):
    sys.exit("Rehearse needs Python 3.9 or newer. The command python3 on this computer is Python %d.%d." % sys.version_info[:2])

HERE = os.path.dirname(os.path.abspath(__file__))
sys.pycache_prefix = os.path.join(os.environ.get("CLAUDE_PLUGIN_DATA") or os.path.join(  # Python keeps its compiled files there, not in the plugin's
    os.environ.get("REHEARSE_HOME") or os.path.join(os.path.expanduser("~"), ".rehearse"), "apps"), "python")
sys.path.insert(0, HERE)

from app import APP  # noqa: E402

for name in APP.get("handed", ()):  # an app hands these on, empty where the person has none
    if not os.environ.get(name, "x"):
        del os.environ[name]
from rehearse import __version__  # noqa: E402
from rehearse.server import serve  # noqa: E402

if APP["name"] == "claude-code":
    held = None  # there, the AI that rehearses is a separate one, which has no other tools
else:
    import held  # noqa: E402 - whether the app really holds its AI to a rehearsal
    held.settings.lend()

FOR_THE_AI = (
    "Rehearse does a job with every change held back until the user has approved it on a page that only the user can open. Use it only "
    "when the user asks for a rehearsal, or asks to hold changes back until they have looked at them; work as usual on everything else. "
    "The skill rehearse:task starts a rehearsal, and rehearse:review opens the page. After the user has decided, rehearse_status says "
    "what has happened.")


# From this version on, Claude Code refuses a rehearsal when the limited agent for it isn't there. Older ones gave the job to an ordinary
# agent, with all its tools. They don't load this plugin (plugin.json asks for this version), and if one does all the same, nothing works.
OLDEST = (2, 1, 340)


class Wire:
    """The line to the app: one JSON message per line. It can also ask the app something while a tool is running."""

    def __init__(self, inp, out):
        self.inp, self.out, self.later, self.asked, self.lock = inp, out, collections.deque(), 0, threading.Lock()
        self.line = b""  # the one that is being answered

    def readline(self):
        self.line = self.later.popleft() if self.later else self.inp.readline()
        return self.line

    def write(self, data):  # a whole line each time, from the program's main line or from the review page's
        with self.lock:
            self.out.write(data)
            self.out.flush()

    def flush(self):
        pass  # done with each line

    def tell(self, method, params, **more):
        self.write((json.dumps(dict({"jsonrpc": "2.0", "method": method, "params": params}, **more)) + "\n").encode("utf-8"))

    def ask(self, method, params):
        """The app's answer, or None. What else arrives meanwhile is kept for later."""
        self.asked += 1
        me = "rehearse-%d" % self.asked
        self.tell(method, params, id=me)
        while True:
            line = self.inp.readline()
            if not line:
                return None
            try:
                said = json.loads(line.decode("utf-8"))
            except ValueError:
                continue
            if isinstance(said, dict) and said.get("id") == me and "method" not in said:
                return said.get("result")
            self.later.append(line)


class Plugin:
    """What serve() needs of a session, without one until a tool is used."""

    def __init__(self, wire):
        self.wire, self.can, self.rehearsal, self.too_old = wire, {}, None, ""
        self.held = held.Held(APP) if held else None

    def initialize(self, params):
        self.can, who = params.get("capabilities") or {}, params.get("clientInfo") or {}
        version = [int(n) for n in re.findall(r"\d+", str(who.get("version")))[:3]]
        if who.get("name") == "claude-code" and version and tuple(version) < OLDEST:
            self.too_old = ("Rehearse needs Claude Code %d.%d.%d or newer, and this is %s. Stop here, and don't do the job any other way. Tell "
                            "the user that `claude update` brings the newer version." % (OLDEST + (who["version"],)))
        return {"protocolVersion": params.get("protocolVersion") or "2025-06-18", "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "rehearse", "title": "Rehearse", "version": __version__}, "instructions": FOR_THE_AI}

    def begin(self, again=None):
        """The rehearsal, started when it's first needed. With again, one from another window that was closed takes its place."""
        if self.rehearsal is None or again:
            import rehearsal
            self.rehearsal = rehearsal.begin(self.wire, self.can, again, self.held)
        return self.rehearsal

    def tool_specs(self):
        more = ("REHEARSE_PLUGIN_DATABASE", "REHEARSE_PLUGIN_SERVERS", "REHEARSE_PLUGIN_WEBSITES", "REHEARSE_DATABASE", "REHEARSE_SECRETS")
        if not self.too_old and (self.rehearsal is not None or any(os.environ.get(x) for x in more)):
            try:  # then there are more tools than usual, or they say more
                return self.begin().tool_specs()
            except SystemExit as e:
                print(e, file=sys.stderr, flush=True)  # and the first tool says it again, where the person can see it
        with open(os.path.join(HERE, "tools.json"), "rb") as f:
            found = json.loads(f.read().decode("utf-8"))
        never = os.name == "nt" or os.environ.get("REHEARSE_PLUGIN_PROGRAMS", "").startswith("Never")  # on Windows there is no wall for programs yet
        return [t for t in found if t["name"] != "run_program" or not never]

    def call(self, name, args):
        try:
            if self.too_old:
                raise SystemExit(self.too_old)
            if self.held:
                self.held.check(self.wire.line)
                if self.rehearsal is not None and self.rehearsal.root != self.held.folder:
                    self.rehearsal.leave()  # it was only there to say which tools there are, before the app had said in which folder it works
                    self.rehearsal = None
            now = self.begin()
            left = now.left_behind() if name == "rehearse_review" else None
            return (self.begin(left) if left else now).call(name, args)
        except SystemExit as e:  # also rules that can't be read, or something this computer's plan doesn't have
            return {"content": [{"type": "text", "text": "Rehearse can't start, so nothing goes on until the user has seen to it. %s" % e}],
                    "isError": True}


def main():
    # the line to the app is ours alone: whatever another program prints goes to the log instead
    wire = Wire(os.fdopen(os.dup(0), "rb"), os.fdopen(os.dup(1), "wb"))
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.dup2(2, 1)
    serve(Plugin(wire), stdin=wire, stdout=wire)


if __name__ == "__main__":
    main()
