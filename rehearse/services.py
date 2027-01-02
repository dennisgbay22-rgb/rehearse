"""What Rehearse knows about well-known services: how to take back what was done there, and how they say no.

Taking something back is a new request, built from the first one's answer. Some things can't be taken back (a text
message, a refund), and saying so before approval matters as much. Services not listed here, and your own, can be
described in a file (`rehearse serve --undo FILE`), or by the agent when it stages the request.

In a rule, {id} is a field of the answer ({channel.id} looks inside), {NAME} a part of the first request's path and
{request.x} a field of its body.
"""
from __future__ import annotations

import json
import re
import urllib.parse

from .core import ELSEWHERE, form_escape, lookup

FORM = "application/x-www-form-urlencoded"


def _rule(call, undo=None, body=None, what=None, never=None, when=None, form=False, query=()):
    method, path = call.split(" ", 1)
    return {"method": method, "path": path, "undo": undo, "body": body, "what": what, "never": never, "when": when,
            "form": form, "query": query}


# host -> (name, rules). A host starting with a dot matches every name that ends with it. The first rule that fits wins.
SERVICES = {
    "api.stripe.com": ("Stripe", [
        _rule("POST /v1/customers", "DELETE /v1/customers/{id}", what="delete the customer"),
        _rule("POST /v1/charges", "POST /v1/refunds", "charge={id}", "refund the charge", form=True),
        _rule("POST /v1/payment_intents", "POST /v1/refunds", "payment_intent={id}", "refund the payment",
              when=("status", "succeeded"), form=True),
        _rule("POST /v1/payment_intents", "POST /v1/payment_intents/{id}/cancel", "", "cancel the payment", form=True),
        _rule("POST /v1/subscriptions", "DELETE /v1/subscriptions/{id}", what="cancel the subscription at once"),
        _rule("POST /v1/transfers", "POST /v1/transfers/{id}/reversals", "", "reverse the transfer", form=True),
        _rule("POST /v1/coupons", "DELETE /v1/coupons/{id}", what="delete the coupon"),
        _rule("POST /v1/products", "DELETE /v1/products/{id}", what="delete the product, if it has no prices"),
        _rule("POST /v1/invoices", "DELETE /v1/invoices/{id}", what="delete the invoice, while it is a draft"),
        _rule("POST /v1/refunds", never="a refund that went through can't be taken back"),
    ]),
    "slack.com": ("Slack", [
        _rule("POST /api/chat.postMessage", "POST /api/chat.delete", {"channel": "{channel}", "ts": "{ts}"},
              "delete the message"),
        _rule("POST /api/chat.scheduleMessage", "POST /api/chat.deleteScheduledMessage",
              {"channel": "{channel}", "scheduled_message_id": "{scheduled_message_id}"}, "cancel the scheduled message"),
        _rule("POST /api/conversations.create", "POST /api/conversations.archive", {"channel": "{channel.id}"},
              "archive the channel"),
        _rule("POST /api/reactions.add", "POST /api/reactions.remove",
              {"channel": "{request.channel}", "timestamp": "{request.timestamp}", "name": "{request.name}"},
              "remove the reaction"),
    ]),
    "api.github.com": ("GitHub", [
        _rule("POST /repos/{OWNER}/{REPO}/issues", "PATCH /repos/{OWNER}/{REPO}/issues/{number}",
              {"state": "closed", "state_reason": "not_planned"}, "close the issue"),
        _rule("POST /repos/{OWNER}/{REPO}/issues/{ISSUE}/comments",
              "DELETE /repos/{OWNER}/{REPO}/issues/comments/{id}", what="delete the comment"),
        _rule("POST /repos/{OWNER}/{REPO}/pulls", "PATCH /repos/{OWNER}/{REPO}/pulls/{number}", {"state": "closed"},
              "close the pull request"),
        _rule("POST /repos/{OWNER}/{REPO}/releases", "DELETE /repos/{OWNER}/{REPO}/releases/{id}",
              what="delete the release (its tag stays)"),
        _rule("POST /repos/{OWNER}/{REPO}/labels", "DELETE /repos/{OWNER}/{REPO}/labels/{name}", what="delete the label"),
    ]),
    "api.twilio.com": ("Twilio", [
        _rule("POST /2010-04-01/Accounts/{ACCOUNT}/Messages.json", never="a message that was sent can't be called back"),
        _rule("POST /2010-04-01/Accounts/{ACCOUNT}/Calls.json",
              "POST /2010-04-01/Accounts/{ACCOUNT}/Calls/{sid}.json", "Status=completed", "end the call", form=True),
    ]),
    "api.sendgrid.com": ("SendGrid", [
        _rule("POST /v3/mail/send", never="an email that was sent can't be called back")]),
    "api.postmarkapp.com": ("Postmark", [
        _rule("POST /email", never="an email that was sent can't be called back")]),
    "api.notion.com": ("Notion", [
        _rule("POST /v1/pages", "PATCH /v1/pages/{id}", {"in_trash": True}, "move the page to the trash")]),
    "api.hubapi.com": ("HubSpot", [
        _rule("POST /crm/v3/objects/{TYPE}", "DELETE /crm/v3/objects/{TYPE}/{id}", what="archive the record")]),
    "app.asana.com": ("Asana", [
        _rule("POST /api/1.0/tasks", "DELETE /api/1.0/tasks/{data.gid}", what="delete the task")]),
    "api.trello.com": ("Trello", [
        _rule("POST /1/cards", "DELETE /1/cards/{id}", what="delete the card", query=("key", "token"))]),
    "www.googleapis.com": ("Google Calendar", [
        _rule("POST /calendar/v3/calendars/{CALENDAR}/events", "DELETE /calendar/v3/calendars/{CALENDAR}/events/{id}",
              what="delete the event")]),
    ".atlassian.net": ("Jira", [
        _rule("POST /rest/api/{V}/issue", "DELETE /rest/api/{V}/issue/{id}", what="delete the issue"),
        _rule("POST /rest/api/{V}/issue/{ISSUE}/comment", "DELETE /rest/api/{V}/issue/{ISSUE}/comment/{id}",
              what="delete the comment")]),
    ".zendesk.com": ("Zendesk", [
        _rule("POST /api/v2/tickets", "DELETE /api/v2/tickets/{ticket.id}", what="delete the ticket"),
        _rule("POST /api/v2/tickets.json", "DELETE /api/v2/tickets/{ticket.id}.json", what="delete the ticket")]),
}


