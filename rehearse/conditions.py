"""Conditions on earlier results, so an agent can branch without waiting.

An agent can't see a real result during the rehearsal, but it can say what should happen in each case:
`send_email(..., when="rh-k3j9xq2a.total > 100")`. When the change's turn comes, its condition is checked with the
real values: if it holds, the change happens; if not, it is skipped, and so is anything that uses its result.

Conditions are a tiny, safe language: placeholders, numbers, text in quotes, true, false and null; comparisons
(== != < <= > >=, in, not in); and, or, not; + - * / %; and the few functions below. Nothing else runs.

"else #3" stands for "change #3's condition doesn't hold", so branches don't have to repeat each other: `else #3, #4`,
or `else #3 and rh-k3j9xq2a.total > 50`.
"""
from __future__ import annotations

import ast
import datetime
import fnmatch
import operator
import re
import time

from .core import TOKEN_RE

NAMES = {"true": True, "false": False, "null": None, "True": True, "False": False, "None": None}
ALLOWED = (ast.Expression, ast.Call, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.USub, ast.UAdd, ast.Compare,
           ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn, ast.Name, ast.Load,
           ast.Constant, ast.List, ast.Tuple, ast.BinOp, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod)
ARITH = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
         ast.Mod: operator.mod}
ORDER = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}


class ConditionError(ValueError):
    pass


def _days_since(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):  # seconds since 1970, or milliseconds
        return (time.time() - (v / 1000 if v > 1e11 else v)) / 86400
    try:
        when = datetime.datetime.fromisoformat(re.sub(r"(\.\d+)?Z$", "+00:00", str(v).strip()))
    except ValueError:
        raise ConditionError("%r is not a date" % (v,))
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return (time.time() - when.timestamp()) / 86400


def _contains(v, part):
    return part in v if isinstance(v, (list, dict)) else str(part) in str(v) if v is not None else False


# name: (how many values it takes, what it does, how to write it)
FUNCTIONS = {
    "exists": (1, lambda v: v is not None, "exists(rh-x.url)"),
    "empty": (1, lambda v: v is None or v in ("", [], {}), "empty(rh-x.items)"),
    "len": (1, lambda v: 0 if v is None else len(v) if isinstance(v, (str, list, dict)) else len(str(v)), "len(rh-x.items) > 3"),
    "lower": (1, lambda v: None if v is None else str(v).lower(), 'lower(rh-x.status) == "paid"'),
    "contains": (2, _contains, 'contains(rh-x.tags, "vip")'),
    "starts": (2, lambda v, p: v is not None and str(v).startswith(str(p)), 'starts(rh-x.name, "Test")'),
    "ends": (2, lambda v, p: v is not None and str(v).endswith(str(p)), 'ends(rh-x.email, "@example.com")'),
    "matches": (2, lambda v, p: v is not None and fnmatch.fnmatchcase(str(v), str(p)), 'matches(rh-x.id, "INV-*")'),
    "days_since": (1, lambda v: _days_since(v), "days_since(rh-x.created) < 30"),
}
ELSE_RE = re.compile(r"\s*(?:else|otherwise)\s+(#?\d+(?:\s*(?:,|and)\s*#?\d+)*)\s*(?:and\s+(.+))?\Z", re.I | re.S)


def otherwise(expr, condition_of):
    """"else #3 and rh-x.total > 50" written out with the conditions of the changes it names. Returns (the whole
    condition, the changes it names); any other condition comes back as it is."""
    m = ELSE_RE.match(expr) if isinstance(expr, str) else None
    if not m:
        return expr, []
    numbers = [int(x) for x in re.findall(r"\d+", m.group(1))]
    parts = ["not (%s)" % condition_of(n) for n in numbers] + (["(%s)" % m.group(2).strip()] if m.group(2) else [])
    return " and ".join(parts), numbers


