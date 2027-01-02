"""A link to the programs in which large companies keep their rules: OPA (Open Policy Agent) and Cedar.

    "policy": {"opa": "http://localhost:8181/v1/data/rehearse/decision"}                 a server that is running already
    "policy": {"opa": "policy/", "query": "data.rehearse.decision"}                      files, asked with the program `opa`
    "policy": {"cedar": "policy.cedar", "entities": "entities.json", "schema": "..."}    files, asked with the program `cedar`

Each part of a change becomes a question with four things: who (principal) does what (action) to what (resource), and everything else that is
known about it (context). There are three answers. A policy can forbid it: then nobody can approve it here. It can allow it: then it may happen
without a person, as often as `most` says, and not at all without `most`. And anything else, also no answer, leaves it to a person, as ever.

Nothing is let through on a guess. What isn't known is left out of the context and named in `unknown`, and then nothing happens without a person.
An engine that can't be asked stops the approval. With "enforce": false it only says what it would have said, to try a policy out.

It is asked before the agent reads from a database (sql:select), the web (web:GET) or another tool, too. That is real at once, so only a clear no
counts there, or a clear wish for somebody's approval. The files that an agent may read stand in `reading` (reading.py).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse

from .core import LOCAL_HOSTS, fetch, visible

SETTINGS = {"opa": {"opa", "query"}, "cedar": {"cedar", "entities", "schema"}}
COMMON = {"most", "total", "enforce", "seconds"}
NAMES = {"opa": "OPA", "cedar": "Cedar"}
WORDS = {"allow": "allow", "permit": "allow", "deny": "block", "block": "block", "forbid": "block", "ask": "ask", "escalate": "ask", "review": "ask"}
KINDS = {"files": ("File", "path"), "web": ("Website", "host"), "tools": ("Tool", "tool"), "sql": ("Table", "tables"), "email": ("Address", "recipients")}
MOST = 500  # questions about one change


class PolicyError(Exception):
    """The policy can't be asked, or its answer can't be read."""


class Answer:
    def __init__(self, do, why="", approvers=(), approvals=1, broken=False):
        self.do, self.why, self.approvers, self.approvals = do, " ".join(visible(str(why)).split())[:300], list(approvers), approvals
        self.broken = broken  # a part of the policy couldn't be worked out for this question


# the questions

def _open(v):
    from .rules import _Unsure
    return isinstance(v, _Unsure)


def _known(value, name, unknown):
    """The value without what can't be told, which is named in unknown."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            at = "%s.%s" % (name, k)
            if _open(v):
                unknown.append(at)
            else:
                out[str(k)] = _known(v, at, unknown)
        return out
    if isinstance(value, (list, tuple)):
        if any(_open(v) for v in value):
            unknown.append(name)
        return [_known(v, name, unknown) for v in value if not _open(v)]
    return str(value) if isinstance(value, str) else value


def _placeholders(value, name, unknown):
    """Name what still holds a placeholder, whose real value comes later."""
    from .core import refs_in
    if isinstance(value, dict):
        for k, v in value.items():
            _placeholders(v, "%s.%s" % (name, k), unknown)
    elif refs_in(value):
        unknown.append(name)


def questions(parts, about=None):
    """[{"principal": ..., "action": ..., "resource": ..., "context": ...}] for the parts of a change (rules.facts_of)."""
    out = []
    for f in parts:
        kind, unknown = f["kind"], []
        context = {k: v for k, v in f.items() if k not in ("kind", "agent")}
        for k in [k for k, v in context.items() if _open(v)]:
            unknown.append(k)
            del context[k]
        context = {k: _known(v, k, unknown) for k, v in context.items()}
        if kind != "files":  # a path is only a path, whatever it looks like
            for k, v in context.items():
                _placeholders(v, k, unknown)
        context.update(about or {}, unknown=sorted(set(unknown)))
        verb = {"files": "delete" if f.get("deleted") is True else "create" if f.get("new") is True else "edit", "web": f.get("method"), "tools": "call", "email": "send"}.get(kind)
        what = f.get(KINDS[kind][1])
        things = [what] if not isinstance(what, (list, tuple)) else [x for x in what if not _open(x)]
        if kind == "tools":
            things = ["%s.%s" % (f["server"], f["tool"])]
        for verb in [verb] if kind != "sql" else f["verbs"] if not _open(f["verbs"]) else ["?"]:
            for thing in things or ["?"]:
                out.append({"principal": {"type": "Agent", "id": "?" if _open(f["agent"]) else f["agent"]}, "action": "%s:%s" % (kind, "?" if _open(verb) else verb),
                            "resource": {"type": KINDS[kind][0], "id": "?" if _open(thing) else str(thing)}, "context": context})
    return out


