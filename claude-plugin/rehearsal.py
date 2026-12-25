"""A rehearsal in Claude Code: Rehearse's own session, with its review page opened for the person and never told to Claude.

Claude can stage changes and ask for the page to be opened. It can't approve: the page's address goes from this program straight to
the person's browser (or, where there is no browser, into a question that Claude Code shows to the person), it works once, and it is in no
answer, file or log.
"""
import json
import os
import re
import secrets
import shutil
import sys
import webbrowser

from rehearse import alerts, core, plans, plugins, ready
from rehearse.core import APPLIED, PENDING, SKIPPED, parse_secrets, ping_review
from rehearse.session import SAFE_METHODS, WRITE_METHODS, Session, ToolError, default_home

ENTER = "in Claude Code: type /plugin, choose rehearse on the Installed tab, then Configure options"
core.WORDS.update(review="type /rehearse:review in Claude Code", key="enter the key you get " + ENTER, sender="enter it " + ENTER,
                  mail="Enter your mail server %s. Then type /rehearse:review: this email is kept until then" % ENTER)

# what the person entered in the plugin's settings, and the setting of Rehearse's own that it stands for
SETTINGS = {"LICENCE_KEY": "REHEARSE_LICENSE_KEY", "DATABASE": "REHEARSE_DATABASE", "SMTP_HOST": "REHEARSE_SMTP_HOST",
            "SMTP_USER": "REHEARSE_SMTP_USER", "SMTP_PASSWORD": "REHEARSE_SMTP_PASSWORD", "SMTP_FROM": "REHEARSE_SMTP_FROM"}
# where alerts go, by the service an address belongs to. Any other address gets plain JSON
LISTENERS = (("REHEARSE_NTFY_TOPIC", r"ntfy\..+"), ("REHEARSE_SLACK_WEBHOOK", r"hooks\.slack(-gov)?\.com"),
             ("REHEARSE_TEAMS_WEBHOOK", r".+\.(webhook\.office\.com|logic\.azure\.com|api\.powerplatform\.com)"), ("REHEARSE_ALERT_WEBHOOK", ".*"))

TITLES = {"read_file": "Read file", "write_file": "Write file (held back)", "copy_file": "Copy file (held back)",
          "move_file": "Move file (held back)", "edit_file": "Edit file (held back)", "list_directory": "List folder",
          "delete_file": "Delete file (held back)", "sql": "Database (changes held back)", "http_read": "Read from the web",
          "http_request": "Web request (held back)", "send_email": "Email (held back)", "rehearse_status": "What is waiting",
          "run_program": "Run in a copy (changes held back)",
          "rehearse_apply_now": "Ask for approval now", "rehearse_review": "Open the review page"}
READS = ("read_file", "list_directory", "http_read", "rehearse_status", "rehearse_review")
OUTSIDE = ("http_read", "http_request", "send_email")  # these reach beyond this computer

REVIEW = {"name": "rehearse_review", "inputSchema": {"type": "object", "properties": {"user_asked": {
    "type": "boolean", "description": "true only when the user has just asked to see the page"}}, "required": []}, "description": (
    "Open the review page in the user's browser. There the user sees every waiting change in full, and approves or discards it. Only the "
    "user can do that, on that page. If nothing is waiting, it says what has happened to the changes so far.")}


# What the person entered. It is taken out of the environment at once, so that no other program is started with it, and kept here: a start that
# fails is tried again, and must not go on without it then.
GIVEN = {name: os.environ.pop(name) for name in list(os.environ) if name.startswith("REHEARSE_PLUGIN_")}


def setting(name):
    value = GIVEN.get("REHEARSE_PLUGIN_" + name, "").strip()
    return "" if value.startswith("${") else value


def begin(wire, can, again=None):
    """Start, or carry on with, the rehearsal in the folder that Claude Code works in. again: the folder of a certain earlier one."""
    try:
        return _begin(wire, can, again)
    except SystemExit as e:  # Rehearse names its own settings, and the person knows the plugin's
        raise SystemExit(re.sub("REHEARSE_(?:NTFY_TOPIC|(?:SLACK|TEAMS|ALERT)_WEBHOOK)", "the plugin's setting Alerts",
                                str(e).replace("REHEARSE_RULES", "the plugin's setting Rules")))


