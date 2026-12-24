"""Checks web requests against a service's own published description (OpenAPI 3), while it is still a rehearsal.

An address that doesn't exist, a missing field, or text where a number belongs would otherwise only show up after
approval, perhaps with half the changes done. The description also says which fields an answer has, so a placeholder
for a field that doesn't exist is caught too. Give the files with `rehearse serve --api FILE`; most services publish one.
"""
from __future__ import annotations

import difflib
import json
import re
import urllib.parse

from .core import refs_in
from .schema import follow, shape, validate

FORM = "application/x-www-form-urlencoded"
MANY_PARTS = ("path", "filepath", "file_path", "key", "proxy+")  # parameters that may hold slashes, as file paths do
VERBS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")


class Description:
    def __init__(self, spec, base=None):
        self.spec = spec
        servers = [base] if base else [self._filled(s) for s in spec.get("servers") or [] if isinstance(s, dict)]
        self.bases = [(u.netloc.lower(), u.path.rstrip("/")) for u in map(urllib.parse.urlsplit, servers) if u.netloc]
        self.paths = sorted(((len(re.findall(r"\{", p)), p, self._pattern(p, item), item)
                             for p, item in (spec.get("paths") or {}).items() if isinstance(item, dict)), key=lambda x: x[:2])

    @staticmethod
    def _filled(server):
        variables = server.get("variables") or {}
        return re.sub(r"\{([^}]+)\}", lambda m: str((variables.get(m.group(1)) or {}).get("default", "")), server.get("url") or "")

    def _pattern(self, path, item):
        params = [follow(p, self.spec) for op in [item] + [item[v] for v in VERBS if isinstance(item.get(v), dict)]
                  for p in op.get("parameters") or []]
        many = {p.get("name") for p in params if p.get("x-multi-segment")} | set(MANY_PARTS)
        return re.compile("".join(re.escape(part) if not part.startswith("{") else "(.+?)" if part[1:-1] in many else "([^/]+)"
                                  for part in re.split(r"(\{[^}]+\})", path)) + r"/?\Z")

    def path_in(self, url):
        """The part of the URL the description's paths start from, or None if the URL is another service's."""
        return next((url.path[len(path):] or "/" for host, path in sorted(self.bases, key=lambda b: -len(b[1]))
                     if host == url.netloc.lower() and (url.path + "/").startswith(path + "/")), None)

    def check(self, req, path):
        """(what is certainly wrong, what may be refused, the shape of the answer or None)."""
        url = urllib.parse.urlsplit(req["url"])
        fits = [(p, m, item) for _, p, pattern, item in self.paths for m in [pattern.match(path)] if m]
        if not fits:
            known = [p for _, p, _, item in self.paths if req["method"].lower() in item]
            near = difflib.get_close_matches(path, known, 3, 0.5)
            return ["%s has no %s%s" % (url.netloc, path, ". Close to it: %s" % ", ".join(near) if near else "")], [], None
        template, m, item = next((f for f in fits if req["method"].lower() in f[2]), fits[0])
        op = item.get(req["method"].lower())
        if not isinstance(op, dict):
            return ["%s doesn't take %s on %s, only %s" % (url.netloc, req["method"], template, ", ".join(
                v.upper() for v in VERBS if v in item) or "nothing")], [], None
        wrong, maybe = [], []
        query = dict(urllib.parse.parse_qsl(url.query, keep_blank_values=True))
        given = {"path": dict(zip(re.findall(r"\{([^}]+)\}", template), map(urllib.parse.unquote, m.groups()))), "query": query,
                 "header": {k.lower(): v for k, v in (req.get("headers") or {}).items()}}
        for p in [follow(p, self.spec) for p in (op.get("parameters") or []) + (item.get("parameters") or [])]:
            where, name = p.get("in"), str(p.get("name"))
            if where not in given or where == "header" and name.lower() in ("authorization", "accept", "content-type"):
                continue
            value = given[where].get(name.lower() if where == "header" else name)
            if value is None:
                if p.get("required") and not any(k.startswith(name + "[") for k in query):
                    wrong.append("it needs %s in the %s" % (name, {"query": "address, after the ?", "header": "headers"}.get(where, where)))
            else:
                self._check_text(name, value, p.get("schema"), wrong, maybe)
        self._check_body(req, op, wrong, maybe)
        answers = op.get("responses") or {}
        good = next((follow(answers[k], self.spec) for k in sorted(answers, key=str) if str(k).startswith("2")), {})
        return wrong, maybe, shape(self._json(good.get("content")), self.spec)

    def _check_text(self, name, value, schema, wrong, maybe):
        """A value that is sent as text: in the address, a header or a form."""
        schema = follow(schema or {}, self.spec)
        kind, choice = schema.get("type"), schema.get("enum")
        if refs_in(value) or value == "":
            return
        if kind == "integer" and not re.match(r"[-+]?\d+\Z", value):
            wrong.append("%s must be a whole number, not %s" % (name, value[:60]))
        elif kind == "number" and not re.match(r"[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?\Z", value):
            wrong.append("%s must be a number, not %s" % (name, value[:60]))
        elif isinstance(choice, list) and kind == "string" and value not in map(str, choice):
            maybe.append("%s must be one of %s" % (name, ", ".join(repr(c) for c in choice[:8])))

    @staticmethod
    def _json(content):
        return next((v.get("schema") for k, v in (content or {}).items() if isinstance(v, dict) and re.search(
            r"[/+]json\b|\*/\*", k)), None)

    def _check_body(self, req, op, wrong, maybe):
        about = follow(op.get("requestBody") or {}, self.spec)
        content, body = about.get("content") or {}, req.get("body")
        if body is None or body == "":
            if about.get("required"):
                wrong.append("it needs a body")
            return
        ctype = next((v for k, v in (req.get("headers") or {}).items() if k.lower() == "content-type"), "").lower()
        form = content.get(FORM)
        if isinstance(body, str) and "json" in ctype:
            try:
                body = json.loads(body)
            except ValueError:
                return
        if isinstance(body, (dict, list)):
            schema = self._json(content)
            if schema is None:
                if form and not any(re.search(r"json", k) for k in content):
                    wrong.append("it takes form fields, not JSON: send the body as text such as a=1&b=2, with the header "
                                 "Content-Type: %s" % FORM)
                return
            for kind, message in validate(body, schema, self.spec, "", wildcard=True):
                (wrong if kind in ("type", "required") else maybe).append(message.replace("the arguments", "the body"))
        elif form and ("form" in ctype or not ctype):
            schema = follow(form.get("schema") or {}, self.spec)
            fields = urllib.parse.parse_qsl(body, keep_blank_values=True)
            names = {k.split("[", 1)[0] for k, _ in fields}
            wrong += ["the body needs %s" % n for n in schema.get("required") or [] if n not in names]
            for k, v in fields:
                self._check_text(k, v, (schema.get("properties") or {}).get(k), wrong, maybe)
            if schema.get("additionalProperties") is False:
                extra = sorted(names - set(schema.get("properties") or {}))
                maybe += ["%s is not an allowed field" % n for n in extra if not refs_in(n)]


