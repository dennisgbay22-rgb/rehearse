"""Alerts in Slack, Microsoft Teams or any webhook, when a person is needed.

Put an incoming webhook's address in REHEARSE_SLACK_WEBHOOK, REHEARSE_TEAMS_WEBHOOK (a Workflows webhook) or
REHEARSE_ALERT_WEBHOOK (plain JSON). For a phone, install the free ntfy app, choose a topic with a name that nobody can guess, and put
its address in REHEARSE_NTFY_TOPIC, such as https://ntfy.sh/rehearse-7hq2xk9d. An address like that lets anyone post, so it is read only from the environment and
never shown or stored.

An alert is sent when changes have been waiting for a minute with nothing new, when the agent asks for a result now, when
an approval was stopped (something moved, or the budget is used up), when something approved waits because it can't be taken back
(grace.py), and when a change failed or may have happened. It says what the review page's list says, never the contents. REHEARSE_ALERT_DETAIL=counts leaves out the titles too.

Sending happens in the background and never holds up or breaks the work.
"""
from __future__ import annotations

import atexit
import os
import queue
import re
import threading
import time

from . import events, plans
from .core import LOCAL_HOSTS, fetch, visible

KINDS = {"file": ("file", "files"), "db": ("database change", "database changes"), "web": ("web request", "web requests"),
         "email": ("email", "emails"), "tool": ("tool action", "tool actions")}
SHOWN = 6
MOST_LINES = 12  # Teams takes 28 KB for a message, and a letter can need six bytes of it


def plural(n, one, many=None):
    return "%d %s" % (n, one if n == 1 else many or one + "s")


def about(seconds):
    n, one = next((seconds // s, w) for s, w in ((86400, "day"), (3600, "hour"), (60, "minute"), (1, "second")) if seconds >= s and seconds % s == 0)
    return plural(n, one)


def places(environ=None):
    """[(kind, address)] from the environment. An address that isn't https is refused, except on this computer."""
    environ = os.environ if environ is None else environ
    out = []
    for kind, name in (("slack", "REHEARSE_SLACK_WEBHOOK"), ("teams", "REHEARSE_TEAMS_WEBHOOK"),
                       ("json", "REHEARSE_ALERT_WEBHOOK"), ("phone", "REHEARSE_NTFY_TOPIC")):
        url = (environ.get(name) or "").strip()
        if not url:
            continue
        host = url.split("://", 1)[-1].split("/", 1)[0].rsplit(":", 1)[0]
        if not url.lower().startswith("https://") and host not in LOCAL_HOSTS:
            raise SystemExit("rehearse: %s must be an https:// address" % name)
        if kind == "phone" and not re.fullmatch(r"https?://[^/]+(/[^/?#]+)*/[\w-]{1,64}", url):
            raise SystemExit("rehearse: %s is a topic's address, such as https://ntfy.sh/rehearse-7hq2xk9d" % name)
        out.append((kind, url))
    return out


def _escape(text):  # what Slack asks for in its text
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack(a):
    text = "*%s*" % _escape(a["title"]) + "".join("\n• " + _escape(x) for x in a["lines"])
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": text[:2900]}},
              {"type": "context", "elements": [{"type": "mrkdwn", "text": _escape(" · ".join(filter(None, (
                  a["where"], None if a["link"] else a["how"]))))[:2900]}]}]
    if a["link"]:  # not a button: Slack puts a warning beside one that no app answers, even when all it does is open a page
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "*<%s|Review>*" % _escape(a["link"])}})
    return {"text": a["title"], "blocks": blocks}


def teams(a):
    def block(text, **more):
        return dict({"type": "TextBlock", "text": text[:2000], "wrap": True}, **more)
    body = [block(a["title"], weight="Bolder", size="Medium")]
    body += [block("- " + x.replace("](", "] ("), spacing="Small") for x in a["lines"]]  # so that the agent's text can't be a link
    body.append(block(" · ".join(filter(None, (a["where"], None if a["link"] else a["how"]))), isSubtle=True))
    card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.4",
            "body": body}
    if a["link"]:
        card["actions"] = [{"type": "Action.OpenUrl", "title": "Review", "url": a["link"]}]
    return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive",
                                                "content": card}]}


def phone(a):
    """What the ntfy app takes. Which topic it is for goes in when it is sent."""
    out = {"title": a["title"][:250], "message": "\n".join(a["lines"] + [a["where"] if a["link"] else "%s. %s" % (a["where"], a["how"])])[:3500],
           "priority": 5 if a["event"] == "escalated" else 4 if a["event"] in ("asked", "failed", "unknown") else 3}
    return dict(out, click=a["link"]) if a["link"] else out