def _begin(wire, can, again):
    where = os.path.realpath(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    if os.path.dirname(where) == where:
        raise SystemExit("rehearse: Claude Code is open on the whole disk (%s). Open it in the folder that the job is about." % where)
    servers, waits = setting("SERVERS"), setting("PAGE").startswith("Wait")
    for given, name in SETTINGS.items():
        value = setting(given)
        if value:
            os.environ[name] = value
    host, _, port = os.environ.get("REHEARSE_SMTP_HOST", "").rpartition(":")
    if host and port.isdigit():  # smtp.example.com:465
        os.environ.update(REHEARSE_SMTP_HOST=host, REHEARSE_SMTP_PORT=port)
    for address in setting("ALERTS").split():
        host = address.split("://", 1)[-1].split("/", 1)[0].split(":")[0].lower()
        os.environ[next(name for name, whose in LISTENERS if re.fullmatch(whose, host))] = address
    rules = os.path.expanduser(setting("RULES"))
    if rules and os.environ.get("REHEARSE_RULES", rules) != rules:
        raise SystemExit("rehearse: your organization has given this computer its rules, so the plugin can't have others. Take out the file under "
                         "Rules %s" % ENTER)
    if rules and core.within(os.path.realpath(rules), where):  # with its own tools, outside a rehearsal, Claude could change them there
        raise SystemExit("rehearse: the file under Rules is in the folder that Claude works in. Keep it somewhere else, such as in %s, so that "
                         "only you change your rules" % os.path.abspath(default_home()))
    if rules:
        os.environ["REHEARSE_RULES"] = rules
    one, across = ready.budget([setting("BUDGET")], "the plugin's setting Budget")
    tests, websites = setting("TESTS"), ready.websites([setting("WEBSITES")], "the plugin's setting Websites")
    if tests:
        ready.needs("tests", wait=False)
    os.environ.setdefault("REHEARSE_NO_UPDATE_CHECK", "1")  # Claude Code updates its plugins, so there is nothing to look for
    plans.use_saved(os.path.abspath(default_home()))
    plugins.load()
    try:
        commands, envs = ready.servers(os.path.expanduser(servers)) if servers else ({}, {})
        secret_hosts = parse_secrets([os.environ.get("REHEARSE_SECRETS", "")])
    except (OSError, ValueError) as e:
        raise SystemExit("rehearse: %s" % e)
    if across:
        ready.needs("budgets", wait=False)
    ready.governed(wait=False)
    return Rehearsal(wire, can, waits, workspace=where, session_dir=again, database=ready.covered(os.environ.get("REHEARSE_DATABASE") or None), upstreams=commands,
                     upstream_env=envs, secret_hosts=secret_hosts, budget=one, shared_budget=across, tests=[tests], websites=websites,
                     programs=not setting("PROGRAMS").startswith("Never"), watch_outside=False)


def described(tools):
    """Rehearse's tools as Claude Code gets them: reading the web apart from changing something there, since only the first is real at once."""
    out = []
    for t in tools:
        t = dict(t)
        if t["name"] == "copy_file":
            t["description"] = "Copy a file of any kind and size inside the workspace (staged)."
        if t["name"] == "http_request":
            shape, secrets = t["inputSchema"], t["description"].partition(" Secrets:")[2]
            both = {k: shape["properties"][k] for k in ("url", "headers")}
            out.append(named({"name": "http_read", "description": (
                "Read something from the web or an API with a GET, HEAD or OPTIONS request. It goes out at once. To change something, use "
                "http_request." + (" Secrets:" + secrets if secrets else "")),
                "inputSchema": {"type": "object", "properties": dict(both, method={"type": "string", "enum": list(SAFE_METHODS)}),
                                "required": ["url"]}}))
            t["description"] = ("Make a web request that changes something: POST, PUT, PATCH or DELETE (staged until the user approves). To "
                                "read, use http_read." + (" Secrets:" + secrets if secrets else ""))
            t["inputSchema"] = dict(shape, properties=dict(shape["properties"], method={"type": "string", "enum": list(WRITE_METHODS)}),
                                    required=["method", "url"])
        out.append(named(t))
    return out + [named(dict(REVIEW))]


def named(t):
    if t["name"] in TITLES:
        t["title"] = TITLES[t["name"]]
        t["annotations"] = {"title": t["title"], "readOnlyHint": t["name"] in READS, "destructiveHint": False,
                            "openWorldHint": t["name"] in OUTSIDE}
    return t


class Rehearsal(Session):
    opens_once = True
    raise_budget = ("raise the budget %s. Then type /rehearse:review again" % ENTER,)

    def __init__(self, wire, can, waits=False, **kw):
        self.wire, self.can, self.waits, self._shown_for = wire, can, waits, set()  # waits: the page opens only when the person asks for it
        super().__init__(**kw)

    def tool_specs(self):
        out = described(super().tool_specs())
        for t in out:
            if t["name"] == "run_program" and self.websites:
                t["annotations"]["openWorldHint"] = True  # what a program does on a website that the person has named is real
        return out

    def changes(self):
        return dict(super().changes(), app="Claude Code", key_how=core.WORDS["key"])

    def _too_big(self, size, name):
        if size > self.max_file:
            raise ToolError("%s is too large for a rehearsal: the limit is %d MB" % (name, self.max_file // core.MB))

    def call(self, name, args):
        args = dict(args or {})
        if name in ("http_read", "http_request"):
            method = str(args.get("method") or ("GET" if name == "http_read" else "")).upper()
            if method not in (SAFE_METHODS if name == "http_read" else WRITE_METHODS):  # only http_read is checked by Claude Code first
                return said("http_read is for GET, HEAD and OPTIONS, and http_request for POST, PUT, PATCH and DELETE.", True)
            if name == "http_read":
                args = {k: args[k] for k in ("url", "headers") if k in args}
            return super().call("http_request", dict(args, method=method))
        if name == "rehearse_review":
            return said(self._review(args.get("user_asked") is True) + self._unheard())
        if name == "rehearse_apply_now":  # the first time it's about these changes, so that waiting on opens no more pages
            these = str(args.get("changes"))
            if these not in self._shown_for and not self.review.watched():
                self._open()
            self._shown_for.add(these)
        answer = super().call(name, args)
        if name == "rehearse_status" and not args and not answer.get("isError"):
            decided = self._decided()
            if decided:
                answer["content"].append({"type": "text", "text": decided})
        return answer

    # other windows of Claude Code

    def _others(self):
        """(folder, how many changes wait, whether it's open now) for every other rehearsal in this folder that waits for the person."""
        sessions = os.path.join(self.home, "sessions")
        for name in sorted(os.listdir(sessions), reverse=True):
            folder = os.path.join(sessions, name)
            try:
                with open(os.path.join(folder, "state.json"), "rb") as f:
                    state = json.loads(f.read().decode("utf-8"))
            except (OSError, ValueError):
                continue
            n = sum(u["status"] in PENDING for u in state.get("units", {}).values())
            if n and folder != self.dir and state.get("workspace") == self.root:
                yield folder, n, bool(ping_review(folder))

    def left_behind(self):
        """Where nothing waits here: the folder of a rehearsal that waits for the person and whose window was closed."""
        if any(u["status"] in PENDING for u in self.units.values()):
            return None
        return next((folder for folder, _, is_open in self._others() if not is_open), None)

    # what the person decides

    def _unheard(self):
        """Alerts that this computer's plan doesn't have. The work goes on without them, and the person is told."""
        plan = self.tier(wait=False)
        lacks = {f for f in ("phone" if kind == "phone" else "alerts" for kind, _ in alerts.places()) if not plans.includes(plan, f)}
        return "".join("\nTell them this too: no alerts are sent%s. %s" % (" to that phone" if f == "phone" else "", plans.missing(f)) for f in sorted(lacks))

    def _review(self, asked):
        with self.lock:
            waiting = [u for u in sorted(self.units.values(), key=lambda u: u["n"]) if u["status"] in PENDING]
            listed = "\n".join("#%d %s" % (u["n"], core.visible(" ".join(self._title(u).split()))[:160]) for u in waiting)
        if not waiting:
            there = sum(n for _, n, is_open in self._others() if is_open)
            return "Nothing is waiting for the user%s." % (" here, but another window of Claude Code has %d change%s waiting in this folder: "
                                                           "/rehearse:review opens them there" % (there, "" if there == 1 else "s") if there else "") + (
                "\n" + self._decided() if self._decided() else "")
        if os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "sdk-cli":  # claude -p: it ends with the answer, and the page would end with it
            return ("Waiting for the user:\n%s\nNothing has happened for real yet. This Claude Code ends with its answer, so the review page "
                    "isn't opened now. The changes are kept: the user can open the page by typing /rehearse:review in Claude Code, in this "
                    "folder." % listed)
        if self.waits and not asked:
            return ("Waiting for the user:\n%s\nNothing has happened for real yet. They have set Rehearse to open the review page only when they "
                    "ask for it, by typing /rehearse:review. Only they can approve or discard a change, on that page." % listed)
        how = self._open()
        if not how:
            return ("The review page wasn't opened: this computer has no browser, and the user didn't open the address that Claude Code showed "
                    "them. Waiting there:\n%s\nNothing has happened for real yet. The changes are kept, and /rehearse:review in Claude Code, in "
                    "this folder, asks again." % listed)
        return ("%s Waiting there:\n%s\nNothing has happened for real yet, and only the user can approve or discard it, on that page. Tell "
                "them in a sentence or two what is waiting. Don't do any of it another way." % (how, listed))

    def _decided(self):
        with self.lock:
            done = [u["id"] for u in sorted(self.units.values(), key=lambda u: u["n"]) if u["status"] not in PENDING]
            if not done:
                return ""
            return "What has been decided so far:\n" + "\n".join(self._line(self.units[i]) for i in done[-60:])

    def _line(self, u):
        text = "#%d %s: %s" % (u["n"], self._title(u), {APPLIED: "happened", SKIPPED: "didn't happen, because its condition didn't hold"}.get(
            u["status"], u["status"]))
        if u["status"] == APPLIED and u["kind"] in ("web", "tool") and u.get("result") is not None:
            text += ". Real result: " + self._masked(core.as_text(u["result"]))[:800]
        return text + (" (%s)" % u["error"][:300] if u.get("error") else "")

    def _masked(self, text):
        return core.mask_secrets(text, self.secrets)

    # the page

    def _open(self):
        """Show the person the page, without telling Claude where it is. What to tell Claude, or nothing if the person has no page."""
        if open_browser(self.review.address()):
            return "The review page is open in the user's browser."
        if "url" not in (self.can.get("elicitation") or {}):
            return ""
        me, address = secrets.token_hex(8), self.review.address(seconds=3600)
        code = address.rsplit("=", 1)[-1]
        self.review.opened = lambda used: used == code and self.wire.tell("notifications/elicitation/complete", {"elicitationId": me})
        answer = self.wire.ask("elicitation/create", {"mode": "url", "elicitationId": me, "url": address, "message": (
            "See the changes that are waiting for you. The address works once, on this computer.")})
        return "Claude Code has shown the user the address of the review page." if (answer or {}).get("action") == "accept" else ""


def said(text, error=False):
    return dict({"content": [{"type": "text", "text": text}]}, **({"isError": True} if error else {}))


def open_browser(address):
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or os.environ.get("BROWSER")
                                                 or shutil.which("wslview")):
        return False  # no screen: what Python would open instead is a browser inside this very terminal
    try:
        return webbrowser.open(address)
    except (webbrowser.Error, OSError):
        return False