# the setting

def _text(found, key, needed=False):
    value = found.get(key)
    if value is None and not needed:
        return None
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError("`policy.%s` is a file, a folder or an address" % key if key != "query" else "`policy.query` is such as data.rehearse.decision")
    return value.strip()


_made = {}


def policy(found, base=None):
    """The same one for the same settings, which are read again and again, so that it keeps its last answers. base: the folder that its files are
    named from. Without one, that is where checks run."""
    key = json.dumps([found, base], sort_keys=True, default=str)
    if key not in _made:
        _made[key] = Policy(found, base)
    return _made[key]


class Policy:
    def __init__(self, found, base=None):
        if not isinstance(found, dict) or ("opa" in found) == ("cedar" in found):
            raise ValueError('`policy` is such as {"opa": "http://localhost:8181/v1/data/rehearse/decision"} or {"cedar": "policy.cedar"}')
        found = {k: v for k, v in found.items() if k[:1] not in ("$", "_", "/")}
        self.kind = "opa" if "opa" in found else "cedar"
        wrong = sorted(set(found) - SETTINGS[self.kind] - COMMON)
        if wrong:
            raise ValueError("`policy.%s` isn't a setting for %s" % (wrong[0][:40], self.name))
        self.at, self.query = _text(found, self.kind, True), _text(found, "query")
        self.entities, self.schema = _text(found, "entities"), _text(found, "schema")
        self.url = self.at if re.match(r"https?://", self.at, re.I) else None
        if self.url:
            host = urllib.parse.urlsplit(self.url).hostname or ""
            if self.kind == "cedar" or self.query or not host or not self.url.lower().startswith("https://") and host not in LOCAL_HOSTS:
                raise ValueError("`policy.%s` is a file or a folder%s" % (self.kind, ", or an address that begins with https:// (or http://localhost), without `query`" if (
                    self.kind == "opa") else ""))
        elif self.kind == "opa" and not (self.query and re.fullmatch(r"data(\.[A-Za-z_]\w*|\[\"[^\"\\]+\"\])+", self.query)):
            raise ValueError("with files for OPA, `policy.query` says what to ask for, such as data.rehearse.decision")
        self.enforce, self.seconds = found.get("enforce", True), found.get("seconds", 5)
        if not isinstance(self.enforce, bool) or type(self.seconds) is not int or not 1 <= self.seconds <= 60:
            raise ValueError("`policy.enforce` is true or false, and `policy.seconds` a number from 1 to 60")
        self.limits = {k: found[k] for k in ("most", "total") if k in found}
        self.source, self.base, self._answers = found, base, {}

    @property
    def name(self):
        return NAMES[self.kind]

    def only_stricter(self):
        """This computer's own policy beside an organization's rules, which alone may let something happen by itself."""
        return policy({k: v for k, v in self.source.items() if k not in ("most", "total")}, self.base)

    # asking

    def ask(self, asked, env=None, cwd=None, fresh=True):
        """[Answer] for these questions, in their order. fresh=False: what was answered within the last minute still counts, for showing it."""
        if len(asked) > MOST:
            raise PolicyError("this change is %d questions for %s, and the most is %d" % (len(asked), self.name, MOST))
        now, out, left = time.monotonic(), {}, {}
        for q in asked:
            key = json.dumps(q, sort_keys=True, default=str)
            at, known = self._answers.get(key, (0, None))
            if known is not None and not fresh and now - at < (10 if isinstance(known, PolicyError) else 60):
                out[key] = known
            else:
                left[key] = q
        if left:
            try:
                found = (self._server if self.url else self._opa if self.kind == "opa" else self._cedar)(list(left.values()), env, cwd)
            except PolicyError as e:
                found = [e] * len(left)
            if len(self._answers) > 5000:
                self._answers.clear()
            for key, answer in zip(left, found):
                out[key] = answer
                self._answers[key] = (now, answer)
        for answer in out.values():
            if isinstance(answer, PolicyError):
                raise answer
        return [out[json.dumps(q, sort_keys=True, default=str)] for q in asked]

    def _server(self, asked, env, cwd):
        out, end = [], time.monotonic() + self.seconds
        address = self.url + ("&" if "?" in self.url else "?") + "provenance=true"
        for q in asked:
            left = end - time.monotonic()
            if left <= 0:
                raise PolicyError("no answer within %d seconds" % self.seconds)
            try:
                status, _, text, found = fetch("POST", address, {"Content-Type": "application/json"}, json.dumps({"input": q}, default=str), timeout=max(left, 0.1), stay=True, follow=False)
            except Exception as e:  # noqa: BLE001 - whatever it was, it wasn't an answer
                raise PolicyError(str(getattr(e, "reason", None) or e))
            if status != 200 or not isinstance(found, dict):
                raise PolicyError("HTTP %d %s" % (status, " ".join(text.split())[:200]))
            out.append(understood(found.get("result")))
            bundles = (found.get("provenance") or {}).get("bundles") if isinstance(found.get("provenance"), dict) else None
            self.revision = " ".join(sorted("%s %s" % (k, (v or {}).get("revision")) for k, v in bundles.items() if isinstance(v, dict) and v.get("revision"))) if isinstance(
                bundles, dict) else None
        return out

    revision = None  # which version of its policy a server said it has

    def _program(self, args, data, env, cwd):
        program = shutil.which(self.kind, path=(env or os.environ).get("PATH"))
        if not program:
            raise PolicyError("the program `%s` isn't on this computer" % self.kind)
        try:
            return subprocess.run([program] + args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=self.seconds, env=env, cwd=cwd)
        except subprocess.TimeoutExpired:
            raise PolicyError("no answer within %d seconds" % self.seconds)
        except OSError as e:
            raise PolicyError(str(e))

    def _opa(self, asked, env, cwd):
        query = "{i: d | some i, x in input; d := %s with input as x}" % self.query
        r = self._program(["eval", "--format", "json", "--stdin-input", "--data", self._file(self.at, cwd), query], json.dumps(asked, default=str).encode("utf-8"), env, cwd)
        try:
            found = json.loads(r.stdout.decode("utf-8"))
            if r.returncode or found.get("errors"):
                raise PolicyError("; ".join(str(e.get("message")) for e in found["errors"]))
            value = found["result"][0]["expressions"][0]["value"]
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise PolicyError("it gave no answer: %s" % (r.stderr or r.stdout).decode("utf-8", "replace").strip()[:300])
        return [understood(value.get(str(i))) for i in range(len(asked))]

    def _cedar(self, asked, env, cwd):
        out, tmp, end = [], tempfile.mkdtemp(prefix="rehearse-policy-"), time.monotonic() + self.seconds
        try:
            nobody, request = os.path.join(tmp, "entities.json"), os.path.join(tmp, "request.json")
            with open(nobody, "w", encoding="utf-8") as f:
                f.write("[]")
            for q in asked:
                if time.monotonic() > end:
                    raise PolicyError("no answer within %d seconds" % self.seconds)
                with open(request, "w", encoding="utf-8") as f:
                    json.dump({"principal": _entity(q["principal"]), "action": _entity({"type": "Action", "id": q["action"]}), "resource": _entity(q["resource"]),
                               "context": _for_cedar(q["context"])}, f)
                args = ["authorize", "--policies", self._file(self.at, cwd), "--entities", self._file(self.entities, cwd) if self.entities else nobody, "--request-json", request, "--verbose"]
                r = self._program(args + (["--schema", self._file(self.schema, cwd)] if self.schema else []), b"", dict(env or os.environ, CEDAR_ERROR_FORMAT="plain"), cwd)
                said = r.stdout.decode("utf-8", "replace")
                first = said.strip().split("\n")[0].strip()
                if (r.returncode, first) not in ((0, "ALLOW"), (2, "DENY")):
                    raise PolicyError("it gave no answer: %s" % " ".join((r.stderr.decode("utf-8", "replace") + " " + said).split())[:300])
                broken = re.findall(r"error while evaluating policy `([^`]*)`: ([^\n]*)", said)
                by = re.findall(r"(?m)^  (\S[^\n]*)$", said.partition("due to the following policies:")[2])
                if first == "DENY" and by:
                    out.append(Answer("block", ", ".join(by)))
                elif broken:  # a policy that can't be worked out could have been one that forbids it
                    out.append(Answer("ask", "the policy %s can't be worked out: %s" % broken[0], broken=True))
                else:
                    out.append(Answer("allow" if first == "ALLOW" else "ask", ", ".join(by)))
            return out
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _file(self, name, cwd):
        at = os.path.join(self.base or cwd or os.getcwd(), os.path.expanduser(name))
        if not os.path.exists(at):
            raise PolicyError("%s isn't there" % name)
        return at

    # which policy it was

    def version(self, cwd=None):
        """A name for the policy as it is: of its files, or what a server says about itself. None where nobody can tell."""
        if self.url:
            return self.revision or None
        digest = hashlib.sha256()
        for name in [x for x in (self.at, self.entities, self.schema) if x]:
            top = os.path.join(self.base or cwd or os.getcwd(), os.path.expanduser(name))
            files = [top] if not os.path.isdir(top) else sorted(os.path.join(w, n) for w, _, ns in os.walk(top) for n in ns if n.endswith((".rego", ".json", ".yaml", ".yml", ".cedar")))
            for at in files:
                try:
                    with open(at, "rb") as f:
                        digest.update(os.path.relpath(at, top).replace(os.sep, "/").encode("utf-8", "surrogatepass") + b"\0" + hashlib.sha256(f.read()).digest())
                except OSError:
                    return None
        text = base64.b32encode(digest.digest()).decode("ascii").lower()
        return "-".join(text[i:i + 4] for i in (0, 4, 8))


