"""What happens in Rehearse, as notices that extensions can listen to.

Rehearse Enterprise's audit trail is one such listener: it sends every notice to a SIEM tool. Listening never changes
what Rehearse does, and a listener that fails is ignored. Notices carry what the review page shows (change numbers,
kinds, titles, outcomes and who acted), never secret values.
"""
from __future__ import annotations

import getpass
import threading
import time

_listeners = []
_local = threading.local()

AGENT = {"type": "agent", "name": "agent", "via": "mcp"}


def listen(fn):
    """Call fn(notice) for every notice from now on. Returns fn, so it also works as a decorator."""
    if fn not in _listeners:
        _listeners.append(fn)
    return fn


def forget(fn):
    try:
        _listeners.remove(fn)
    except ValueError:
        pass


def listening():
    return bool(_listeners)


def emit(event, **fields):
    """Tell every listener that something happened. Costs nothing when nobody listens."""
    if not _listeners:
        return
    notice = {"event": event, "time": time.time()}
    actor = fields.pop("actor", None) or getattr(_local, "actor", None)
    if actor:
        notice["actor"] = dict(actor)
    notice.update({k: v for k, v in fields.items() if v is not None})
    for fn in list(_listeners):
        try:
            fn(dict(notice))
        except Exception:  # noqa: BLE001 - an audit sink must never break the work
            pass


def current():
    """The actor set with `acting`, on this thread, if any."""
    return getattr(_local, "actor", None)


def person(name=None, via="review page", **extra):
    """Someone acting at this computer. Without a sign-in, that is the operating system's user."""
    if not name:
        try:
            name = getpass.getuser()
        except Exception:  # noqa: BLE001
            name = "unknown"
    out = {"type": "person", "name": str(name), "via": via}
    out.update({k: v for k, v in extra.items() if v})
    return out


class acting:
    """`with acting(actor):` attributes the notices sent inside the block (on this thread) to that actor."""

    def __init__(self, actor):
        self.actor = actor

    def __enter__(self):
        self.before = getattr(_local, "actor", None)
        _local.actor = self.actor
        return self.actor

    def __exit__(self, *exc):
        _local.actor = self.before
        return False