class Apis:
    """The descriptions given with --api. They are read at the start, so that one that can't be used is noticed then."""

    def __init__(self, files=()):
        self.known = [self._read(f) for f in files or ()]

    def check(self, req):
        """What the description of the request's service says about it, or None if there is no description for it."""
        url = urllib.parse.urlsplit(req["url"])
        for d in self.known:
            path = d.path_in(url)
            if path is not None:
                return d.check(req, path)
        return None

    @staticmethod
    def _read(given):
        base, path = given.split("=", 1) if re.match(r"https?://[^=]+=", given) else (None, given)
        try:
            with open(path, encoding="utf-8-sig") as f:
                text = f.read()
            try:
                spec = json.loads(text)
            except ValueError:
                try:
                    import yaml  # only if it happens to be installed
                except ImportError:
                    raise SystemExit("rehearse: %s isn't JSON. Save the description as JSON, or install PyYAML to use YAML." % path)
                class Plain(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
                    """Dates stay text, and so does a lone "=", which PyYAML otherwise stops at."""
                for tag in ("timestamp", "value"):
                    Plain.add_constructor("tag:yaml.org,2002:" + tag, lambda loader, node: loader.construct_scalar(node))
                try:
                    spec = yaml.load(text, Loader=Plain)
                except yaml.YAMLError as e:
                    raise SystemExit("rehearse: %s is neither JSON nor YAML (%s)" % (path, " ".join(str(e).split())[:200]))
        except (OSError, UnicodeDecodeError) as e:
            raise SystemExit("rehearse: can't read the API description %s (%s)" % (path, e))
        if isinstance(spec, dict) and spec.get("swagger"):
            raise SystemExit("rehearse: %s is an older kind of description (Swagger %s). Convert it to OpenAPI 3 first, for example at "
                             "https://converter.swagger.io" % (path, spec["swagger"]))
        if not isinstance(spec, dict) or not str(spec.get("openapi") or "").startswith("3"):
            raise SystemExit("rehearse: %s isn't an OpenAPI 3 description" % path)
        out = Description(spec, base)
        if not out.bases:
            raise SystemExit("rehearse: %s doesn't say where the service is. Give it: --api https://api.example.com=%s" % (path, path))
        return out
