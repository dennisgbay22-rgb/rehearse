"""Where the rules meet a rehearsal: what they stop, what they let happen by itself, and whose approval is missing."""
from __future__ import annotations

import time

from . import budgets, events, hooks, plans, rules, triage
from .core import APPLIED, APPLYING, PENDING, SKIPPED, STAGED, UNKNOWN, ToolError, fill_email, fill_request, fill_sql, substitute


def _names(ns):
    return ", ".join("#%d" % n for n in ns)


class Governing:
    """The rules' side of a Session (session.py). Without rules it does nothing."""

    advice = None  # the judge's opinion on the changes as they were: {"for": {number: version}, ...}

    def _governance(self):
        """This computer's rules, as they are at this moment. A pull request has its repository's policy instead."""
        return rules.for_computer(self.home)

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
        return rules.facts_of(kind, p, self._agent())

    def _judged(self, u, g):
        return rules.judge(g.all() if self._lets(g) else [r for r in g.all() if r.do != "allow"], self._parts(u))

    def _lets(self, g):
        """Whether anything may happen without a person. A plan that ends takes that away, and never what a rule forbids."""
        return any(r.do == "allow" for r in g.all()) and plans.includes(self.tier(wait=False), "rules")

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

    def _may_read(self, kind, payload):
        """Reads are real at once, so a rule that forbids one is asked first. It has to be sure: a read has few of the fields that
        rules about changes ask for."""
        for r in self._governance().rules:
            if r.do == "block" and r.fits(rules.facts_of(kind, payload, self._agent())[0]) is True:
                events.emit("rule.blocked", session=self.state["session"], rule=r.name, reason="a read")
                raise ToolError("The rule \"%s\" doesn't allow this%s." % (r.name, ": " + r.why.rstrip(".") if r.why else ""))

    def _may_stage_sql(self, sql, rowcount):
        """Asked before a statement joins the staged transaction, so that a forbidden one doesn't spoil the rest of it."""
        facts = rules.facts_of("db", {"database": self.database or self.sqlite, "statements": [
            {"kind": "write", "sql": sql, "rowcount": rowcount}]}, self._agent())
        verdict = rules.judge([r for r in self._governance().rules if r.do == "block"], facts)
        if verdict.blocked and (verdict.sure or rowcount is not None):
            events.emit("rule.blocked", session=self.state["session"], rule=verdict.blocked.name)
            raise ToolError("%s. Nothing was staged." % verdict.why())

    def _touched(self, before):
        return [u for u in sorted(self.units.values(), key=lambda u: u["n"]) if u["status"] == STAGED and u["updated"] != before.get(u["id"])]

    def _staged(self, before, g):
        """The agent has staged something: refuse what a rule forbids, and do at once what one allows. Returns what to tell it."""
        said = []
        for u in self._touched(before) if g.all() else ():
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
        if any(self.units[d]["status"] != APPLIED for d in self.deps(u)) or self.doubts(u):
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
        if not g.all():
            return None
        now, who, wrong, fields = time.time(), events.current() or {}, [], []
        for u in (self.units[i] for i in order):
            verdict = self._judged(u, g)
            if verdict.blocked:
                wrong.append("#%d: %s." % (u["n"], verdict.why()))
                continue
            if by_rule:
                if not verdict.allowed:
                    wrong.append("#%d: no rule allows it any more." % u["n"])
                continue
            named = [r for r in verdict.asks if r.approvals > 1 or r.approvers]
            if named and who.get("via") == "sso":  # nobody else is known for certain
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
        if out and (events.current() or {}).get("via") != "sso" and not said:
            out[-1] += ". That takes people who are signed in, with Rehearse Enterprise, or a pull request on GitHub"
        return out

    def _at_its_turn(self, u):
        """The last look, with every real value in: why this may not be sent after all, or None."""
        g = self._governance()
        if not g.all():
            return None
        verdict = self._judged(u, g)
        if verdict.later and not verdict.blocked:  # there is no later any more
            verdict.blocked, verdict.sure = verdict.later[0], False
        return verdict.why()

    # checks of the company's own

    def _message(self, event, ids):
        def plain(f):
            return {k: None if isinstance(v, rules._Unsure) else v for k, v in f.items()}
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
        for u in self.units.values() if g.all() else ():
            if u["status"] not in PENDING or ids is not None and u["id"] not in ids:
                continue
            verdict, lines = self._judged(u, g), []
            if verdict.blocked:
                lines.append(verdict.why())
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