# the answers

def understood(said):
    """What OPA's answer means. "allow", "deny" or "ask"; or an object with `decision` and, if you like, `reason`, `approvers` and `approvals`; or the
    usual pair of `allow` and `deny`, where `deny` holds the reasons."""
    if said is None or said is False:
        return Answer("ask")
    if said is True:
        return Answer("allow")
    if isinstance(said, str):
        said = {"decision": said}
    if not isinstance(said, dict):
        raise PolicyError("its answer isn't one that Rehearse understands: %s" % json.dumps(said)[:200])
    word, why, no = said.get("decision"), said.get("reason") or "", said.get("deny")
    people, many = said.get("approvers") or [], said.get("approvals", 1)
    if word is not None and (not isinstance(word, str) or word.lower() not in WORDS):
        raise PolicyError("its decision is %s, and not allow, deny or ask" % json.dumps(word)[:80])
    if not isinstance(people, list) or not all(isinstance(p, str) and p.strip("@ ") for p in people) or type(many) is not int or not 1 <= many <= 20:
        raise PolicyError("`approvers` is a list of names, and `approvals` a number from 1 to 20")
    do = WORDS[word.lower()] if word is not None else "allow" if said.get("allow") is True else "ask"
    if no not in (None, False, [], {}, ""):  # whatever else it says
        do, why = "block", why or ("; ".join(str(x) for x in (no if isinstance(no, (list, dict)) else [no])) if no is not True else "")
    if word is None and not {"allow", "deny", "reason", "approvers", "approvals"} & set(said):
        raise PolicyError("its answer has no `decision`, `allow` or `deny`: %s" % json.dumps(said)[:200])
    return Answer("ask" if do == "allow" and (people or many > 1) else do, why, people, many)


def _entity(x):
    text = x["id"].replace("\\", "\\\\").replace('"', '\\"')
    return '%s::"%s"' % (x["type"], re.sub(r"[\x00-\x1f\x7f]", lambda m: "\\u{%x}" % ord(m.group(0)), text))


def _for_cedar(value):
    """Cedar knows whole numbers, texts, true and false, lists and records. A number with a point is a text there, and nothing is left out."""
    if isinstance(value, dict):
        if {"__entity", "__extn", "__expr"} & set(map(str, value)):  # to Cedar that is somebody or something, and an agent could write it
            return json.dumps(value, sort_keys=True, default=str)
        return {str(k): _for_cedar(v) for k, v in value.items() if v is not None}
    if isinstance(value, (list, tuple)):
        return [_for_cedar(v) for v in value if v is not None]
    if isinstance(value, bool) or isinstance(value, int) and abs(value) < 2 ** 63:
        return value
    return str(value)