SHAPES = {"slack": slack, "teams": teams, "json": dict, "phone": phone}


class Alerts:
    """Listens to Rehearse's notices and tells people when they're needed."""

    def __init__(self, to, where, link=None, how="Run `rehearse review` on that computer.", waiting=None, quiet=None,
                 detail=None, plan=None, log=None, or_else="", escalate=None):
        self.to, self.where, self.link, self.how = to, where, link, how
        self.plan, self.log, self.or_else = plan, log, or_else  # () -> the plan, asked when there is a first alert to send
        self.waiting = waiting  # () -> the changes waiting now, for the alert after a quiet minute
        self.quiet = float(quiet if quiet is not None else os.environ.get("REHEARSE_ALERT_AFTER") or 60)
        self.titles = (detail or os.environ.get("REHEARSE_ALERT_DETAIL") or "titles") != "counts"
        self.failed, self.escalate, self._late = 0, escalate, []  # escalate: () -> [(seconds, [people])]
        self._queue, self._timer, self._told, self._lock = queue.Queue(), None, None, threading.Lock()
        threading.Thread(target=self._work, daemon=True, name="rehearse-alerts").start()
        events.listen(self.notice)
        atexit.register(self.close)

    # what to say

    def notice(self, n):
        name, change = n["event"], n.get("change") or {}
        if n.get("repository"):  # on GitHub: say which pull request, and link to it
            self.where = "%s #%s" % (n["repository"], n["pull_request"])
            self.link = "%s/%s/pull/%s" % ((os.environ.get("GITHUB_SERVER_URL") or "https://github.com").rstrip("/"),
                                           n["repository"], n["pull_request"])
        if name in ("change.staged", "change.updated"):
            self._later()
        elif name == "apply.requested":
            self.say("asked", "The agent is waiting for you", [n.get("reason") or ""] + self._numbers(n))
        elif name == "apply.waiting":  # whoever hears it can still stop it
            many, by = len(n["changes"]), (n.get("actor") or {}).get("name")
            self.say("approved", "%s, and can't be taken back. %s until %s" % (
                ("%s has approved %s" % (by, plural(many, "change"))) if by else ("1 change is approved" if many == 1 else "%d changes are approved" % many),
                "It can be stopped" if many == 1 else "They can be stopped", time.strftime("%H:%M", time.localtime(n["until"]))),
                ["#%s %s" % x for x in zip(n["changes"], n.get("titles") or [])] if self.titles else self._numbers(n))
        elif name == "apply.called_off":
            by = (n.get("actor") or {}).get("name")
            self.say("called_off", "%s didn't happen: %s changed their mind" % ("1 change" if len(n["changes"]) == 1 else "%d changes" % len(n["changes"]), by or "somebody"),
                     self._numbers(n))
        elif name == "apply.stopped" and n.get("late"):
            self.say("stopped", "Nothing was applied: this computer was asleep or Rehearse was closed when the time was up", self._numbers(n))
        elif name == "apply.stopped":
            said = [n["budget"]] if n.get("budget") else (n.get("drift") or []) + [
                "#%s: %s" % kv for kv in sorted((n.get("problems") or {}).items())]
            self.say("stopped", "Nothing was applied: the budget is used up" if n.get("budget") else
                     "Nothing was applied: something changed since the rehearsal", said)
        elif name in ("change.failed", "change.unknown"):
            title = "#%s %s" % (change.get("n"), change.get("title")) if self.titles else "#%s" % change.get("n")
            self.say(name.split(".")[1], "A change %s" % (
                "failed" if name == "change.failed" else "may or may not have happened"),
                [title + (": " + n["error"] if n.get("error") and self.titles else "")])
        elif name == "approval.escalated":
            self.say("escalated", "Still waiting after %s" % n["after"], ["Now also for: " + ", ".join(n["to"])] + self._numbers(n))
        elif name == "rule.blocked":
            self.say("blocked", "A rule stopped the agent", ["%s%s" % (n["rule"], ": #%s %s" % (change["n"], change["title"]) if change and self.titles else "")])
        elif name == "github.published":
            self.tell_waiting(n.get("changes") or [])

    @staticmethod
    def _numbers(n):
        return ["Changes: " + ", ".join("#%s" % x for x in n["changes"])] if n.get("changes") else []

    def _later(self):
        """Once nothing new has come for a while, say what is waiting. Every new change starts the wait again."""
        with self._lock:
            if self._timer:
                self._timer.cancel()
            self._timer = threading.Timer(self.quiet, self._quiet_now)
            self._timer.daemon = True
            self._timer.start()

    def _quiet_now(self):
        if self.waiting:
            self.tell_waiting(self.waiting())

    def tell_waiting(self, changes):
        now = [(c["n"], c["title"]) for c in changes]
        if not now or now == self._told:  # dealt with meanwhile, or already said
            return
        self._told = now
        if self.titles:
            lines = ["#%d %s" % x for x in now[:SHOWN]]
            if len(now) > SHOWN:
                lines.append("and %d more" % (len(now) - SHOWN))
        else:
            kinds = [c["kind"] for c in changes]
            lines = [", ".join(plural(kinds.count(k), *KINDS[k]) for k in KINDS if k in kinds)]
        self.say("waiting", "%s waiting for your approval" % (
            "1 change is" if len(now) == 1 else "%d changes are" % len(now)), lines)
        self._watch()

    def _watch(self):
        """On a computer: say it again to whoever is next, for as long as the same changes wait."""
        for t in self._late:
            t.cancel()
        self._late = []
        try:
            steps = self.escalate() if self.escalate and self.waiting else []
        except ValueError:  # rules that can't be read: whoever approves is told why
            steps = []
        told = self._told

        def still(seconds, people):
            now = {(c["n"], c["title"]) for c in self.waiting()}
            left = [n for n, title in told if (n, title) in now]
            if left:
                events.emit("approval.escalated", after=about(seconds), to=people, changes=left)
        for seconds, people in steps:
            t = threading.Timer(seconds, still, (seconds, people))
            t.daemon = True
            t.start()
            self._late.append(t)

    def say(self, event, title, lines):
        lines = [visible(" ".join(str(x).split()))[:300] for x in lines if x]  # the agent's text, each on one line
        if len(lines) > MOST_LINES:
            lines[MOST_LINES - 1:] = ["and %d more" % (len(lines) - MOST_LINES + 1)]
        self._queue.put({"event": event, "title": "Rehearse: " + title, "lines": lines,
                         "where": self.where, "link": self.link, "how": self.how})

    # sending it

    def _work(self):
        while True:
            a = self._queue.get()
            try:
                if a and self.plan and any(k != "paired" for k, _ in self.to):
                    has = self.plan()
                    for feature, kinds in (("phone", ("phone",)), ("alerts", ("slack", "teams", "json"))):
                        if any(k in kinds for k, _ in self.to) and not plans.includes(has, feature):
                            self.to = [x for x in self.to if x[0] not in kinds]
                            if self.log:
                                self.log("no alerts are sent%s. " % (" to that phone" if feature == "phone" else " there" if self.to else "") +
                                         plans.missing(feature, bool(self.link)) + self.or_else)
                    self.plan = None
                for kind, url in self.to if a else ():
                    if kind == "paired":  # phones that can open the review page itself: see phone.py
                        url.tell(a)
                        continue
                    body = SHAPES[kind](a)
                    if kind == "phone":
                        url, body["topic"] = url.rsplit("/", 1)
                    self._send(url, body)
            except Exception:  # noqa: BLE001 - what goes wrong with one alert must not keep the next ones from coming
                self.failed += 1
            finally:
                self._queue.task_done()

    def _send(self, url, body):
        for again in (True, False):
            try:
                status = fetch("POST", url, {"Content-Type": "application/json"}, body, timeout=10, stay=True)[0]
                if status < 300:
                    return
                if status < 500 and status != 429:
                    break  # asking again won't help
            except Exception:  # noqa: BLE001 - an alert must never break the work
                pass
            if again:
                time.sleep(1)
        self.failed += 1

    def close(self, timeout=5):
        """Stop listening, and give what is on its way a moment to arrive."""
        events.forget(self.notice)
        with self._lock:
            soon, self._timer = self._timer, None
        if soon and soon.is_alive():  # the agent stopped before a quiet minute was up: say it now
            soon.cancel()
            self._quiet_now()
        for t in self._late:
            t.cancel()
        until = time.time() + timeout
        while self._queue.unfinished_tasks and time.time() < until:
            time.sleep(0.02)


def start(phones=None, **kw):
    """Alerts for this run, or None when there is nobody to tell."""
    to = places() + ([("paired", phones)] if phones else [])
    return Alerts(to, **kw) if to else None
