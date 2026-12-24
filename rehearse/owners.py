"""Who may approve on GitHub: people, whole teams, and the code owners of the files a change touches.

`.github/rehearse.json` can name people ("alice") and teams ("@acme/payments"), and with "code_owners": true every file
change also needs one of the owners that the repository's own CODEOWNERS file names for it. Both come from the base
branch, so a pull request can't change who approves it.
"""
from __future__ import annotations

import base64
import re
import urllib.parse

from .rules import reached

PLACES = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")  # GitHub uses the first of these it finds


def pattern(text):
    """A CODEOWNERS pattern as a regular expression over paths such as src/app.py. The rules are .gitignore's, without
    the ones GitHub leaves out (!, [ranges])."""
    anchored = "/" in text.rstrip("/")
    only_inside = text.endswith("/")
    out, body = "", text.strip("/")
    i = 0
    while i < len(body):
        if body.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif body.startswith("**", i):
            out, i = out + ".*", i + 2
        elif body[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif body[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            if body[i] == "\\" and i + 1 < len(body):
                i += 1
            out, i = out + re.escape(body[i]), i + 1
    direct = re.search(r"(^|/)\*$", body) and anchored  # docs/* is only what lies directly in docs
    end = "/.+" if only_inside else "" if direct else "(?:/.+)?"
    return re.compile(("" if anchored else "(?:.*/)?") + out + end + r"\Z")


def parse(text):
    """[(pattern, [owners])] in the file's order."""
    rules = []
    for line in text.splitlines():
        words = re.split(r"(?<!\\)\s+", re.sub(r"(^|\s)#.*", "", line).strip())
        if words and words[0]:
            rules.append((pattern(words[0].replace("\\ ", " ")), words[1:]))
    return rules


def owners_of(rules, path):
    """The owners of a path: the last rule that fits decides, and it may name nobody."""
    return next((owners for fits, owners in reversed(rules) if fits.match(path)), [])


class CantSee(Exception):
    """The run's token can't tell who is in a team."""


class People:
    """Answers whether someone is one of the named people or in one of the named teams."""

    def __init__(self, gh, org_token=None):
        self.gh, self.org_token = gh, org_token
        self.known = {}

    def one_of(self, user, names):
        user = (user or "").lower()
        plain = {str(n).lstrip("@").lower() for n in names if "/" not in str(n)}
        return user in plain or any(self._in_team(user, str(n).lstrip("@").lower()) for n in names if "/" in str(n))

    def _ask(self, path):
        saved = self.gh.token
        try:
            self.gh.token = self.org_token or saved
            return self.gh.request("GET", path, ok404=True)
        except Exception as e:  # noqa: BLE001 - refused, or not an answer: either way it isn't known
            if getattr(e, "passes", False):  # GitHub has a problem, and the token is not to blame for it
                raise
            raise CantSee(str(e))
        finally:
            self.gh.token = saved

    def _in_team(self, user, team):
        if (user, team) not in self.known:
            org, slug = (urllib.parse.quote(x, safe="") for x in team.split("/", 1))
            found = self._ask("/orgs/%s/teams/%s/memberships/%s" % (org, slug, urllib.parse.quote(user, safe="")))
            if found is None and self._ask("/orgs/%s/teams/%s" % (org, slug)) is None:
                raise CantSee(team)  # "not found" also means "not visible to this token"
            self.known[(user, team)] = bool(found) and found.get("state") == "active"
        return self.known[(user, team)]


def read_codeowners(gh, repo, ref):
    """The repository's CODEOWNERS rules on a branch, or None if it has no such file."""
    for place in PLACES:
        found = gh.request("GET", "/repos/%s/contents/%s?ref=%s" % (repo, place, urllib.parse.quote(ref)), ok404=True)
        if found and not found.get("content") and found.get("size"):  # GitHub leaves out what is over 1 MB here
            found = gh.request("GET", "/repos/%s/git/blobs/%s" % (repo, found["sha"]))
        if found and found.get("content"):
            return parse(base64.b64decode(found["content"]).decode("utf-8", "replace"))
    return None


class Approvers:
    """The policy's rules about who may approve what."""

    def __init__(self, ctx, policy, base_ref):
        self.ctx, self.policy = ctx, policy or {}
        self.names = [str(x) for x in self.policy.get("approvers") or []]
        self.also = [str(x) for x in self.policy.get("also") or []]  # the default branch's own list, where it differs
        self.people = People(ctx.gh, ctx.org_token)
        self.rules = []  # the base branch's CODEOWNERS and the default branch's: a pull request into another branch loosens nothing
        if self.policy.get("code_owners"):
            self.rules = [r for r in (read_codeowners(ctx.gh, ctx.repo, x) for x in dict.fromkeys([base_ref, ctx.default_branch])) if r is not None]

    def owners(self, unit):
        """The owners of the file a change touches, as each branch names them (people and teams; an email address can't be
        checked here)."""
        if unit["kind"] != "file":
            return []
        found = [tuple(o for o in owners_of(rules, unit["payload"]["path"]) if o.startswith("@")) for rules in self.rules]
        return [list(names) for names in dict.fromkeys(found) if names]

    def may_approve(self, user):
        """Whether this person's approval counts for every kind of change."""
        return (self.people.one_of(user, self.names) if self.names else self.ctx.gh.can_write(user)) and (
            not self.also or self.people.one_of(user, self.also))

    def is_owner(self, user):
        """Whether this person owns some of the repository's files. That counts for those files, and for nothing else."""
        return any(self.people.one_of(user, [o for o in owners if o.startswith("@")]) for rules in self.rules for _, owners in rules)

    def stands_in(self, user, since):
        """Whether a rule names this person, or the changes have waited long enough for them to be asked."""
        g = self.policy.get("governance")
        names = [p for r in g.rules for p in r.approvers + reached(r.escalate, since)] + reached(g.escalate, since) if g else []
        return bool(names) and self.people.one_of(user, names)

    def for_rule(self, rule, also, people):
        """Those of these people whose approval counts for a rule."""
        names = rule.approvers + also
        return self._those(people, lambda p: self.people.one_of(p, names) if rule.approvers else self.may_approve(p) or bool(also) and self.people.one_of(p, also),
                           rule.approvals)

    @staticmethod
    def _those(people, test, enough):
        """The people for whom test holds. A team that can't be looked into only matters if they aren't enough."""
        out, unseen = set(), None
        for p in people:
            try:
                out |= {p} if test(p) else set()
            except CantSee as e:
                unseen = e
        if unseen and len(out) < enough:
            raise unseen
        return out

    def counted(self, people, needed, also=()):
        """The people whose approval counts. also: those who stand in by now."""
        return self._those(people, lambda p: bool(also) and self.people.one_of(p, also) or self.may_approve(p), needed)

    def missing_owners(self, people_for, units):
        """The file changes that none of their code owners has approved yet: [(change, owners)]. people_for(change) gives
        everyone whose approval covers it."""
        return [(u, names) for u in units for names in self.owners(u)
                if not self._those(people_for(u), lambda p: self.people.one_of(p, names), 1)]

    def named(self, names=None):
        """For a message. Teams go in code marks, so that naming one doesn't notify everyone in it."""
        def listed(those):
            return ", ".join("`%s`" % n if "/" in n else "@" + n.lstrip("@") for n in sorted(
                those, key=lambda n: ("/" in n, n.lstrip("@").lower())))
        if names is not None:
            return listed(names)
        return listed(self.names) + (" (who must also be one of %s)" % listed(self.also) if self.also else "")
