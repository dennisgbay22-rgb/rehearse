"""Time to change your mind: what can't be taken back waits a while after somebody approved it, and can still be stopped.

Pressing Apply takes a second, and an email that has gone can't be called back. With --wait 10m (or `wait` in the rules, or the box beside the
button) an approval is split in two. What could be undone happens at once. What couldn't, and whatever uses its result, waits: anybody at the review
page can still stop it, and then it's back on the list as if nobody had approved it.

When the time is up, all of the checks run once more, as at any approval, and it happens under the name of whoever approved it. It is taken off the
record of what waits first, so it can never happen twice. If this computer was asleep or switched off at that moment, nothing happens and the
changes wait for a person again: nobody expects yesterday's email to go out when they open their laptop.

The agent's app may be closed meanwhile, and Rehearse with it. keeper.py sees the approval through then.

Stop counts from the moment it is pressed, also while an agent keeps Rehearse busy. And the record of what waits has a seal, made with a key that is never
written down: an approval that somebody has put into the file by hand, past the review page, isn't one.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time

from . import events, plans
from .core import PENDING, visible
from .rules import RuleError

USUAL = 600    # seconds, for whoever ticks the box and has set nothing
LONGEST = 24 * 3600
LATE = 120     # a computer that was asleep for longer than this when the time was up asks again


def at(moment):
    return time.strftime("%H:%M", time.localtime(moment))


def length(seconds):
    """"10 minutes", "1 hour", "90 minutes"."""
    n, one = (seconds // 3600, "hour") if seconds >= 3600 and seconds % 3600 == 0 else (seconds // 60, "minute") if seconds >= 60 and seconds % 60 == 0 else (
        seconds, "second")
    return "%d %s%s" % (n, one, "" if n == 1 else "s")


class Grace:
    """The part of a Session (session.py) that leaves a person time to change their mind."""

    wait = 0        # seconds: what --wait says
    keeper = None   # the program that goes on when this one is closed: keeper.py
    _clock = None
    _going = None   # what waited and is happening at this moment
    seal_key = b""

    def _seal(self, g):
        what = json.dumps([self.state["session"], {k: v for k, v in g.items() if k != "seal"}], sort_keys=True, default=str)
        return hmac.new(self.seal_key, what.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()

    def _approved_here(self, g):
        return hmac.compare_digest(str(g.get("seal")), self._seal(g))

    # how long

    def waiting_time(self, asked=None):
        """How long an approval waits now. asked: what the person said beside the button (True, False, or nothing), or "over"."""
        if asked == "over":
            return 0
        least = self._governance().wait
        if asked is False or (asked is None and not self.wait):
            return least
        if asked and not self.wait and not plans.includes(self.tier(wait=False), "wait"):
            raise plans.NotIncluded(plans.missing("wait"))
        return max(least, self.wait) or USUAL

    def waits_shown(self):
        """For the box beside the button."""
        try:
            least = self._governance().wait
        except RuleError:  # said when somebody approves
            least = 0
        has = bool(least or self.wait) or plans.includes(self.tier(wait=False), "wait")
        return {"seconds": max(least, self.wait) or USUAL, "on": bool(least or self.wait), "fixed": bool(least), "offer": None if has else plans.offer("wait")}

    def for_good(self, u):
        """Whether nobody knows how this could be taken back afterwards."""
        look = self.undo_outlook(u)
        return not (look and look["can"])

    def _later(self, order):
        """Of these, what waits: what can't be taken back, and whatever uses its result."""
        later = set()
        for i in order:  # a change comes after everything that it uses
            if self.for_good(self.units[i]) or any(d in later for d in self.deps(self.units[i])):
                later.add(i)
        return [i for i in order if i in later]

    # waiting

    def waiting_to_happen(self):
        """{change: the approval it waits under}"""
        return {i: g for g in self.state.get("grace") or [] for i in g["ids"]}

    def _hold_back(self, ids, seconds, accept, force, tests):
        now, all_of_them = time.time(), self.state.setdefault("grace", [])
        self.state["graces"] = self.state.get("graces", 0) + 1
        g = {"id": "g%d" % self.state["graces"], "ids": list(ids), "since": now, "until": now + seconds, "accept": sorted(accept), "force": [i for i in ids if i in force],
             "versions": {i: self.version(self.units[i]) for i in ids}, "by": events.current(), "tests": list(tests) if self._files_in(ids) else [],
             "fixed": seconds <= self._governance().wait}
        g["seal"] = self._seal(g)
        all_of_them.append(g)
        self.state.pop("graced", None)
        self.save()
        for i in ids:
            self._note(self.units[i], "approved", "waits until %s, in case somebody changes their mind" % at(g["until"]))
        events.emit("apply.waiting", session=self.state["session"], changes=self._numbers_of(ids), titles=[self._title(self.units[i]) for i in ids],
                    until=g["until"], seconds=seconds)
        self.watch_the_clock()
        return {"ids": list(ids), "until": g["until"], "seconds": seconds}

    def _numbers_of(self, ids):
        return sorted(self.units[i]["n"] for i in ids)

    def _let_go(self, ids):
        """Take these, and whatever uses their results, off the record of what waits. What was on it."""
        gone = set()
        for g in self.state.get("grace") or []:
            out, more = set(), {i for i in g["ids"] if i in ids}
            while more:
                out |= more
                more = {i for i in g["ids"] if i not in out and any(d in out for d in self.deps(self.units[i]))}
            if out:
                g["ids"] = [i for i in g["ids"] if i not in out]
                g["seal"] = self._seal(g)
            gone |= out
        if gone:
            self.state["grace"] = [g for g in self.state["grace"] if g["ids"]]
            self.save()
        return sorted(gone, key=lambda i: self.units[i]["n"])

    # changing one's mind

    @property
    def _stops(self):
        return self.__dict__.setdefault("_being_stopped", [])

    def _stopped(self, i):
        """Whether somebody is stopping this at the moment. They may still wait for their turn."""
        now = [s for s in list(self._stops) if s["ids"] is None or i in s["ids"]]
        for s in now:
            s["caught"].add(i)
        return bool(now)

    def call_off(self, ids=None, actor=None):
        """Somebody changed their mind. These go back on the list as if nobody had approved them: all of them, or some."""
        mine = {"ids": None if ids is None else set(ids), "caught": set()}
        self._stops.append(mine)  # from here on it counts
        try:
            with self.lock, events.acting(actor or events.current() or events.person()):
                gone = self._let_go(self.waiting_to_happen() if ids is None else ids)
                gone += [i for i in sorted(mine["caught"], key=lambda i: self.units[i]["n"]) if i not in gone and self.units[i]["status"] in PENDING]
                for i in gone:
                    self._note(self.units[i], "stopped", "back on the list: %s changed their mind" % ((events.current() or {}).get("name") or "somebody"))
                if gone:
                    self.state.pop("graced", None)
                    self.save()
                    events.emit("apply.called_off", session=self.state["session"], changes=self._numbers_of(gone))
                return {"stopped": gone}
        finally:
            self._stops.remove(mine)

    def hurry(self, actor=None):
        """Don't wait any longer, where it isn't the rules that say so."""
        with self.lock:
            ready = [g["id"] for g in self.state.get("grace") or [] if not g["fixed"]]
            by = (actor or events.current() or events.person())["name"]
            for i in [i for i, g in self.waiting_to_happen().items() if g["id"] in ready]:
                self._note(self.units[i], "approved", "%s didn't want to wait any longer" % by)
        report = {"applied": [], "problems": None, "stopped": None, "not_applied": [], "held": []}
        for gid in ready:
            now = self._go_ahead(gid, at_once=True) or {}
            report["applied"] += now.get("applied") or []
            if now.get("problems") or now.get("stopped"):
                return dict(now, applied=report["applied"])
        return report

    def _still_as_approved(self):
        """An approval is for what the person saw. What the agent changes afterwards waits for them again."""
        other = [i for i, g in self.waiting_to_happen().items() if self.units[i]["status"] not in PENDING or self.version(self.units[i]) != g["versions"][i]]
        gone = self._let_go(other) if other else []
        if gone:
            numbers = self._numbers_of(gone)
            self.state["graced"] = {"at": time.time(), "why": "edited", "changes": numbers}
            self.save()
            for i in gone:
                self._note(self.units[i], "waiting", "the agent changed it, or something it uses, after it was approved")
            events.emit("apply.stopped", session=self.state["session"], reason="the agent changed something after it was approved", changes=numbers, actor=events.AGENT)

    # when the time is up

    def watch_the_clock(self):
        """Start whatever has to run while something waits: this computer's clock, and the program that goes on when this one is closed."""
        with self.lock:
            if not self.state.get("grace"):
                return
            if self._clock is None:
                clock = threading.Thread(target=self._ticking, daemon=True, name="rehearse-clock")
                try:
                    clock.start()
                except RuntimeError:  # no threads in a web page: the live demo asks tick() itself
                    return
                self._clock = clock
            if self.keeper is not None:
                self.keeper.begin()

    def tick(self):
        """Do what is due by now."""
        with self.lock:
            due = [g["id"] for g in self.state.get("grace") or [] if g["until"] <= time.time()]
        for gid in due:
            self._go_ahead(gid)

    def _ticking(self):
        while True:
            self.tick()
            with self.lock:
                if not self.state.get("grace"):
                    self._clock = None
                    if self.keeper is not None:
                        self.keeper.end()
                    return
            time.sleep(0.25)

    def _go_ahead(self, gid, at_once=False):
        with self.lock:
            g = next((x for x in self.state.get("grace") or [] if x["id"] == gid), None)
            if g is None or any([self._stopped(i) for i in g["ids"]]):  # whoever is stopping it has the next turn
                return None
            self.state["grace"] = [x for x in self.state["grace"] if x is not g]  # first, so that nothing can make it happen twice
            numbers = self._numbers_of(g["ids"])
            if not at_once and time.time() - g["until"] > LATE:
                self._too_late(g, numbers)
                return None
            self.save()
            self._going = g
        try:
            report = self.apply(g["ids"], g["accept"], g["force"], actor=g["by"], seen=g["versions"], tests=g["tests"], wait="over")
        except Exception as e:  # noqa: BLE001 - it runs by itself, so whoever looks at the page has to be told
            self.log("what waited couldn't be applied: %s: %s" % (type(e).__name__, e))
            report = {"applied": [], "held": [], "problems": {"drift": [], "units": {}, "rules": "Nothing was applied: %s: %s" % (type(e).__name__, e)},
                      "stopped": None, "not_applied": g["ids"]}
        with self.lock:
            self._going = None
            self.state["graced"] = {"at": time.time(), "why": "done", "changes": numbers, "report": report}
            self.save()
        return report

    def _too_late(self, g, numbers):
        self.state["graced"] = {"at": time.time(), "why": "late", "changes": numbers, "until": g["until"]}
        self.save()
        for i in g["ids"]:
            self._note(self.units[i], "waiting", "nothing was running at %s, when the time was up" % at(g["until"]) if time.time() > g["until"] else
                       "Rehearse was closed while it waited")
        events.emit("apply.stopped", session=self.state["session"], reason="this computer was asleep or Rehearse was closed when the time was up", changes=numbers,
                    late=True)

    def _grace_after_load(self):
        """What waited when Rehearse was closed goes on if its time isn't up yet, and if it was approved here: keeper.py knows the key to the seal. After a
        restart of the computer nobody does, so the person is asked again."""
        with self.lock:
            for g in list(self.state.get("grace") or []):
                if time.time() - g["until"] > LATE or not self._approved_here(g):
                    self.state["grace"].remove(g)
                    self._too_late(g, self._numbers_of(g["ids"]))
        self.watch_the_clock()

    # what is said about it

    def graces_shown(self):
        now = [self._going] if self._going else []
        return [{"id": g["id"], "ids": g["ids"], "until": g["until"], "since": g["since"], "fixed": g["fixed"], "by": (g["by"] or {}).get("name"), "now": g in now}
                for g in now + list(self.state.get("grace") or [])]

    def approved_and_waiting(self, ids=None):
        """A sentence for the agent about what is approved and waits, or nothing."""
        waits = {i: g for i, g in self.waiting_to_happen().items() if ids is None or i in ids}
        if not waits:
            return ""
        numbers, until = self._numbers_of(waits), at(max(g["until"] for g in waits.values()))
        return ("The user has approved %s. It can't be taken back, so it waits until %s, in case they change their mind. You don't need to do anything for that. "
                "Changing it now would mean that they have to approve it again." % (", ".join("#%d" % n for n in numbers), until) if len(numbers) == 1 else
                "The user has approved %s. They can't be taken back, so they wait until %s, in case the user changes their mind. You don't need to do anything for that. "
                "Changing one of them now would mean that the user has to approve it again." % (", ".join("#%d" % n for n in numbers), until))

    def _note(self, u, word, why):
        self._receipt_line("%s  #%-3d %-9s %s  (%s)" % (time.strftime("%Y-%m-%d %H:%M:%S"), u["n"], word, " ".join(self._title(u).split()), visible(why)))
