"""Tool schemas that accept placeholders, and checking the real values against the tool's own schema.

A tool that wants an integer would refuse `rh-k3j9xq2a.number`, and so would a client or model that follows the
schema strictly. So the schemas Rehearse shows for other servers' tools are relaxed: wherever a placeholder string
would be refused (a number, a true/false, an enum, a format, a pattern), a placeholder is also allowed. The tool's
own schema is kept, and the real values are checked against it before the tool is called.
"""
from __future__ import annotations

import re

PLACEHOLDER_PATTERN = r"^rh-[a-z2-7]{8}(\.[A-Za-z0-9_\-]+)*$"
PLACEHOLDER = {"type": "string", "pattern": PLACEHOLDER_PATTERN,
               "description": "A Rehearse placeholder (rh-xxxxxxxx or rh-xxxxxxxx.field) for a result that does not "
                              "exist yet; the real value is filled in before the call is made."}
SCALARS = ("integer", "number", "boolean", "null")
STRING_LIMITS = ("enum", "const", "format", "pattern", "minLength", "maxLength")
KEEP_OUTSIDE = ("title", "description", "default", "examples")
_TOKEN = re.compile(r"rh-[a-z2-7]{8}(?:\.[A-Za-z0-9_\-]+)*")


def _types(schema):
    t = schema.get("type")
    return t if isinstance(t, list) else [t] if t else []


def relax(schema):
    """The same schema, except that anywhere a placeholder string would be refused, one is also allowed."""
    if not isinstance(schema, dict):
        return schema
    s = dict(schema)
    for key in ("properties", "patternProperties", "$defs", "definitions"):
        if isinstance(s.get(key), dict):
            s[key] = {k: relax(v) for k, v in s[key].items()}
    for key in ("items", "additionalProperties"):
        if isinstance(s.get(key), dict):
            s[key] = relax(s[key])
    if isinstance(s.get("items"), list):
        s["items"] = [relax(v) for v in s["items"]]
    if isinstance(s.get("prefixItems"), list):
        s["prefixItems"] = [relax(v) for v in s["prefixItems"]]
    if isinstance(s.get("oneOf"), list):  # a placeholder may fit several branches, so "exactly one" can't hold
        s["anyOf"] = [relax(v) for v in s.pop("oneOf")]
    for key in ("anyOf", "allOf"):
        if isinstance(s.get(key), list):
            s[key] = [relax(v) for v in s[key]]
    if "$ref" in s or "allOf" in s:
        return s
    types = _types(s)
    scalar = any(t in SCALARS for t in types) and "string" not in types
    limited = ("string" in types or not types) and any(k in s for k in STRING_LIMITS)
    if not (scalar or limited):
        return s
    outside = {k: s.pop(k) for k in KEEP_OUTSIDE if k in s}
    return dict(outside, anyOf=[s, PLACEHOLDER])


def _resolve(schema, root):
    ref = schema.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return schema
    node = root
    for part in ref[2:].split("/"):
        if not isinstance(node, dict) or part not in node:
            return {}
        node = node[part]
    return node if isinstance(node, dict) else {}


def _type_ok(value, t):
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool) or (
            isinstance(value, float) and value.is_integer())
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if t == "string":
        return isinstance(value, str)
    if t == "boolean":
        return isinstance(value, bool)
    if t == "null":
        return value is None
    if t == "object":
        return isinstance(value, dict)
    if t == "array":
        return isinstance(value, list)
    return True


def _name(value):
    for t in ("boolean", "integer", "number", "string", "null", "object", "array"):
        if _type_ok(value, t):
            return t
    return type(value).__name__


FORMATS = {
    "email": re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$"),
    "uuid": re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"),
    "date": re.compile(r"^\d{4}-\d{2}-\d{2}$"),
    "date-time": re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}"),
    "uri": re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:"),
}


def validate(value, schema, root=None, path="", wildcard=False, out=None):
    """Problems with value under schema, as (kind, message) pairs. kind is "type" or "required" for clear mismatches,
    "limit" for everything else. With wildcard=True, text holding a placeholder fits anything."""
    if out is None:
        out = []
    if not isinstance(schema, dict) or len(out) >= 8:
        return out
    root = root if root is not None else schema
    schema = _resolve(schema, root)
    where = path or "the arguments"
    if wildcard and isinstance(value, str) and _TOKEN.search(value):
        return out
    for key in ("anyOf", "oneOf"):
        if isinstance(schema.get(key), list) and schema[key]:
            fits = [not validate(value, sub, root, path, wildcard) for sub in schema[key]]
            if not any(fits):
                first = validate(value, schema[key][0], root, path, wildcard)
                out.append((first[0][0] if first else "limit", "%s fits none of the allowed forms" % where))
            return out
    for sub in schema.get("allOf") or []:
        validate(value, sub, root, path, wildcard, out)
    types = _types(schema)
    if types and not any(_type_ok(value, t) for t in types):
        out.append(("type", "%s must be %s, not %s" % (where, " or ".join(types), _name(value))))
        return out
    if "enum" in schema and value not in schema["enum"]:
        out.append(("limit", "%s must be one of %s" % (where, ", ".join(map(repr, schema["enum"][:10])))))
    if "const" in schema and value != schema["const"]:
        out.append(("limit", "%s must be %r" % (where, schema["const"])))
    if isinstance(value, str):
        if "pattern" in schema:
            try:
                if not re.search(schema["pattern"], value):
                    out.append(("limit", "%s does not match the pattern %s" % (where, schema["pattern"])))
            except re.error:
                pass
        fmt = FORMATS.get(schema.get("format"))
        if fmt is not None and not fmt.search(value):
            out.append(("limit", "%s is not a valid %s" % (where, schema["format"])))
        if "minLength" in schema and len(value) < schema["minLength"]:
            out.append(("limit", "%s is shorter than %d characters" % (where, schema["minLength"])))
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            out.append(("limit", "%s is longer than %d characters" % (where, schema["maxLength"])))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        for key, bad in (("minimum", lambda v, m: v < m), ("maximum", lambda v, m: v > m),
                         ("exclusiveMinimum", lambda v, m: v <= m), ("exclusiveMaximum", lambda v, m: v >= m)):
            if isinstance(schema.get(key), (int, float)) and bad(value, schema[key]):
                out.append(("limit", "%s is out of range (%s %s)" % (where, key, schema[key])))
    if isinstance(value, dict):
        props = schema.get("properties") or {}
        for req in schema.get("required") or []:
            if req not in value:
                out.append(("required", "%s needs %s" % (where, req)))
        for k, v in value.items():
            sub = path + "." + k if path else k
            if k in props:
                validate(v, props[k], root, sub, wildcard, out)
            elif schema.get("additionalProperties") is False:
                out.append(("limit", "%s is not an allowed field" % sub))
            elif isinstance(schema.get("additionalProperties"), dict):
                validate(v, schema["additionalProperties"], root, sub, wildcard, out)
    if isinstance(value, list):
        items = schema.get("items")
        if isinstance(items, dict):
            for i, v in enumerate(value[:200]):
                validate(v, items, root, "%s[%d]" % (path, i), wildcard, out)
        if "minItems" in schema and len(value) < schema["minItems"]:
            out.append(("limit", "%s needs at least %d items" % (where, schema["minItems"])))
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            out.append(("limit", "%s allows at most %d items" % (where, schema["maxItems"])))
    return out
