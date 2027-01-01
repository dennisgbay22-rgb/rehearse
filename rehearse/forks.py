"""What an app asks the world outside for, when a wall runs it in forks and decides at the end which of them counts (walls.py).

Each fork gets a rehearsal of its own for that: a copy of the person's, with everything that waits there. What its app stages stays in it, so no
fork sees another's, and the person's list shows none of it before the wall has decided. Then the changes of the fork that was drawn join the
list, and the others are gone as if nobody had ever asked for them. Files don't come this way: they are in the copy of the folder (inside.py).
"""
from __future__ import annotations

import json
import os
import shutil

from .core import Store


class Beside(Store):
    """A rehearsal's own changes and contents, over those of the one that it was copied from."""

    def __init__(self, root, first):
        self.first = first
        super().__init__(root)

    def path(self, h):
        own = super().path(h)
        return own if h == "new" or os.path.exists(own) or not os.path.exists(self.first.path(h)) else self.first.path(h)


def _same(a, b):
    """Whether two parts of a rehearsal's state are the same, once they are written down."""
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


class Forks:
    def __init__(self, session, many):
        self.s, self.folder = session, os.path.join(session.dir, "forks")
        shutil.rmtree(self.folder, ignore_errors=True)
        with session.lock:
            self.before = json.loads(json.dumps(session.state))
            self.all = [self._one(n) for n in range(1, many + 1)]

    def _one(self, n):
        s, folder = self.s, os.path.join(self.folder, str(n))
        os.makedirs(folder, 0o700)
        state = dict(self.before, session="%s, fork %d" % (self.before["session"], n), requests=[])
        for k in ("inside", "runs", "grace"):
            state.pop(k, None)
        Store(folder).save(state)
        if os.path.exists(s._shadow()):
            shutil.copy2(s._shadow(), os.path.join(folder, "shadow.db"))
        one = type(s)(**dict(s._made, session_dir=folder, beside=s, start_review=False, watch_outside=False, apply_now=False, programs=False, new=False))
        one.store = Beside(folder, s.store)
        return one

    def adopt(self, n):
        """The changes of fork n join the person's list. Returns what can't, and why: {title: why}."""
        one, s, left = self.all[n - 1], self.s, {}
        with one.lock, s.lock:
            for name in os.listdir(os.path.join(one.dir, "blobs")):
                if not os.path.exists(s.store.path(name)):
                    os.replace(os.path.join(one.dir, "blobs", name), s.store.path(name))
            sql = not _same(one.state["sql"], self.before["sql"])
            decided = sql and not _same(s.state["sql"], self.before["sql"])
            for i, u in one.units.items():
                was = self.before["units"].get(i)
                if _same(u, was):
                    continue
                if decided and u["kind"] == "db" or not _same(s.units.get(i), was):
                    left[one._title(u)] = "you have decided about #%d while it was at work" % u["n"]
                    continue
                s.units[i] = u
            if sql and not decided:
                s.state["sql"] = one.state["sql"]
                if os.path.exists(one._shadow()):
                    os.replace(one._shadow(), s._shadow())
            s.state["tokens"].update({t: i for t, i in one.state["tokens"].items() if i in s.units})
            s.state["seq"] = max(s.state["seq"], one.state["seq"])
            known = {r["key"]: r for r in s.state["reads"]}
            old = {r["key"]: r for r in self.before["reads"]}
            s.state["reads"] = list(dict(known, **{r["key"]: r for r in one.state["reads"] if not _same(r, old.get(r["key"]))}).values())
            s.save()
        return left

    def close(self):
        for one in self.all:
            for up in one.upstreams.values():
                up.close()
        shutil.rmtree(self.folder, ignore_errors=True)
