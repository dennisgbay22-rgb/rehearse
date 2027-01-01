"""What must be right before a rehearsal starts: this computer's plan covers what is asked for, its rules can be read, and
other servers to stand in front of are named. Whatever is wrong ends in SystemExit, with a text for a person."""
from __future__ import annotations

import json
import os
import sys

from . import budgets, plans, plugins, rules
from .core import strip_password


def _home():
    from .session import default_home
    return os.path.abspath(default_home())


def needs(feature, wait=True):
    """Stop here if this computer's plan doesn't have this feature."""
    if not plans.includes(plans.current(_home(), wait), feature):
        raise SystemExit("rehearse: " + plans.missing(feature, in_a_run=os.environ.get("GITHUB_ACTIONS") == "true"))


def covered(database):
    """This database URL, once this computer's plan covers it."""
    if database and database.split("://", 1)[0].lower() in plugins.POSTGRES:
        needs("postgres", wait=False)
        try:
            strip_password(database)
        except ValueError as e:
            raise SystemExit("rehearse: %s" % e)
    return database


def governance():
    try:
        return rules.for_computer(_home())
    except rules.RuleError as e:
        raise SystemExit("rehearse: %s" % e)


def within_plan(g, wait=True):
    """Stop here if these rules use something that this computer's plan doesn't have."""
    for feature, used in (("rules", g.rules or g.hooks or g.calls), ("engines", g.policies), ("grants", g.grants or g.to_read), ("advice", g.judge), ("reading", g.reading),
                          ("escalation", g.escalate or any(r.escalate for r in g.rules)),
                          ("policies", any(r.approvals > 1 or r.approvers for r in g.rules)), ("tests", g.tests), ("wait", g.wait)):
        if used:
            needs(feature, wait)
    return g


def governed(wait=True):
    """Stop here if this computer has rules that its plan doesn't have, instead of going on without them."""
    return within_plan(governance(), wait)


def budget(items, where="--budget"):
    """(for one changeset, across agents): {"email": 5} from email=5, [("email", 20, "day")] from email=20/day."""
    out, across = {}, []
    for item in items:
        for part in item.split(","):
            if not part.strip():
                continue
            name, sep, value = part.partition("=")
            kind = budgets.KINDS.get(name.strip().lower())
            try:
                if sep and kind and "/" in value:
                    across.append((kind,) + budgets.limit(name.strip(), value))
                    continue
                if not sep or kind is None or not value.strip().isdigit():
                    raise ValueError("%s takes KIND=N for one changeset, or %s for every agent together "
                                     "(got %r)" % (where, budgets.HOW, part))
            except ValueError as e:
                raise SystemExit("rehearse: %s" % e)
            out[kind] = int(value)
    return out, across


def wait(text, where="--wait"):
    """How many seconds what can't be taken back waits after an approval, once this computer's plan covers it."""
    if not text:
        return 0
    try:
        seconds = rules.waiting(text, where)
    except rules.RuleError as e:
        raise SystemExit("rehearse: %s" % e)
    needs("wait", wait=False)
    return seconds


def websites(items, where="--website"):
    """The websites that programs in a rehearsal may reach, once this computer's plan covers it."""
    from .websites import read
    try:
        found = read(" ".join(items))
    except ValueError as e:
        raise SystemExit("rehearse: %s: %s" % (where, e))
    if found:
        needs("websites", wait=False)
    return found


def servers(path):
    with open(path, "rb") as f:
        conf = json.loads(f.read().decode("utf-8"))
    conf = conf.get("mcpServers", conf) if isinstance(conf, dict) else {}
    cmds, envs = {}, {}
    for name, spec in conf.items():
        if not isinstance(spec, dict) or not spec.get("command"):
            print("rehearse: skipping %s: only servers started by a command are supported" % name, file=sys.stderr, flush=True)
            continue
        if name == "rehearse" or spec.get("command") == "rehearse":
            continue
        cmds[name] = [spec["command"]] + [str(a) for a in spec.get("args", [])]
        if spec.get("env"):
            envs[name] = {str(k): str(v) for k, v in spec["env"].items()}
    return cmds, envs