# The header by which a service recognises a request it has already carried out, and what that means for a retry.
STRIPE = ("Idempotency-Key", "Stripe recognises a repeat for at least a day, so retrying today won't do it twice.")
PAYPAL = ("PayPal-Request-Id", "PayPal recognises a repeat for most kinds of request, but look there first if it moves money.")
REPEAT = {"api.stripe.com": STRIPE, "api-m.paypal.com": PAYPAL, "api-m.sandbox.paypal.com": PAYPAL}
REFERENCE = re.compile(r"(?:x-)?(?:[a-z0-9]+-)*?(?:request|req|correlation|trace)-?id", re.I)


# A read is real at once, so it must be one. Some servers take the method from a header or from the address, and some services
# also change things on a GET. Their last word says which of their calls only read.
OVERRIDE = re.compile(r"x-(?:http-)?method(?:-override)?", re.I)
READS = {"api.telegram.org": ("Telegram", re.compile(r"get\w*", re.I)),
         "slack.com": ("Slack", re.compile(r"list|info|history|replies|members|get\w*|lookup\w*|search|all|messages|files|test|identity|"
                                           r"teamInfo|integrationLogs|accessLogs|billableInfo|bookmarks", re.I))}


# Addresses that are made to set something off, whichever way they are asked. And words in an address that say so, where it also names something: /orders/5/cancel
TRIGGERS = re.compile(r"hooks\.zapier\.com|maker\.ifttt\.com|hook\.(?:[a-z0-9]+\.)?(?:make|integromat|celonis)\.com|[a-z0-9-]+\.app\.n8n\.cloud|api\.day\.app|api\.callmebot\.com", re.I)
DOES = re.compile(r"delete|remove|destroy|purge|unsubscribe|cancel|approve|revoke|disable|deactivate|restart|reboot|shutdown|trigger|send|publish|pay|refund", re.I)
ACTIONS = ("action", "do", "op", "operation", "cmd", "command", "event", "task")
PAGE = re.compile(r"\.(?:php\d?|aspx?|jsp|do|action|cgi|pl|json|xml|html?)$", re.I)
GIVES_KEYS = ("169.254.169.254", "169.254.170.2", "fd00:ec2::254", "100.100.100.200", "metadata.google.internal", "metadata.goog")


