"""Which plan has which feature, and which plan this computer or workflow has.

Everything it takes to hold an agent's work until a person approves it is free. These come with a paid plan:

    budgets    Pro and up    one budget that every agent shares
    rules      Pro and up    rules about amounts, recipients, tables and rows, and a company's own checks
    postgres   Pro and up    Postgres behind the sql tool
    undo       Team and up   taking back what has happened
    phone      Pro and up    alerts on a phone, and approving from it
    phones     Team and up   more than one phone
    programs   Pro and up    running programs and tests in a rehearsal as often as you like (without a plan, a few times a day)
    tests      Pro and up    nothing happens unless the tests pass, on exactly what was ticked
    websites   Pro and up    websites that a person names, for programs in a rehearsal
    inside     Pro and up    an AI app that works behind the wall itself, so that nothing goes around the approval
    wait       Team and up   time to change one's mind: what can't be taken back waits a while after the approval
    alerts     Team and up   Slack, Microsoft Teams and webhooks
    policies   Team and up   approval rules, GitHub teams and code owners
    grants     Team and up   letting an agent do something by itself for a while
    escalation Team and up   other people may approve once something has waited too long
    advice     Team and up   a second opinion from an AI of the customer's own

On GitHub the key is the workflow's `license-key`; public repositories have all of these for free. On a computer it's
the key given to `rehearse key`, or REHEARSE_LICENSE_KEY. It is checked with Polar at most once a day, and trouble in
reaching Polar never takes anything away.
"""
from __future__ import annotations

import importlib
import json
import os
import threading
import time
import types

from .core import WORDS, atomic_write, sha

ORDER = ("free", "pro", "team", "enterprise")
NEEDS = {"budgets": "pro", "postgres": "pro", "phones": "team", "undo": "team", "alerts": "team", "policies": "team",
         "rules": "pro", "phone": "pro", "programs": "pro", "tests": "pro", "websites": "pro", "inside": "pro", "wait": "team", "grants": "team", "escalation": "team", "advice": "team"}
NAMES = {"budgets": "A budget that every agent shares comes", "postgres": "Postgres comes", "undo": "Undo comes",
         "alerts": "Alerts come", "policies": "Approval rules come", "rules": "Rules about what a change does come",
         "phone": "Approving from your phone, and alerts on it, come", "phones": "More than one phone comes", "programs": "Running programs and tests as often as you like comes",
         "tests": "Applying only what passes the tests comes", "websites": "Websites for programs come", "inside": "Starting your AI app so that nothing goes around your approval comes",
         "wait": "Time to change your mind comes",
         "grants": "Grants come", "escalation": "Escalation comes", "advice": "Advice from an AI of your own comes"}
DAY = 24 * 60 * 60
_looking = set()
_lent = []


class NotIncluded(Exception):
    """A feature that this plan doesn't have. The text says which plan does, and how to get it."""


def called(plan):
    """A plan's name for people. Production Control brings the package Rehearse Enterprise, and its keys begin with RH-ENT."""
    return "Production Control" if plan == "enterprise" else plan.capitalize()


def includes(plan, feature):
    """Whether a plan has a feature. "public" is a public repository; "unverified" is a key that couldn't be checked."""
    return plan in ("public", "unverified") or ORDER.index(plan or "free") >= ORDER.index(NEEDS[feature])


def offer(feature):
    """The plan a feature comes with, and where to get it."""
    from .licence import CHECKOUT, SITE
    return {"plan": called(NEEDS[feature]), "url": CHECKOUT.get(NEEDS[feature]) or SITE}


def missing(feature, on_github=False, in_a_run=False):
    it = offer(feature)
    return "%s with the %s plan. Start its 14-day free trial at %s%s" % (
        NAMES[feature], it["plan"], it["url"], "." if on_github else ", then give this step your key in its env: REHEARSE_LICENSE_KEY: ${{ "
        "secrets.REHEARSE_LICENSE_KEY }}" if in_a_run else ", then %s." % WORDS["key"])


