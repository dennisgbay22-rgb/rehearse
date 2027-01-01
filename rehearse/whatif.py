"""What if: pretend results for changes that haven't happened, and what everything after them would then do.

Nothing happens. The waiting changes are walked in the order they would be applied, with the pretend results in place
of the real ones: which conditions hold, what is skipped, what would be sent, and what still depends on something
nobody has said yet.
"""
from __future__ import annotations

import difflib
import json

from .conditions import ConditionError, evaluate, parse
from .core import APPLIED, MASK, PENDING, SECRET_HEADERS, SECRET_RE, fill_email, fill_request, fill_sql, lookup, refs_in, \
    split_ref, substitute
from .schema import validate


def typed(text):
    """What someone typed for a field: 50 is a number, true is true, "50" in quotes is text, anything else is text."""
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return text


class WhatIf:
    def fields_used(self):
        """For each waiting change: the fields of its result that later waiting changes use, and who uses them."""
        out = {}
        waiting = [u for u in self.units.values() if u["status"] in PENDING]
        for u in sorted(waiting, key=lambda x: x["n"]):
            when = set(refs_in((u["payload"] or {}).get("when") or ""))
            for ref in self._refs_of(u):
                base, path = split_ref(ref)
                source = self.units.get(self.state["tokens"].get(base) or "")
                if source is None or source["status"] not in PENDING or source is u:
                    continue
                f = out.setdefault(source["id"], {}).setdefault(self._field(source, ref), {"by": [], "decides": False})
                f["by"] += [u["n"]] if u["n"] not in f["by"] else []
                f["decides"] = f["decides"] or ref in when
        return {uid: [dict(v, field=k) for k, v in sorted(fields.items(), key=lambda x: (not x[1]["decides"], x[0]))]
                for uid, fields in out.items()}

    def _refs_of(self, u):
        """Every placeholder a change uses, with its field."""
        return set(refs_in(self._content(u)))

    @staticmethod
    def _field(source, ref):
        """What to call this field of a change's result: its name, or the whole placeholder when the change has several
        results (each RETURNING of a database change has its own)."""
        base, path = split_ref(ref)
        return ".".join(path) if base == source["token"] else ref

    def _content(self, u):
        p = u["payload"]
        if u["kind"] == "file":
            return self.store.blob(p["final_blob"]) if p.get("final_blob") and not p.get("raw") else ""
        if u["kind"] == "db":
            return [[s["sql"], s.get("params")] for s in p["statements"]]
        return p

    def whatif(self, assumed):
        """assumed: {change number: {field: value}}; a field may be dotted, "" is the main ID, _status the HTTP status.
        Returns [{"n", "would": happen, skip, fail, depends or stop, "why", "sent", "unknown"}] in order."""
        with self.lock:
            by_n = {u["n"]: u for u in self.units.values()}
            given = {}
            for n, fields in (assumed or {}).items():
                u = by_n.get(int(str(n).lstrip("#"))) if str(n).lstrip("#").isdigit() else None
                if u is None or not isinstance(fields, dict):
                    raise ValueError("give pretend results by change number, such as {\"1\": {\"total\": 50}}")
                given[u["id"]] = fields
            order, _ = self.plan([i for i, u in self.units.items() if u["status"] in PENDING])
            out, skipped, stopped = [], set(), None
            for uid in order:
                u = self.units[uid]
                item = self._pretend(u, given, skipped, stopped)
                if item["would"] == "skip":
                    skipped.add(uid)
                elif item["would"] == "fail":
                    stopped = u["n"]
                out.append(dict(item, id=uid, n=u["n"], title=self._title(u)))
            return out

    def _pretend(self, u, given, skipped, stopped):
        if stopped is not None:
            return {"would": "stop", "why": "everything stops at #%d" % stopped}
        used = [self.units[d]["n"] for d in self.deps(u) if d in skipped]
        if used:
            return {"would": "skip", "why": "it uses the result of %s, which would be skipped" % ", ".join(
                "#%d" % n for n in used)}
        undone = ["#%d" % self.units[d]["n"] for d in self.deps(u) if self.units[d].get("undone")]
        if undone:
            return {"would": "skip", "why": "it uses the result of %s, which was undone" % ", ".join(undone)}

        def resolve(ref):
            base, path = split_ref(ref)
            source = self.units.get(self.state["tokens"].get(base) or "")
            if source is None:
                return False, None
            if source["status"] == APPLIED:
                return self.lookup_unit(source, path, base)
            fields = given.get(source["id"]) or {}
            key = self._field(source, ref)
            return (True, fields[key]) if key in fields else lookup(fields, path)

        out = {"would": "happen"}
        when = (u["payload"] or {}).get("when")
        if when:
            unknown = [r for r in parse(when)[1].values() if not resolve(r)[0]]
            if unknown:
                out = {"would": "depends", "why": "it depends on %s" % self._named(unknown)}
            else:
                try:
                    holds, values = evaluate(when, resolve)
                except ConditionError as e:
                    return {"would": "fail", "why": str(e)}
                said = ", ".join("%s is %s" % (self._named([r]), json.dumps(v, ensure_ascii=False, default=str))
                                 for r, v in values.items())
                out = {"would": "happen" if holds else "skip", "why": "%s, so its condition %s" % (
                    said, "holds" if holds else "doesn't hold")}
                if not holds:
                    return out
        out["sent"], missing, problems = self._as_sent(u, resolve)
        if missing:
            out["unknown"] = [self._named([r]) for r in missing]
        if problems:
            return dict(out, would="fail", why="; ".join(problems))
        status = (given.get(u["id"]) or {}).get("_status")
        if out["would"] == "happen" and isinstance(status, int) and status >= 400 and status not in (
                u["payload"].get("accept_status") or []):
            return dict(out, would="fail", why="HTTP %d doesn't count as done for this request" % status)
        return out

    def _named(self, refs):
        """Placeholders the way a person reads them: "#1's total"."""
        out = []
        for r in refs:
            source = self.units[self.state["tokens"][split_ref(r)[0]]]
            field = self._field(source, r)
            out.append("#%d's %s" % (source["n"], {"": "ID", "_status": "HTTP status"}.get(field, field)))
        return ", ".join(dict.fromkeys(out))

    def _as_sent(self, u, resolve):
        """(what would be sent with these values in, placeholders still unknown, problems with it)."""
        kind, p = u["kind"], u["payload"]
        if kind == "web":
            req, missing = fill_request({k: p.get(k) for k in ("method", "url", "headers", "body")}, resolve)
            req["headers"] = {k: MASK if k.lower() in SECRET_HEADERS and not SECRET_RE.search(str(v)) else v
                              for k, v in req["headers"].items()}
            return req, missing, []
        if kind == "email":
            msg, missing = fill_email({k: v for k, v in p.items() if not k.startswith("when")}, resolve)
            return msg, missing, []
        if kind == "tool":
            args, missing = substitute(p["args"], resolve)
            entry = next((t for t in self.upstream_tools.values()
                          if t["server"] == p["server"] and t["upstream_name"] == p["tool"]), None)
            wrong = [m for k, m in validate(args, entry["schema"], wildcard=True) if k != "limit"] if entry else []
            return {"tool": p["tool"], "args": args}, missing, ["%s wouldn't accept it: %s" % (p["tool"], m) for m in wrong]
        if kind == "db":
            try:
                filled = [fill_sql(s, resolve, getattr(self.db_backend, "postgres", False)) for s in p["statements"]]
            except ValueError as e:
                return {"statements": [{"sql": s["sql"], "params": s.get("params")} for s in p["statements"]]}, [], [str(e)]
            return {"statements": [{"sql": sql, "params": params} for sql, params, _ in filled]}, sorted(
                {r for _, _, m in filled for r in m}), []
        if p.get("raw"):
            return {"path": p["path"], "diff": "".join(p.get("hunks") or [p["now"] + "\n"])}, [], []
        before = self.store.blob(p["base_blob"]) if p.get("base_blob") else ""
        after, missing = substitute(self.store.blob(p["final_blob"]) if p.get("final_blob") else "", self.in_files(resolve))
        diff = list(difflib.unified_diff(before.splitlines(True), after.splitlines(True), "a/" + p["path"], "b/" + p["path"]))
        return {"path": p["path"], "diff": "".join(x if x.endswith("\n") else x + "\n" for x in diff[:400])}, missing, []


WOULD = {"happen": "would happen", "skip": "would be skipped", "fail": "would fail, and everything after it would wait",
         "stop": "would not be reached", "depends": "can't be said yet"}


def lines(outcome):
    """The outcome in plain text, for the agent and for a pull request comment."""
    out = []
    for i in outcome:
        text = "#%d %s: %s" % (i["n"], i["title"], WOULD[i["would"]])
        if i.get("why"):
            text += " (%s)" % i["why"]
        if i.get("unknown") and i["would"] == "happen":
            text += ". Not known yet: %s" % ", ".join(i["unknown"])
        out.append(text + ".")
    return out
