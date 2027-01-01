"""What stands out in a long list of changes, and what is all alike, so that a person looks where it matters.

This is arithmetic, not AI: the same list always gives the same notes. They change nothing about who must approve.
"""
from __future__ import annotations

import ast
import json
import re
import statistics

from .rules import _number, _open, _plain

ENOUGH = 5  # this many alike before one can stand out
ABOUT = re.compile(r"(charge|customer|account|payment|order|invoice|user|recipient|iban|email|number)(id)?$")


def _shape(f):
    """What makes two changes of one kind: the same address but for its numbers and ids, the same tool, the same table."""
    if f["kind"] == "web":
        path = f["path"] if isinstance(f["path"], str) else "?"
        path = "/".join("…" if re.search(r"\d", p) and len(p) > 2 or p.isdigit() else p for p in path.split("/"))
        return "%s %s%s" % (f["method"], f["host"], path)
    if f["kind"] == "tools":
        return "%s on %s" % (f["tool"], f["server"])
    if f["kind"] == "sql":
        return "%s %s" % (", ".join(f["verbs"]) if not _open(f["verbs"]) else "SQL", ", ".join(f["tables"][:3]) if not _open(f["tables"]) else "")
    return {"email": "emails", "files": "files"}[f["kind"]]


def _numbers(f):
    args = f.get("args")
    if not isinstance(args, dict):
        return {}
    found = {k: _number(v) for k, v in args.items() if re.search(r"amount|total|price|quantity|sum|value|credit|limit", str(k), re.I)}
    return {k: v for k, v in found.items() if not _open(v)}


def _show(v):
    return "{:,}".format(v)


def _edges(rules):
    """The amounts at which a rule starts to ask or stops allowing: [(field, limit, rule's name)]."""
    out = []
    for rule in rules:
        for node in ast.walk(rule.when) if rule.when is not None and rule.do != "block" else ():
            if isinstance(node, ast.Compare):
                sides = [node.left] + node.comparators
                for a, op, b in zip(sides, node.ops, sides[1:]):
                    if isinstance(a, ast.Attribute) and isinstance(b, ast.Constant) and type(b.value) in (int, float) and b.value > 0 and \
                            isinstance(op, (ast.Lt, ast.LtE) if rule.do == "allow" else (ast.Gt, ast.GtE)):
                        out.append((a.attr, b.value, rule.name))
    return out


def notes(units, rules=()):
    """({change number: [what stands out]}, [a line for each kind of change]). units: [(number, version, [facts])]."""
    out, groups, same, edges = {}, {}, {}, _edges(rules)

    def note(n, text):
        if text not in out.setdefault(n, []):
            out[n].append(text)
    for n, _, parts in units:
        for f in parts:
            groups.setdefault(_shape(f), []).append((n, f))
        if parts and parts[0]["kind"] != "files":
            what = json.dumps([{k: v for k, v in f.items() if k not in ("carries", "outside")} for f in parts], sort_keys=True, default=str)
            if what in same:
                note(n, "it is the same as #%d" % same[what])
            same.setdefault(what, n)
    lines = []
    for shape, members in groups.items():
        fields = {}
        for n, f in members:
            for k, v in _numbers(f).items():
                fields.setdefault(k, []).append((n, v))
        said = []
        for k, found in fields.items():
            values = [v for _, v in found]
            said.append("%s %s, %s together" % (k, _show(values[0]) if min(values) == max(values) else "%s to %s" % (
                _show(min(values)), _show(max(values))), _show(sum(values))) if len(values) > 1 else "%s %s" % (k, _show(values[0])))
            if len(values) > ENOUGH:
                usual = statistics.median(values)
                for n, v in found:
                    if usual > 0 and v > 5 * usual:
                        note(n, "its %s is %s, where the others like it have about %s" % (k, _show(v), _show(usual)))
            for field, limit, rule in edges:
                near = [n for n, v in found if limit * 0.9 <= v <= limit]
                if field == k and len(near) > 2:
                    for n in near:
                        note(n, "%d changes have a %s just under the %s at which the rule \"%s\" changes its answer" % (len(near), k, _show(limit), rule))
        about = {}
        for n, f in members:
            for k, v in f["args"].items() if isinstance(f.get("args"), dict) else ():
                if isinstance(v, (str, int)) and not isinstance(v, bool) and v != "" and ABOUT.search(_plain(k)):
                    about.setdefault((k, str(v)), []).append(n)
        for (k, v), ns in about.items():
            if len(ns) > 2:
                for n in ns:
                    note(n, "%d changes of this kind are about the same %s (%s)" % (len(ns), k, v[:60]))
        if members[0][1]["kind"] == "email":
            domains = {}
            for n, f in members:
                for d in set(f["domains"]) if not _open(f["domains"]) else ():
                    domains.setdefault(d, []).append(n)
            if len(members) > ENOUGH and any(len(ns) > len(members) * 0.7 for ns in domains.values()):
                for d, ns in domains.items():
                    if len(ns) == 1:
                        note(ns[0], "it is the only email to %s" % d)
        for n, f in members if members[0][1]["kind"] == "sql" else ():
            if not _open(f["verbs"]) and {"drop", "truncate"} & set(f["verbs"]):
                note(n, "it drops or empties %s" % (", ".join(f["tables"]) if not _open(f["tables"]) else "something"))
            elif f["whole_table"]:
                note(n, "a statement in it changes a whole table%s, with no WHERE" % (" (%s)" % ", ".join(f["tables"]) if not _open(f["tables"]) else ""))
            elif not _open(f["rows"]) and f["rows"] >= 100:
                note(n, "a statement in it changes %s rows" % _show(f["rows"]))
        lines.append((len(members), "%d × %s%s" % (len(members), shape, " (%s)" % "; ".join(said[:2]) if said else "")))
    return out, [x for _, x in sorted(lines, key=lambda x: -x[0])]