def seems_to_act(url):
    """Why a person should see this GET first, although HTTP says that it only reads; or None."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    if host in GIVES_KEYS:
        return "this address gives out the keys of the computer that it is asked from"
    if TRIGGERS.fullmatch(host):
        return "%s sets something off, also when it is only read" % host
    path = [urllib.parse.unquote(x) for x in parts.path.split("/") if x]
    asked = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    word = next((v for k, v in asked if k.lower() in ACTIONS and DOES.fullmatch(v)), None)
    if word is None and (re.search(r"\d", "".join(path)) or asked) and not host.startswith(("docs.", "doc.", "developer.", "developers.", "learn.", "help.", "wiki.", "support.")):
        word = next((x for x in path if DOES.fullmatch(PAGE.sub("", x))), None)
    return "its address says \"%s\", and some services do that on a GET too" % word[:40] if word else None


def not_a_read(method, url, headers):
    """Why this GET, HEAD or OPTIONS would change something, or None when nothing says so."""
    asked = [str(v) for k, v in (headers or {}).items() if OVERRIDE.fullmatch(str(k).strip().replace("_", "-"))]
    parts = urllib.parse.urlsplit(url)
    asked += [v for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if k.lower() == "_method"]
    for real in asked:
        if real.strip().upper() not in ("", "GET", "HEAD", "OPTIONS"):
            return "it asks the server to treat it as %s" % real.strip().upper()[:20]
    for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True):
        if k.lower() == "query" and re.match(r"(?:\s|#[^\n]*\n|,)*mutation\b", v):
            return "it asks GraphQL for a mutation"
    host = (parts.hostname or "").lower().rstrip(".")
    name, reads = READS.get(host[4:] if host == "www.slack.com" else host, (None, None))
    call = urllib.parse.unquote(parts.path).rstrip("/").rsplit("/", 1)[-1]
    if name and method == "GET" and call and not reads.fullmatch(call.rsplit(".", 1)[-1]):
        return "%s's %s changes something" % (name, call[:60])
    return None


def repeat_header(url):
    return REPEAT.get((urllib.parse.urlsplit(url).hostname or "").lower(), ("Idempotency-Key",))[0]


def about_repeating(url):
    """What to know before a request whose outcome is unknown is sent again."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host in REPEAT:
        return REPEAT[host][1]
    name = service(url)[0]
    return ("%s isn't known to recognise a repeat, so look there before you retry." % name if name else
            "Retrying sends the same Idempotency-Key, which many services use to avoid doing it twice; if this one doesn't, "
            "look there first.")


def unclear(status):
    """Whether an answer leaves open if the request was carried out: the server broke down, or gave up waiting."""
    return status == 408 or status >= 500 and status not in (501, 505)


def elsewhere(status, headers):
    """What a service means that answers a change with the address where it should be sent instead, or None."""
    if status not in ELSEWHERE:
        return None
    to = next((str(v) for k, v in (headers or {}).items() if k.lower() == "location"), "")
    return "HTTP %d: the service didn't do this. It wants it sent to %s instead. Nobody has approved that address, so nothing was sent there" % (status, to[:500] or "another address")


def reference(headers):
    """The service's own name for this request, which its support will ask for."""
    found = {k.lower(): str(v) for k, v in (headers or {}).items() if REFERENCE.fullmatch(k)}
    best = sorted(found, key=lambda k: (k not in ("request-id", "x-request-id"), k))
    return found[best[0]][:200] if best else None


class CannotUndo(Exception):
    pass


def _segment(text):
    """One part of a path, whatever the answer says: a slash or a .. in it must not lead anywhere else."""
    if text.strip() in ("", ".", ".."):
        raise CannotUndo("the answer has no usable name to undo it with")
    return urllib.parse.quote(text, safe="")


def service(url):
    """(name, rules) for the service behind a URL, or (None, [])."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host in SERVICES:
        return SERVICES[host]
    return next((v for k, v in SERVICES.items() if k.startswith(".") and host.endswith(k)), (None, []))


def refused(url, answer):
    """Some services say no with HTTP 200. The reason, or None."""
    name, _ = service(url)
    if name == "Slack" and isinstance(answer, dict) and answer.get("ok") is False:
        return "Slack refused it: %s" % (answer.get("error") or "no reason given")
    return None


def _path_values(pattern, path):
    """{"OWNER": "acme"} when the path fits the pattern, else None."""
    want, have = pattern.strip("/").split("/"), path.strip("/").split("/")
    if len(want) != len(have):
        return None
    out = {}
    for w, h in zip(want, have):
        if re.fullmatch(r"\{[A-Z]+\}", w):
            out[w[1:-1]] = urllib.parse.unquote(h)
        elif w != h:
            return None
    return out


def _fields(body):
    if isinstance(body, dict):
        return body
    if isinstance(body, str):
        try:
            found = json.loads(body)
            return found if isinstance(found, dict) else {}
        except ValueError:
            return dict(urllib.parse.parse_qsl(body))
    return {}


def _fill(template, values, answer, request, escape=None):
    """A rule's text with the real values in. A whole-value {field} in a body keeps its type."""
    def value(name):
        if name in values:
            return values[name]
        source, path = (request, name[len("request."):]) if name.startswith("request.") else (answer, name)
        ok, found = lookup(source, path.split("."))
        if not ok or found is None or isinstance(found, (dict, list)):
            raise CannotUndo("the answer has no %s to undo it with" % name)
        return found
    if isinstance(template, dict):
        return {k: _fill(v, values, answer, request, escape) for k, v in template.items()}
    if not isinstance(template, str):
        return template
    whole = re.fullmatch(r"\{([\w.]+)\}", template)
    if whole and escape is None:
        return value(whole.group(1))
    return re.sub(r"\{([\w.]+)\}", lambda m: (escape or str)(str(value(m.group(1)))), template)