def require(plan, feature, on_github=False):
    if not includes(plan, feature):
        raise NotIncluded(missing(feature, on_github))


def public_run(environ=None):
    """Whether this is a GitHub Actions run (None if it isn't) of a public repository, which has everything for free."""
    env = os.environ if environ is None else environ
    if env.get("GITHUB_ACTIONS") != "true" or not env.get("GITHUB_REPOSITORY"):
        return None
    try:
        from .github import Context, GitHubError
    except ImportError:  # inside an agent app's plugin, which doesn't carry the GitHub part
        return False
    try:
        return not Context(env).private
    except (GitHubError, OSError, ValueError):
        return False


# this computer

def _path(home):
    return os.path.join(home, "key.json")


def _read(home):
    try:
        with open(_path(home), "rb") as f:
            found = json.loads(f.read().decode("utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(home, found):
    os.makedirs(home, mode=0o700, exist_ok=True)
    atomic_write(_path(home), json.dumps(found).encode("utf-8"))  # only this user may read it


def _enterprise():
    """Whether Rehearse Enterprise is here, with a licence it accepts."""
    from . import plugins
    if plugins.ENTERPRISE not in plugins.load().names:
        return False
    check = importlib.import_module(plugins.ENTERPRISE + ".licence")
    try:
        found = check.current()
        if found is not None:
            check.require(found.features[0])
        return found is not None
    except check.LicenceError:
        return False


def look_up(key, environ=None):
    """The plan a key belongs to: "pro", "team", "enterprise", None when it isn't valid, "unverified" when nobody knows."""
    from .licence import licence
    return licence(types.SimpleNamespace(env=os.environ if environ is None else environ, license_key=key), True)[0]


def current(home, wait=True):
    """This computer's plan. With wait=False it never waits for the network: a key that hasn't been checked yet counts, and
    is checked in the background."""
    if _enterprise():
        return "enterprise"
    saved = _read(home)
    key = (os.environ.get("REHEARSE_LICENSE_KEY") or "").strip() or saved.get("key") or ""
    if not key:
        return "free"
    mark = sha("rehearse key " + key)[:16]
    known = saved.get("plan") if saved.get("mark") == mark else None
    if known and time.time() - float(saved.get("checked") or 0) < DAY:
        return known
    if not wait:
        if home not in _looking:
            _looking.add(home)
            threading.Thread(target=current, args=(home,), daemon=True, name="rehearse-key").start()
        return known or "unverified"
    try:
        plan = look_up(key)
        if plan == "unverified":
            return known or plan
        saved.update(mark=mark, plan=plan or "free", checked=time.time())
        _write(home, saved)
        return plan or "free"
    except OSError:
        return known or "unverified"
    finally:
        _looking.discard(home)


def keep(home, key):
    """Save a key for this computer. Returns its plan, or None if Polar says that it isn't valid."""
    plan = look_up(key)
    if plan:
        _take_back()
        _write(home, {"key": key, "mark": sha("rehearse key " + key)[:16], "plan": plan, "checked": time.time() if plan != "unverified" else 0})
    return plan


def use_saved(home):
    """Lend this process's environment the key saved with `rehearse key`: Rehearse Enterprise looks for it there."""
    _take_back()
    key = _read(home).get("key")
    if key and not (os.environ.get("REHEARSE_LICENSE_KEY") or "").strip():
        os.environ["REHEARSE_LICENSE_KEY"] = key
        _lent.append(key)


def _take_back():
    if _lent and os.environ.get("REHEARSE_LICENSE_KEY") == _lent[0]:
        del os.environ["REHEARSE_LICENSE_KEY"]
    _lent.clear()


def forget(home):
    _take_back()
    try:
        os.unlink(_path(home))
        return True
    except FileNotFoundError:
        return False
