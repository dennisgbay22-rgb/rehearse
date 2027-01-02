"""A company's own checks, before and after changes happen, and a second opinion from an AI of its choice.

    "hooks": {"before": [{"command": ["./compliance/check.py"]}, {"url": "https://checks.example.com/rehearse"}],
              "after":  [{"url": "https://tickets.example.com/rehearse"}]},
    "judge": {"command": ["./judge.py"]}

Each gets the changes as JSON: a command on its standard input, an address as a POST. A check before says yes by ending with
0 (or answering HTTP 200, without {"allow": false}). Anything else stops the approval before anything happens: a no, an error,
silence, or a check that isn't there. A check after can't change what has happened, so its trouble is only shown.

The judge only advises. What it says is shown to the person, as an opinion, and nothing in Rehearse decides by it: the text
that it reads was written by the agent, which can try to talk it into anything.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading

from .core import LOCAL_HOSTS, fetch, visible

SECONDS = 60
SAY = ("fine", "look", "reject")


def one(found, where):
    if isinstance(found, dict) and set(found) <= {"command", "url", "seconds"} and ("command" in found) != ("url" in found):
        seconds, cmd, url = found.get("seconds", SECONDS), found.get("command"), found.get("url")
        if type(seconds) is int and 1 <= seconds <= 600:
            if isinstance(cmd, list) and cmd and all(isinstance(x, str) and x for x in cmd):
                return found
            if isinstance(url, str) and (url.lower().startswith("https://") or url.startswith("http://") and
                                         url.split("://", 1)[1].split("/", 1)[0].rsplit(":", 1)[0] in LOCAL_HOSTS):
                return found
    raise ValueError('`%s` takes {"command": ["program", "argument"]} or {"url": "https://..."}, with "seconds" up to 600' % where)


def checked(found):
    if not isinstance(found, dict) or set(found) - {"before", "after"} or not all(isinstance(v, list) for v in found.values()):
        raise ValueError("`hooks` holds the lists `before` and `after`")
    return {k: [one(x, k) for x in v] for k, v in found.items()}


def name(hook):
    return (" ".join(hook["command"]) if "command" in hook else hook["url"].split("?")[0])[:80]


def _line(text, most):
    return visible(" ".join(str(text).split()))[:most]


def _run(hook, message, env, cwd):
    """(whether it went well, what it said)"""
    data = json.dumps(message, default=str)  # as \u00e9: a program on Windows may not read UTF-8 from its input
    seconds = hook.get("seconds", SECONDS)
    if "url" in hook:
        box = []

        def ask():
            try:
                box.append(fetch("POST", hook["url"], {"Content-Type": "application/json"}, data, timeout=seconds, stay=True, follow=False))  # a page to sign in on isn't a yes
            except Exception as e:  # noqa: BLE001 - whatever it was, it wasn't a yes
                box.append(e)
        t = threading.Thread(target=ask, daemon=True)  # a clock of its own: an answer that trickles in never meets a socket's
        t.start()
        t.join(seconds)
        if not box:
            return False, "no answer within %d seconds" % seconds
        if isinstance(box[0], Exception):
            return False, str(box[0])
        status, _, text, _ = box[0]
        return (True, text) if 200 <= status < 300 else (False, "HTTP %d %s" % (status, text[:300]))
    try:
        r = subprocess.run(hook["command"], input=data.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=seconds, env=env, cwd=cwd)
    except subprocess.TimeoutExpired:
        return False, "no answer within %d seconds" % seconds
    except (OSError, ValueError) as e:
        return False, "it couldn't be started: %s" % e
    out = r.stdout.decode("utf-8", "replace")
    return (True, out) if r.returncode == 0 else (
        False, (out + r.stderr.decode("utf-8", "replace")).strip() or "it ended with %d" % r.returncode)


def before(hooks, message, env=None, cwd=None):
    """Why nothing may happen, or None."""
    for hook in hooks or ():
        ok, said = _run(hook, message, env, cwd)
        if ok:
            try:
                answer = json.loads(said) if said.strip() else {}
            except ValueError:
                answer = {}
            if not isinstance(answer, dict) or answer.get("allow", True) is True:
                continue
            said = answer.get("reason") or "it said no"
        return "Nothing was applied: the check \"%s\" stopped it: %s" % (_line(name(hook), 80), _line(said, 400))
    return None


def after(hooks, message, env=None, cwd=None):
    """[what went wrong]"""
    out = []
    for hook in hooks or ():
        ok, said = _run(hook, message, env, cwd)
        if not ok:
            out.append("The check afterwards, \"%s\", had a problem: %s" % (_line(name(hook), 80), _line(said, 300)))
    return out


def advise(hook, message, env=None, cwd=None):
    """The judge's opinion, cut to size: {"summary", "changes": {number: {"say", "why"}}}, or {"problem"}."""
    known = {c["n"] for c in message["changes"]}
    ok, said = _run(hook, message, env, cwd)
    try:
        found = json.loads(said) if ok else None
    except (ValueError, RecursionError):
        found = None
    if not isinstance(found, dict):
        return {"problem": _line("it didn't answer with a JSON object" if ok else said, 300)}
    out, changes = {"summary": _line(found.get("summary") or "", 600), "changes": {}}, found.get("changes")
    for x in changes if isinstance(changes, list) else []:
        if isinstance(x, dict) and type(x.get("n")) is int and x["n"] in known and x.get("say") in SAY:
            out["changes"][x["n"]] = {"say": x["say"], "why": _line(x.get("why") or "", 300)}
    return out


def environment(without=()):
    """What a check is started with: this process's environment, without Rehearse's own settings and the agent's secrets."""
    gone = {n.upper() for n in without}
    return {k: v for k, v in os.environ.items() if k.upper() not in gone and not k.upper().startswith("REHEARSE_")}