def how_to_undo(request, answer, rules=None):
    """The request that takes this one back, as {"method", "url", "headers", "body", "what"}. CannotUndo says why not.
    `rules` are the ones from a file, which come first."""
    url = urllib.parse.urlsplit(request["url"])
    name, known = service(request["url"])
    for rule in list(rules or []) + known:
        if rule.get("host") and rule["host"].lower() != (url.hostname or "").lower():
            continue
        values = _path_values(rule["path"], url.path) if rule["method"] == request["method"] else None
        if rule.get("literal"):  # made for this very request
            values = {}
        if values is None:
            continue
        if rule["when"] and lookup(answer, rule["when"][0].split(".")) != (True, rule["when"][1]):
            continue
        if rule["never"]:
            raise CannotUndo(rule["never"])
        method, path = rule["undo"].split(" ", 1)
        body = rule["body"]
        if rule["form"]:
            body = _fill(body or "", values, answer, _fields(request["body"]), form_escape)
        elif body is not None:
            body = _fill(body, values, answer, _fields(request["body"]))
        headers = {k: v for k, v in (request.get("headers") or {}).items()
                   if k.lower() not in ("content-type", "content-length", "idempotency-key", repeat_header(request["url"]).lower())}
        if body is not None:
            headers["Content-Type"] = FORM if rule["form"] else "application/json"
        return {"method": method, "headers": headers, "body": body, "what": rule["what"],
                "url": urllib.parse.urlunsplit((url.scheme, url.netloc, _fill(
                    path, values, answer, {}, _segment), "&".join(
                        x for x in url.query.split("&") if x.split("=", 1)[0] in rule["query"]), ""))}
    raise CannotUndo("Rehearse doesn't know how to undo this%s" % (" on %s" % name if name else ""))


def planned(request, call, body=None):
    """The agent's own plan, "DELETE /tickets/{id}", as a rule for this one request. It goes to the same site."""
    at = urllib.parse.urlsplit(request["url"])
    method, _, where = str(call).strip().partition(" ")
    to = urllib.parse.urlsplit(where.strip())
    if method.upper() not in ("POST", "PUT", "PATCH", "DELETE") or not to.path.startswith("/"):
        raise ValueError("undo is a method and a path on the same site, such as DELETE /tickets/{id}")
    if to.netloc and to.netloc.lower() != at.netloc.lower():
        raise ValueError("undo goes to the same site as the request (%s)" % at.netloc)
    path = to.path + ("?" + to.query if to.query else "")
    return dict(_rule("%s %s" % (request["method"], at.path or "/"), "%s %s" % (method.upper(), path), body,
                      "as the agent planned"), host=at.hostname or "", literal=True)


def outlook(request, rules=None):
    """Before it happens: (True, "delete the message"), (False, why it can't be taken back), or None if unknown."""
    url = urllib.parse.urlsplit(request["url"])
    for rule in list(rules or []) + service(request["url"])[1]:
        if rule["method"] == request["method"] and (not rule.get("host") or rule["host"] == url.hostname) and (
                _path_values(rule["path"], url.path) is not None):
            return (False, rule["never"]) if rule["never"] else (True, rule["what"] or rule["undo"])
    return None


def read_rules(path):
    """Your own services and tools, from a JSON file: a list of
    {"request": "POST https://api.example.com/tickets", "undo": "DELETE /tickets/{id}"} and
    {"tool": "create_ticket", "undo": "close_ticket", "args": {"id": "{id}"}}."""
    try:
        with open(path, encoding="utf-8") as f:
            found = json.load(f)
        web, tools = [], {}
        for r in found:
            if "tool" in r:
                tools[r["tool"]] = {"tool": r.get("undo"), "args": r.get("args") or {}, "never": r.get("never"),
                                    "what": r.get("what")}
                continue
            method, url = r["request"].split(" ", 1)
            at = urllib.parse.urlsplit(url)
            if not at.hostname or not (r.get("undo") or r.get("never")):
                raise KeyError("request")
            rule = _rule("%s %s" % (method.upper(), at.path or "/"), r.get("undo"), r.get("body"),
                         r.get("what"), r.get("never"))
            web.append(dict(rule, host=at.hostname))
        return web, tools
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise SystemExit("rehearse: %s doesn't hold a list of undo rules (%s: %s)" % (path, type(e).__name__, e))


def undo_tool(rule, answer, args):
    """(tool, arguments) that take back another server's tool action."""
    if rule["never"]:
        raise CannotUndo(rule["never"])
    return rule["tool"], _fill(rule["args"], {}, answer, args or {})
