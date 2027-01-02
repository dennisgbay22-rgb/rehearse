"""Where the rules meet a rehearsal: what they stop, what they let happen by itself, and whose approval is missing."""
from __future__ import annotations

import json
import os
import re
import time

from . import budgets, engines, events, hooks, plans, reading, rules, triage
from .core import APPLIED, APPLYING, PENDING, SKIPPED, STAGED, UNKNOWN, ToolError, _strings, fill_email, fill_request, fill_sql, sha, substitute


def _names(ns):
    return ", ".join("#%d" % n for n in ns)


class Governing:
    """The rules' side of a Session (session.py). Without rules it does nothing."""

    advice = None  # the judge's opinion on the changes as they were: {"for": {number: version}, ...}
    marks = None   # what the agent has read in this rehearsal (reading.py), where an agent works

    def _governance(self):
        """This computer's rules, as they are at this moment. A pull request has its repository's policy instead."""
        return rules.for_computer(self.home)

    def rules_version(self):
        """Which settings are in force (rules.version_of), or None without any."""
        return self._governance().version

    def _ledger(self):
        return budgets.ComputerLedger(self.home, "automatic.db")

    def _agent(self):
        return self.state.get("agent")

    def _parts(self, u):
        """The facts of a change, with the real values that are known by now."""
        kind, p, resolve = u["kind"], u["payload"], self.resolver()
        if kind == "web":
            p = dict(p, **fill_request(p, resolve)[0])
        elif kind == "email":
            p = fill_email({k: p.get(k) or [] for k in ("to", "cc", "bcc", "subject", "body")}, resolve)[0]
        elif kind == "tool":
            p = dict(p, args=substitute(p["args"], resolve)[0])
        elif kind == "db":
            def filled(s):
                try:
                    return dict(s, sql=fill_sql(s, resolve, "://" in str(p.get("database")))[0])
                except ValueError:  # it fails when its turn comes, which says why
                    return s
            p = dict(p, statements=[filled(s) for s in p["statements"]])
        return rules.facts_of(kind, p, self._agent(), u.get("marks"))

    def _judged(self, u, g, fresh=False):
        """What the rules say about a change, and OPA or Cedar with them. fresh: ask those again, whatever they said a moment ago."""
        parts = self._parts(u)
        verdict = rules.judge(g.all(), parts, heard=self._heard(g, parts, u, fresh))
        if verdict.allowed and not self._lets():
            verdict.allowed = []
        if any(r.engine for r in verdict.allowed) and not plans.includes(self.tier(wait=False), "engines"):
            verdict.allowed = [r for r in verdict.allowed if not r.engine]
        return verdict

    def _lets(self):
        """Whether anything may happen without a person. A plan that ends takes that away, and never what a rule forbids."""
        return plans.includes(self.tier(wait=False), "rules")

    def _heard(self, g, parts, u=None, fresh=False, reads=False):
        """What OPA and Cedar say about these parts of a change, or about something that only reads."""
        if not g.policies:
            return []
        about = {"session": self.state["session"], "reads": reads or bool(u and u.get("read"))}
        if u is not None:
            about["change"] = u["n"]
        if fresh and events.current():
            about["by"] = {k: events.current().get(k) for k in ("type", "name", "via")}
        asked, (env, cwd), out = engines.questions(parts, about), self._surroundings(), []
        for policy in g.policies:
            try:
                answers = policy.ask(asked, env, cwd, fresh)
            except engines.PolicyError as e:
                answers = e
            out.append((policy, answers, not any(q["context"]["unknown"] or "?" in (q["resource"]["id"], q["action"].partition(":")[2]) for q in asked)))
        return out

    def policy_versions(self):
        """{"OPA": which version of its policy it goes by}, where that can be told."""
        g = self._governance()
        return {p.name: p.version(self._surroundings()[1]) or "?" for p in g.policies if p.enforce}

    # while the agent works

    def _calling(self):
        """Hold the agent to its number of calls (`calls`)."""
        g = self._governance()
        if g.calls:
            top, period = g.calls
            now, seconds = time.monotonic(), budgets.PERIODS[period]
            self._called = [t for t in self.__dict__.get("_called", []) if t > now - seconds]
            if len(self._called) >= top:
                raise ToolError("That's %d calls in the last %s, which is the most the rules allow. Go on in %d seconds." % (
                    top, period, int(self._called[0] + seconds - now) + 1))
            self._called.append(now)
        return g

    # reads: they are real at once

    def limits(self, g=None):
        """What may be read here."""
        g = g or self._governance()
        lent = g.to_read if g.to_read and plans.includes(self.tier(wait=False), "grants") else ()
        return reading.Limits(g.reading, lent, self._agent())

    def _may_read(self, kind, payload):
        """What stands against a read from the web or with a tool is asked about first: a rule that forbids it, a limit, or a key that doesn't
        belong there. Returns why it waits for the person like a change, as a list: an empty one lets it go out. A rule has to be sure:
        a read has few of the fields that rules about changes ask for."""
        g, why = self._governance(), []
        marks = self._carries(kind, payload)
        parts = rules.facts_of(kind, payload, self._agent(), marks)
        facts = parts[0]
        fitting = [r for r in g.rules if r.fits(facts) is True]
        for r in fitting:
            if r.do == "block":
                events.emit("rule.blocked", session=self.state["session"], rule=r.name, reason="a read")
                raise ToolError("The rule \"%s\" doesn't allow this%s." % (r.name, ": " + r.why.rstrip(".") if r.why else ""))
        limits = self.limits(g)
        no = limits.page(payload["url"], payload.get("headers")) if kind == "web" else limits.tool(payload["server"], payload["tool"])
        if no and no.never:
            events.emit("reading.refused", session=self.state["session"], reason=no.text)
            raise ToolError("%s." % no.text)
        asks = self._ask_first(g, parts)
        if self._same_read(kind, payload) in self._let:
            return why
        keys = self._leaks(kind, payload, marks)
        why += keys + ([] if keys else self._of_its_own(kind, payload, limits)) + asks
        why += ["the rule \"%s\" asks for a person%s" % (r.name, ": " + r.why.rstrip(".") if r.why else "") for r in fitting
                if r.do == "ask" and any(x in str(r.source.get("when")) for x in ("carries", "outside"))]
        if no and self._place(kind, payload) not in self._let:
            why.append(no.text[:1].lower() + no.text[1:])
        return why

    def _of_its_own(self, kind, payload, limits):
        """Once the agent has read a key: an address that takes along what nobody can read might be that key, in a code that it has invented."""
        if self.marks is None or self.marks.has_read is None:
            return []
        if kind == "web":
            body = payload.get("body")
            asked = [(payload["url"], [payload["url"], payload.get("headers"), body if isinstance(body, str) or body is None else json.dumps(body, default=str)])]
        else:  # a tool that reads a website for the agent
            asked = [(x, [x]) for x in _strings(payload["args"]) if re.match(r"https?://", x, re.I)]
        for url, out in asked:
            host = reading.site(url)[0]
            if limits.vouched(url) or self._place(kind, payload) in self._let or not self.marks.made_up([x for x in out if x], host):
                continue
            return ["the agent has read a key (it %s), and this address takes something along to %s that isn't words and that it has read nowhere. That could be the key in a code of its own" % (
                reading.came_from(self.marks.has_read), host)]
        return []

    def _ask_first(self, g, parts):
        """OPA's or Cedar's word on a read, before it is real. A clear no stops it here. Returns why it waits for somebody, where that is what it
        says: what it has no opinion on is read as always."""
        why = []
        for policy, answers, _ in self._heard(g, parts, reads=True):
            if not policy.enforce:
                continue
            if isinstance(answers, engines.PolicyError):
                raise ToolError("%s can't be asked, so this isn't read until it answers: %s" % (policy.name, str(answers).rstrip(".")))
            for a in answers:
                about = "The rule \"%s\" %%s%s" % (policy.name, ": " + a.why.rstrip(".") if a.why else "")
                if a.do == "block":
                    events.emit("rule.blocked", session=self.state["session"], rule=policy.name, reason="a read")
                    raise ToolError((about % "doesn't allow this") + ".")
                if a.do == "ask" and not a.broken and (a.why or a.approvers):
                    why.append("t" + (about % "asks for a person")[1:])
        return list(dict.fromkeys(why))

    def may_read_from(self, tables, sql):
        """OPA's or Cedar's word on a statement that reads these tables. An answer from a database can't wait for an approval here, so it has to be
        a yes, or nothing at all."""
        g = self._governance()
        if g.policies and tables:
            why = self._ask_first(g, [{"kind": "sql", "agent": self._agent() or rules.CANT, "carries": [], "outside": [], "verbs": ["select"], "tables": [rules.Fixed(t) for t in tables],
                                       "rows": 0, "whole_table": False, "text": sql}])
            if why:
                raise ToolError("%s. Rehearse can't hold back what a statement reads, so it wasn't run. Tell the user, if you need it." % (why[0][:1].upper() + why[0][1:]))

    @property
    def _let(self):
        """What the person has approved of this rehearsal's reads: these places, and exactly these requests."""
        return self.__dict__.setdefault("_let_out", set())

    @staticmethod
    def _place(kind, p):
        return (kind, reading.site(p["url"], p.get("headers"))[0] if kind == "web" else "%s.%s" % (p["server"], p["tool"]))

    @staticmethod
    def _same_read(kind, p):
        return sha(json.dumps([kind] + [p.get(k) for k in ("method", "url", "headers", "body", "server", "tool", "args")], sort_keys=True, default=str))

    def _leaves(self, kind, p):
        """(what goes out in this, where it goes)"""
        if kind == "web":
            return [p.get(k) for k in ("url", "headers", "body", "undo", "undo_body", "when")], reading.site(p["url"], p.get("headers"))[0]
        if kind == "tool":
            return p["args"], "tools:" + p["server"]
        if kind == "email":
            return [p.get(k) for k in ("to", "cc", "bcc", "subject", "body")], None
        if kind == "db":
            return [[s["sql"], s.get("params")] for s in p["statements"] if s["kind"] == "write"], None
        if p.get("raw") or not p.get("final_blob"):
            return "", None
        return reading.added(self.store.blob(p["base_blob"]) if p.get("base_blob") else "", self.store.blob(p["final_blob"])), "files:" + p["path"]

    def _carries(self, kind, p):
        """What this has in it of what the agent has read, and of the keys that it could have read."""
        self._know_keys()
        return self.marks.carried(*self._leaves(kind, p)).facts(self.marks.outside)

    def _know_keys(self):
        """The keys in the project's own files. The app's other tools can read those without Rehearse, and what they have read could be handed on here."""
        now, known = time.monotonic(), self.__dict__.setdefault("_key_files", {})
        if now < self.__dict__.get("_keys_again", 0):
            return
        self._keys_again = now + 30
        for name, looks in reading.key_files(self.root).items():
            if known.get(name) != looks:
                known[name] = looks
                try:
                    with open(os.path.join(self.root, name), "rb") as f:
                        self.marks.saw(["files:" + name], f.read().decode("utf-8", "replace"), "files:" + name, words=False)
                except OSError:
                    continue

    def _told_keys(self, value):
        """The keys in something that would stand in a pull request, where others can read it. Those that stand in the repository anyway don't count."""
        if self.marks is None or not self.told:
            return []
        self._know_keys()
        return [k for k in self.marks.carried(value, None).keys if not reading.no_secret_there(self.root, self._committed(), k)]

    def _committed(self):
        now, (at, names) = time.monotonic(), self.__dict__.get("_committed_at") or (0, None)
        if names is None or now - at > 30:
            names = reading.committed(self.root)
            self._committed_at = (now, names)
        return names

    def _must_not_be_told(self, u):
        """Why this change can't go into a pull request, or None."""
        p = u["payload"]
        value = self._leaves(u["kind"], p)[0]
        if u["kind"] == "file" and p["path"] not in self._committed() and not p.get("raw"):  # all of it would be new there, and not only what is changed
            value = [p["path"]] + [self.store.blob(p[k]) for k in ("base_blob", "final_blob") if p.get(k)]
        keys = self._told_keys(value)
        return keys and "This has %s in it, and what waits goes into the pull request, where others can read it" % " and ".join(dict.fromkeys(
            k.shown() + (" that %s" % reading.came_from(k.came[0]) if k.came else "") for k in keys[:3]))

    def _mark(self, u):
        """Note on a change what it has in it of what the agent has read."""
        marks = self._carries(u["kind"], u["payload"])
        if u["kind"] == "file" and u["payload"].get("raw") and u["payload"].get("from"):
            marks["carries"].append("files:" + u["payload"]["from"])
        u["marks"] = marks

    @staticmethod
    def _leaks(kind, p, marks):
        """What a person should know of the keys in this, a sentence for each."""
        where = {"web": "it would send %%s to %s" % (reading.site(p["url"], p.get("headers"))[0] or "a site that can't be told") if kind == "web" else "",
                 "tool": "it would hand %%s to %s" % p.get("server"), "email": "it would send %s by email", "db": "the database would hold %s", "file": "this file would hold %s"}[kind]
        return [where.replace("%s", shown + (" that %s" % reading.came_from(label) if label else "")) for shown, label in (marks or {}).get("keys") or []]

    def _has_gone(self, u):
        """The person has let this happen, so its key may go there again in this rehearsal, and the same may be read again."""
        if self.marks is None or u["kind"] not in ("web", "tool"):
            return
        self.marks.let_out(*self._leaves(u["kind"], u["payload"]))
        if u.get("read"):
            self._let.update((self._same_read(u["kind"], u["payload"]), self._place(u["kind"], u["payload"])))

    def saw(self, labels, value, home=None):
        """Keep in mind what the agent has just read. home: the site or the server it is from, where a key in it belongs."""
        if self.marks is None:
            return
        self.marks.saw(labels, value, home)
        known = self.state.setdefault("seen", {"labels": [], "outside": []})  # only what it was: it is asked for when the rehearsal goes on later
        known["labels"] += [x for x in labels if x not in known["labels"]]
        known["outside"] = list(self.marks.outside)

    def _read_before(self):
        """An agent goes on with an earlier rehearsal: take in again what was read in it, as far as that is kept."""
        before = self.state.get("seen") or {}
        if self.marks is None or not before:
            return
        had, here = set(before.get("labels") or []), reading.site
        for r in self.state["reads"]:
            try:
                if r["source"] == "file":
                    if r.get("blob"):
                        self.saw(["files:" + r["path"]], self.store.blob(r["blob"]), "files:" + r["path"])
                        had.discard("files:" + r["path"])
                elif r["source"] == "sql":
                    labels = ["sql:" + t for t in r.get("tables") or ["?"]]
                    self.saw(labels, r.get("rows") or [])
                    had -= set(labels) if r["nrows"] <= len(r.get("rows") or []) else set()
                elif r["source"] in ("web", "tool"):
                    label, home = ("web:" + here(r["url"])[0], here(r["url"])[0]) if r["source"] == "web" else ("tools:%s.%s" % (r["server"], r["tool"]), "tools:" + r["server"])
                    self.saw([label], self._read_value(r), home)
                    had.discard(label)
            except (OSError, ValueError, KeyError):
                continue
        for run in self.state.get("runs") or []:
            try:
                self.saw(["programs"], self.store.blob(run["output"]))
            except (OSError, KeyError):
                continue
        self.marks.full = bool(had - {"programs"})  # the rest isn't known any more
        self.marks.outside = list(before.get("outside") or [])

    def _saw_site(self, url, value):
        host = reading.site(url)[0]
        if self.marks is not None and not self.limits().vouched(url):
            self.marks.visited(url)
        self.saw(["web:" + (host or "?")], value, host)

    def _saw_tool(self, entry, value):
        if self.marks is not None and (entry["spec"].get("annotations") or {}).get("openWorldHint") is True:
            self.marks.reached(entry["server"])
        self.saw(["tools:%s.%s" % (entry["server"], entry["upstream_name"])], value, "tools:" + entry["server"])

    def _saw_result(self, u):
        """A change has really happened, and the agent hears what came of it."""
        p = u["payload"]
        if u["kind"] == "web":
            self.saw(["web:" + (reading.site(p["url"])[0] or "?")], u["result"], reading.site(p["url"])[0])
        elif u["kind"] == "tool":
            self.saw(["tools:%s.%s" % (p["server"], p["tool"])], u["result"], "tools:" + p["server"])

    def has_from(self, u):
        """What something in this change comes from, for a person. Files say it only for keys: most of what an agent writes into one comes from another."""
        if u["kind"] not in ("web", "email", "tool"):
            return []
        there = {"web": "web:", "tool": "tools:"}.get(u["kind"], "") + ("" if u["kind"] == "email" else self._place(u["kind"], u["payload"])[1])
        return [reading.in_words(x) for x in (u.get("marks") or {}).get("carries") or [] if x not in ("?", there)][:12]  # what comes from there is no news

    def _not_readable(self, rel):
        """Why the agent may not read this file, or None."""
        no = self.limits().file(rel)
        return no and "%s.%s" % (no.text, "" if no.never else " This is something else. If you need it, ask the user: `rehearse grant files --read \"%s\" --for 1h` lets you "
                                 "read it for a while." % rel)

    def looks_deeper(self):
        """Whether somebody asks where something comes from: then a view has to say which tables it is made from."""
        g = self._governance()
        return bool(g.policies) or any("carries" in str(r.source.get("when")) for r in g.all())

    def refuse_to_read(self, no):
        """Stop a statement that reads what the agent may not read."""
        events.emit("reading.refused", session=self.state["session"], reason=no.text)
        raise ToolError("%s, so this statement wasn't run.%s" % (no.text, "" if no.never else " If you need more, ask the user: `rehearse grant sql --read TABLE --for 1h` "
                                                                  "lets you read a table for a while."))

    def _may_stage_sql(self, sql, rowcount, params=None):
        """Asked before a statement joins the staged transaction, so that a forbidden one doesn't spoil the rest of it."""
        if self._told_keys([sql, params]):
            raise ToolError("This has a key in it, and what waits goes into the pull request, where others can read it. Nothing was staged.")
        g, this = self._governance(), {"database": self.database or self.sqlite, "statements": [{"kind": "write", "sql": sql, "rowcount": rowcount}]}
        facts = rules.facts_of("db", this, self._agent(), self.marks and self._carries("db", this))
        verdict = rules.judge([r for r in g.rules if r.do == "block"], facts, heard=self._heard(g, facts))
        if verdict.blocked and (verdict.sure or rowcount is not None):
            events.emit("rule.blocked", session=self.state["session"], rule=verdict.blocked.name)
            raise ToolError("%s. Nothing was staged." % verdict.why())

    def _touched(self, before):
        return [u for u in sorted(self.units.values(), key=lambda u: u["n"]) if u["status"] == STAGED and u["updated"] != before.get(u["id"])]

    def _staged(self, before, g):
        """The agent has staged something: refuse what a rule forbids, and do at once what one allows. Returns what to tell it."""
        said, touched = [], self._touched(before)
        if touched and self.marks is not None:
            for u in touched:
                self._mark(u)
                why = self.told and self._must_not_be_told(u)
                if why and u["id"] not in before:  # as if it had never been there: what is discarded would go along too
                    del self.units[u["id"]]
                    self.state["tokens"] = {t: i for t, i in self.state["tokens"].items() if i != u["id"]}
                u["told"] = bool(why)
                if why:
                    self.save()
                    raise ToolError("%s. %s%s" % (why, "Nothing was staged." if u["id"] not in before else "It is part of change #%d now, which can't be published like this, so take the key out "
                                                  "of it." % u["n"], " Write ${secret:NAME} where the key belongs: `secrets:` in the workflow says which ones there are, and where each may go." if (
                                                      u["kind"] == "web") else ""))
            self.save()
        for u in touched if g.decides() else ():
            verdict = self._judged(u, g)
            if verdict.blocked:
                if u["id"] not in before:  # a change of its own, so it can go
                    self.discard([u["id"]], actor=events.AGENT)
                    u["error"] = verdict.why()
                    self.save()
                events.emit("rule.blocked", session=self.state["session"], rule=verdict.blocked.name, change=self.notice_change(u))
                raise ToolError("%s. %s" % (verdict.why(), "Nothing was staged." if u["id"] not in before else
                                            "It is staged as part of change #%d, which can't be approved like this. Undo that part, or tell the user." % u["n"]))
            if verdict.allowed:
                said.append(self._by_rule(u, verdict))
        return [x for x in said if x]

    def _by_rule(self, u, verdict):
        named = any(r.engine or u["kind"] == "web" and "host" in str(r.source.get("when")) for r in verdict.allowed)  # where it goes is what has been allowed
        if any(self.units[d]["status"] != APPLIED for d in self.deps(u)) or self.doubts(u, keys=not named):
            return None
        try:
            found = rules.take(self._ledger(), verdict.allowed, self._parts(u), self.state["session"])
        except budgets.BudgetError as e:
            self.log(str(e))
            return None
        if not found:
            return None
        rule, give_back = found
        actor = {"type": "rule", "name": rule.name, "via": "grant" if rule.grant else "rules"}
        done = False
        try:
            with events.acting(actor):
                report = self._apply([u["id"]], by_rule=True)
            done = u["status"] in (APPLIED, UNKNOWN, APPLYING)
        finally:
            if not done:
                give_back()
        if u["status"] == APPLIED:
            u["by_rule"] = rule.name
            self.save()
            return "The user allowed this in advance (%s \"%s\"), so it has happened.\n%s" % (
                "grant" if rule.grant else "rule", rule.name, self._now_answer([u["id"]], None))
        why = u.get("error") or (report["problems"] or {}).get("rules") or (report["problems"] or {}).get("budget") or "something changed since you read it"
        return "Change #%d was allowed in advance, but it %s, so it waits for the user: %s" % (
            u["n"], "may or may not have happened" if u["status"] == UNKNOWN else "didn't happen", str(why)[:500])

    def _steps(self):
        """Who is told next, and when, while something waits on this computer."""
        g = self._governance()
        if not plans.includes(self.tier(wait=False), "escalation"):
            return []
        with self.lock:
            asked = [r for u in self.units.values() if u["status"] in PENDING for r in self._judged(u, g).asks if r.escalate]
        return sorted({(s, tuple(p)) for r in asked for s, p in r.escalate} | {(s, tuple(p)) for s, p in g.escalate})

    # when a person approves

    def _ruled(self, order, by_rule=False):
        """Why the rules don't let these happen now, or None."""
        g = self._governance()
        if not g.decides():
            return None
        now, who, wrong, fields = time.time(), events.current() or {}, [], []
        for u in (self.units[i] for i in order):
            verdict = self._judged(u, g, fresh=True)
            if verdict.blocked or verdict.problem:
                wrong.append("#%d: %s." % (u["n"], verdict.why() or verdict.problem))
                continue
            if by_rule:
                if not verdict.allowed:
                    wrong.append("#%d: no rule allows it any more." % u["n"])
                continue
            named = [r for r in verdict.asks if r.approvals > 1 or r.approvers]
            if named and who.get("via") in ("sso", "passkey"):  # nobody else is known for certain
                said = {p: v for p, v in (u.get("said") or {}).items() if v == self.version(u)}
                said[who["name"].lower()] = self.version(u)
                u["said"] = said
                fields.append(u)
            wrong += ["#%d: %s." % (u["n"], x) for x in self._lacking(u, named, g, now)]
        if fields:
            self.save()
        if not wrong:
            return None
        events.emit("apply.stopped", session=self.state["session"], reason="the rules", problems={str(k): x for k, x in enumerate(wrong[:20], 1)})
        return "Nothing was applied. " + " ".join(wrong[:10]) + (" And %d more." % (len(wrong) - 10) if len(wrong) > 10 else "")

    def _lacking(self, u, asks, g, now):
        """What these rules still ask for."""
        out, said = [], [p for p, v in (u.get("said") or {}).items() if v == self.version(u)]
        for r in asks:
            allowed = r.approvers + rules.reached(g.escalate if r.escalate is None else r.escalate, u["updated"], now) if r.approvers else None
            have = sorted(p for p in said if allowed is None or p in allowed)
            if len(have) < r.approvals:
                out.append("the rule \"%s\" asks for %s%s%s" % (
                    r.name, "%d approvals" % r.approvals if r.approvals > 1 else "an approval",
                    " from " + ", ".join(allowed) if allowed else "", ", and has %d (%s)" % (len(have), ", ".join(have)) if have else ""))
        if out and (events.current() or {}).get("via") not in ("sso", "passkey") and not said:
            out[-1] += ". That takes people who show who they are: each with a passkey of their own, signed in with Rehearse Enterprise, or on a pull request on GitHub"
        return out

    def _at_its_turn(self, u):
        """The last look, with every real value in: why this may not be sent after all, or None."""
        g = self._governance()
        if not g.decides():
            return None
        verdict = self._judged(u, g, fresh=True)
        if verdict.later and not verdict.blocked:  # there is no later any more
            verdict.blocked, verdict.sure = verdict.later[0], False
        return verdict.why() or verdict.problem

    # checks of the company's own

    def _message(self, event, ids):
        def plain(f):
            return {k: None if isinstance(v, rules._Unsure) else [x for x in v if not isinstance(x, rules._Unsure)] if k in ("carries", "outside") else v for k, v in f.items()}
        return {"event": event, "session": self.state["session"], "workspace": self.root, "by": events.current(), "changes": [
            {"n": u["n"], "kind": u["kind"], "title": self._title(u), "status": u["status"], "uses": [self.units[d]["n"] for d in self.deps(u)],
             "parts": [plain(f) for f in self._parts(u)]} for u in sorted((self.units[i] for i in ids), key=lambda u: u["n"])]}

    def _surroundings(self):
        """(environment, folder) for a check that is a command."""
        return hooks.environment(list(self.secrets) + list(self.not_for_others) + (["PGPASSWORD"] if self.database else [])), self.home

    def _checks_before(self, order):
        found = self._governance().hooks.get("before")
        if not found:
            return None
        env, cwd = self._surroundings()
        why = hooks.before(found, self._message("before", order), env, cwd)
        if why:
            events.emit("apply.stopped", session=self.state["session"], reason=why[:300], changes=[self.units[i]["n"] for i in order])
        return why

    def _checks_after(self, applied):
        try:
            found = self._governance().hooks.get("after") if applied else None
        except rules.RuleError as e:
            return [str(e)]
        if not found:
            return []
        env, cwd = self._surroundings()
        out = hooks.after(found, self._message("after", applied), env, cwd)
        for x in out:
            self.log(x)
        return out

    # what a person sees

    def rule_lines(self, ids=None):
        """{number: [what the rules say about a waiting change]}"""
        out = {}
        try:
            g = self._governance()
        except rules.RuleError as e:
            return {u["n"]: ["Nothing can be applied until this is fixed: %s" % e] for u in self.units.values() if u["status"] in PENDING}
        now = time.time()
        for u in self.units.values() if g.decides() else ():
            if u["status"] not in PENDING or ids is not None and u["id"] not in ids:
                continue
            verdict, lines = self._judged(u, g), []
            if verdict.blocked or verdict.problem:
                lines.append(verdict.why() or verdict.problem)
            lines += verdict.notes
            lines += self._asked(u, verdict, g, now)
            lines += ["The rule \"%s\" is asked again when its real values are known" % r.name for r in verdict.later]
            if verdict.allowed:
                rule = verdict.allowed[0]
                lines.append("The rule \"%s\" would allow this, within its limits (%s)" % (rule.name, ", ".join(
                    "%s%s a %s" % (key.split("\n")[1] + " " if key != rule.key("most") else "", "{:,}".format(top), period) for key, top, period in rule.limits())))
            if lines:
                out[u["n"]] = lines
        return out

    def _asked(self, u, verdict, g, now):
        lines = [x[:1].upper() + x[1:] for x in self._lacking(u, [r for r in verdict.asks if r.approvals > 1 or r.approvers], g, now)]
        return lines + ["The rule \"%s\" asks for a person%s" % (r.name, ": " + r.why.rstrip(".") if r.why else "")
                        for r in verdict.asks if not (r.approvals > 1 or r.approvers)]

    def standing_out(self):
        """({number: [what stands out]}, [the changes, kind by kind]) for what is waiting."""
        try:
            g = self._governance()
        except rules.RuleError:
            g = rules.Governance()
        waiting = [u for u in sorted(self.units.values(), key=lambda u: u["n"]) if u["status"] in PENDING]
        return triage.notes([(u["n"], None, self._parts(u)) for u in waiting], g.all())

    def advise(self):
        """Ask the judge, if there is one. Its opinion is shown, and decides nothing."""
        g = self._governance()
        if not g.judge:
            return {"problem": "no judge is set up"}
        if not plans.includes(self.tier(), "advice"):
            return {"problem": plans.missing("advice", self.on_github)}
        with self.lock:
            ids = [i for i, u in self.units.items() if u["status"] in PENDING]
            message = self._message("advise", ids)
            noted, message["kinds"] = self.standing_out()
            for c in message["changes"]:
                c["stands_out"] = noted.get(c["n"], [])
            versions = {self.units[i]["n"]: self.version(self.units[i]) for i in ids}
            self._explain(message)
        env, cwd = self._surroundings()
        found = hooks.advise(g.judge, message, env, cwd)  # without the lock: the agent can go on meanwhile
        ruled = self.rule_lines()
        for n, x in found.get("changes", {}).items():
            if x["say"] == "fine" and (noted.get(n) or any("would allow" not in line for line in ruled.get(n, []))):
                x["say"] = "look"  # it can add a worry, and never take one away
        found["for"] = versions
        self.advice = found
        events.emit("advice.given", session=self.state["session"], summary=found.get("summary") or found.get("problem"))
        return found

    def _explain(self, message):
        """What the judge needs besides the changes: what has happened already, and the values that go with a statement."""
        done = [i for i, u in sorted(self.units.items(), key=lambda x: x[1]["n"]) if u["status"] in (APPLIED, SKIPPED)][-50:]
        message["already_happened"] = self._message("advise", done)["changes"]
        by_n = {u["n"]: u for u in self.units.values()}
        for c in message["already_happened"]:
            u = by_n[c["n"]]
            if u.get("undone"):
                c["status"] = "undone"
            if u.get("by_rule"):
                c["allowed_by"] = u["by_rule"]
        for c in message["changes"] + message["already_happened"]:
            if c["kind"] == "db":
                p = by_n[c["n"]]["payload"]
                for part, s in zip(c["parts"], (s for s in p["statements"] if s["kind"] == "write")):
                    part["params"] = substitute(s.get("params"), self.resolver())[0]

    def _has_judge(self):
        try:
            return bool(self._governance().judge)
        except rules.RuleError:
            return False

    def advice_now(self):
        """The opinion, for the changes that are still as the judge saw them."""
        if not self.advice:
            return None
        now = {u["n"]: self.version(u) for u in self.units.values()}
        return dict(self.advice, changes={n: x for n, x in (self.advice.get("changes") or {}).items() if now.get(n) == self.advice["for"].get(n)})