def parse(expr, longest=4000):
    """Check a condition. Returns (tree, {variable: placeholder})."""
    if not isinstance(expr, str) or not expr.strip():
        raise ConditionError("a condition is text such as: rh-k3j9xq2a.total > 100")
    if len(expr) > longest:
        raise ConditionError("a condition can be at most %d characters" % longest)
    refs, names = {}, {}

    def name_for(m):
        ref = m.group(0)
        if ref not in names:
            names[ref] = "_r%d" % len(names)
            refs[names[ref]] = ref
        return names[ref]

    src = TOKEN_RE.sub(name_for, expr)
    src = src.replace("&&", " and ").replace("||", " or ").replace("===", "==").replace("!==", "!=")
    try:
        tree = ast.parse(src.strip(), mode="eval")
    except SyntaxError:
        raise ConditionError("this condition can't be read: %s" % expr)
    called = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = node.func.id if isinstance(node.func, ast.Name) else None
            if name not in FUNCTIONS:
                raise ConditionError("conditions can only use these functions: %s" % "; ".join(
                    f[2] for f in FUNCTIONS.values()))
            if node.keywords or len(node.args) != FUNCTIONS[name][0]:
                raise ConditionError("%s is written like this: %s" % (name, FUNCTIONS[name][2]))
            called.add(id(node.func))
    for node in ast.walk(tree):
        if not isinstance(node, ALLOWED):
            raise ConditionError("conditions can't use %s; use placeholders, numbers, text in quotes, comparisons, "
                                 "and, or and not" % type(node).__name__)
        if isinstance(node, ast.Name) and node.id not in refs and node.id not in NAMES and id(node) not in called:
            raise ConditionError("%s is not a placeholder; put text in quotes" % node.id)
        if isinstance(node, ast.Constant) and not isinstance(node.value, (str, int, float, bool, type(None))):
            raise ConditionError("conditions can only hold text, numbers, true, false and null")
    if not refs:
        raise ConditionError("a condition must use at least one placeholder")
    return tree, refs


def _num(v):
    if isinstance(v, str):
        try:
            return float(v) if any(c in v for c in ".eE") else int(v)
        except ValueError:
            return v
    return v


def _truth(v):
    return bool(v)


def _compare(op, a, b):
    if isinstance(op, (ast.In, ast.NotIn)):
        try:
            found = a in b if isinstance(b, (list, tuple, str, dict)) else False
        except TypeError:
            found = False
        return found if isinstance(op, ast.In) else not found
    if isinstance(a, (int, float)) and not isinstance(a, bool) or isinstance(b, (int, float)) and not isinstance(b, bool):
        a, b = _num(a), _num(b)
    if isinstance(op, ast.Eq):
        return a == b
    if isinstance(op, ast.NotEq):
        return a != b
    try:
        return ORDER[type(op)](a, b)
    except TypeError:  # comparing a missing value or text with a number is simply false
        return False


def _eval(node, values):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return values[node.id] if node.id in values else NAMES[node.id]
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_eval(e, values) for e in node.elts]
    if isinstance(node, ast.Call):
        return FUNCTIONS[node.func.id][1](*[_eval(a, values) for a in node.args])
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            return all(_truth(_eval(v, values)) for v in node.values)
        return any(_truth(_eval(v, values)) for v in node.values)
    if isinstance(node, ast.UnaryOp):
        v = _eval(node.operand, values)
        if isinstance(node.op, ast.Not):
            return not _truth(v)
        v = _num(v)
        return -v if isinstance(node.op, ast.USub) else +v
    if isinstance(node, ast.BinOp):
        a, b = _num(_eval(node.left, values)), _num(_eval(node.right, values))
        if not (all(isinstance(x, (int, float)) for x in (a, b)) or (
                isinstance(node.op, ast.Add) and all(isinstance(x, str) for x in (a, b)))):
            raise TypeError("sums need numbers")  # and "a" * 1000000000 must not fill the memory
        return ARITH[type(node.op)](a, b)
    if isinstance(node, ast.Compare):
        left = _eval(node.left, values)
        for op, comp in zip(node.ops, node.comparators):
            right = _eval(comp, values)
            if not _compare(op, left, right):
                return False
            left = right
        return True
    raise ConditionError("conditions can't use %s" % type(node).__name__)


def evaluate(expr, resolve):
    """Check a condition with real values. Returns (holds, {placeholder: value used}). A placeholder whose field the
    real result lacks counts as null."""
    tree, refs = parse(expr)
    values, used = {}, {}
    for var, ref in refs.items():
        ok, v = resolve(ref)
        values[var] = v if ok else None
        used[ref] = values[var]
    try:
        return _truth(_eval(tree.body, values)), used
    except (TypeError, ZeroDivisionError, ValueError, OverflowError) as e:
        raise ConditionError("the condition %s could not be checked with the real values (%s)" % (expr, e))
