"""A rehearsal in Claude Code or another app: Rehearse's own session, with its review page opened for the person and never told to the AI.

The AI can stage changes and ask for the page to be opened. It can't approve: the page's address goes from this program straight to
the person's browser (or, where there is no browser, into a question that the app shows to the person), it works once, and it is in no
answer, file or log.
"""
import json
import os
import re
import secrets
import shutil
import sys
import webbrowser

from app import APP, do
from rehearse import alerts, core, plans, plugins, ready
from rehearse.core import APPLIED, PENDING, SKIPPED, parse_secrets, ping_review
from rehearse.session import SAFE_METHODS, WRITE_METHODS, Session, ToolError, default_home

if APP.get("search"):  # its AI searches with a shell, which it doesn't have in a rehearsal
    from search import SPEC, Searching
else:
    SPEC, Searching = None, object
ENTER = APP["settings"]
core.WORDS.update(review="type %s in %s" % (do("review"), APP["app"]), key="enter the key you get " + ENTER, sender="enter it " + ENTER,
                  mail="Enter your mail server %s. %s: this email is kept until then" % (ENTER, "Then type " + do("review") if APP["name"] == "claude-code" else
                                                                                        "Then check again"))

# what the person entered in the plugin's settings, and the setting of Rehearse's own that it stands for
SETTINGS = {"LICENCE_KEY": "REHEARSE_LICENSE_KEY", "DATABASE": "REHEARSE_DATABASE", "SMTP_HOST": "REHEARSE_SMTP_HOST",
            "SMTP_USER": "REHEARSE_SMTP_USER", "SMTP_PASSWORD": "REHEARSE_SMTP_PASSWORD", "SMTP_FROM": "REHEARSE_SMTP_FROM"}
# where alerts go, by the service an address belongs to. Any other address gets plain JSON
LISTENERS = (("REHEARSE_NTFY_TOPIC", r"ntfy\..+"), ("REHEARSE_SLACK_WEBHOOK", r"hooks\.slack(-gov)?\.com"),
             ("REHEARSE_TEAMS_WEBHOOK", r".+\.(webhook\.office\.com|logic\.azure\.com|api\.powerplatform\.com)"), ("REHEARSE_ALERT_WEBHOOK", ".*"))

TITLES = {"read_file": "Read file", "write_file": "Write file (held back)", "copy_file": "Copy file (held back)",
          "move_file": "Move file (held back)", "edit_file": "Edit file (held back)", "list_directory": "List folder",
          "delete_file": "Delete file (held back)", "search_files": "Search the files", "sql": "Database (changes held back)", "http_read": "Read from the web",
          "http_request": "Web request (held back)", "send_email": "Email (held back)", "rehearse_status": "What is waiting",
          "run_program": "Run in a copy (changes held back)",
          "rehearse_take_back": "Take back a step of its own", "rehearse_apply_now": "Ask for approval now", "rehearse_review": "Open the review page"}
READS = ("read_file", "list_directory", "search_files", "http_read", "rehearse_status", "rehearse_review")
OUTSIDE = ("http_read", "rehearse_apply_now")  # these can reach beyond this computer while they run; what the others would send waits here

REVIEW = {"name": "rehearse_review", "inputSchema": {"type": "object", "properties": {"user_asked": {
    "type": "boolean", "description": "true only when the user has just asked to see the page"}}, "required": []}, "description": (
    "Open the review page in the user's browser. There the user sees every waiting change in full, and approves or discards it. Only the "
    "user can do that, on that page. If nothing is waiting, it says what has happened to the changes so far, and opens the page only if the "
    "user asked for it.")}
if APP["name"] != "claude-code":  # which has a place of its own for a plugin's settings
    REVIEW["inputSchema"]["properties"]["settings"] = {
        "type": "boolean", "description": "true when the user wants to see or change Rehearse's settings, which open on the same page"}


# What the person entered. It is taken out of the environment at once, so that no other program is started with it, and kept here: a start that
# fails is tried again, and must not go on without it then.
GIVEN = {name: os.environ.pop(name) for name in list(os.environ) if name.startswith("REHEARSE_PLUGIN_")}


def setting(name):
    value = GIVEN.get("REHEARSE_PLUGIN_" + name, "").strip()
    return "" if value.startswith("${") else value


def hand_on(names):
    """Hand what the person has entered to the rest of Rehearse, which looks for it in the environment."""
    for given in names:
        if setting(given):
            os.environ[SETTINGS[given]] = setting(given)
    host, _, port = os.environ.get("REHEARSE_SMTP_HOST", "").rpartition(":")
    if host and port.isdigit():  # smtp.example.com:465
        os.environ.update(REHEARSE_SMTP_HOST=host, REHEARSE_SMTP_PORT=port)


def begin(wire, can, again=None, held=None):
    """Start, or carry on with, the rehearsal in the folder that the app works in. again: the folder of a certain earlier one."""
    try:
        return _begin(wire, can, again, held)
    except SystemExit as e:  # Rehearse names its own settings, and the person knows the plugin's
        raise SystemExit(re.sub("REHEARSE_(?:NTFY_TOPIC|(?:SLACK|TEAMS|ALERT)_WEBHOOK)", "the plugin's setting Alerts",
                                str(e).replace("REHEARSE_RULES", "the plugin's setting Rules")))


def _begin(wire, can, again, held):
    where = os.path.realpath((held.folder if held else os.environ.get("CLAUDE_PROJECT_DIR")) or os.getcwd())
    if os.path.dirname(where) == where:
        raise SystemExit("rehearse: %s is open on the whole disk (%s). Open it in the folder that the job is about." % (APP["app"], where))
    servers, waits = setting("SERVERS"), setting("PAGE").startswith("Wait")
    hand_on(SETTINGS)
    for address in setting("ALERTS").split():
        host = address.split("://", 1)[-1].split("/", 1)[0].split(":")[0].lower()
        os.environ[next(name for name, whose in LISTENERS if re.fullmatch(whose, host))] = address
    rules = os.path.expanduser(setting("RULES"))
    if rules and os.environ.get("REHEARSE_RULES", rules) != rules:
        raise SystemExit("rehearse: your organization has given this computer its rules, so the plugin can't have others. Take out the file under "
                         "Rules %s" % ENTER)
    if rules and core.within(os.path.realpath(rules), where):  # with its own tools, outside a rehearsal, the AI could change them there
        raise SystemExit("rehearse: the file under Rules is in the folder that %s works in. Keep it somewhere else, such as in %s, so that "
                         "only you change your rules" % (APP["ai"], os.path.abspath(default_home())))
    if rules:
        os.environ["REHEARSE_RULES"] = rules
    one, across = ready.budget([setting("BUDGET")], "the plugin's setting Budget")
    tests, websites = setting("TESTS"), ready.websites([setting("WEBSITES")], "the plugin's setting Websites")
    if tests:
        ready.needs("tests", wait=False)
    waiting = ready.wait(setting("WAIT"), "the plugin's setting Time to change your mind")
    os.environ.setdefault("REHEARSE_NO_UPDATE_CHECK", "1")  # the app updates its plugins, so there is nothing to look for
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
                     upstream_env=envs, secret_hosts=secret_hosts, budget=one, shared_budget=across, tests=[tests], websites=websites, wait=waiting,
                     programs=not setting("PROGRAMS").startswith("Never"), watch_outside=False, held=held)


def specs(session):
    return Session.builtin_specs(session) + ([dict(SPEC)] if SPEC else [])


def described(tools):
    """Rehearse's tools as the app gets them: reading the web apart from changing something there, since only the first is real at once."""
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
        if t["name"] == "http_read" and APP.get("web_asks"):  # an address can carry something out, and this app only asks about it like this
            t["annotations"]["readOnlyHint"] = False
    return t


class Rehearsal(Session, Searching):
    opens_once = True
    raise_budget = ("raise the budget %s. Then type %s again" % (ENTER, do("review")),)

    def __init__(self, wire, can, waits=False, held=None, **kw):
        self.wire, self.can, self.waits, self._shown_for = wire, can, waits, set()  # waits: the page opens only when the person asks for it
        self.held = held
        super().__init__(**kw)

    def save_settings(self, given):
        """What the person has changed on the page. The mail server and a licence key count at once, for what is waiting already."""
        answer = self.held.save(given)
        mail = [n for n in SETTINGS if n.startswith("SMTP") and n.lower() in given]
        if "ok" in answer and mail:
            for n in mail:
                GIVEN["REHEARSE_PLUGIN_" + n] = str(given[n.lower()] or "")
                for name in (SETTINGS[n],) + (("REHEARSE_SMTP_PORT",) if n == "SMTP_HOST" else ()):
                    os.environ.pop(name, None)
            hand_on(mail)
        return answer

    def builtin_specs(self):
        return specs(self)

    def tool_specs(self):
        out = described(super().tool_specs())
        for t in out:
            if t["name"] == "run_program" and self.websites:
                t["annotations"]["openWorldHint"] = True  # what a program does on a website that the person has named is real
        return out

    def changes(self):
        return dict(super().changes(), app=APP["app"], key_how=core.WORDS["key"], **(self.held.changes() if self.held else {}))

    def leave(self):
        """Clear this rehearsal away, in which nothing was done."""
        self.review.close()
        if self.alerts:
            self.alerts.close()
        for up in list(self.upstreams.values()) + ([self.db_backend] if hasattr(self.db_backend, "close") else []):
            up.close()
        core.let_go(self.dir)
        shutil.rmtree(self.dir, ignore_errors=True)

    def _too_big(self, size, name):
        if size > self.max_file:
            raise ToolError("%s is too large for a rehearsal: the limit is %d MB" % (name, self.max_file // core.MB))

    def call(self, name, args):
        args = dict(args or {})
        if name in ("http_read", "http_request"):
            method = str(args.get("method") or ("GET" if name == "http_read" else "")).upper()
            if method not in (SAFE_METHODS if name == "http_read" else WRITE_METHODS):  # only http_read is checked by the app first
                return said("http_read is for GET, HEAD and OPTIONS, and http_request for POST, PUT, PATCH and DELETE.", True)
            if name == "http_read":
                args = {k: args[k] for k in ("url", "headers") if k in args}
            return super().call("http_request", dict(args, method=method))
        if name == "rehearse_review" and args.get("settings") is True and self.held:
            return said("Rehearse's settings are open in the user's browser. Only the user can change them, there." if self._open("#settings") else
                        "Rehearse's settings weren't opened: this computer has no browser, and the user didn't open the address that %s showed "
                        "them." % APP["app"])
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

    # other windows of the app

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
            approved = {i for g in state.get("grace") or [] for i in g["ids"]}
            n = sum(u["status"] in PENDING and u["id"] not in approved for u in state.get("units", {}).values())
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
            approved = self.waiting_to_happen()
            waiting = [u for u in sorted(self.units.values(), key=lambda u: u["n"]) if u["status"] in PENDING and u["id"] not in approved]
            listed = "\n".join("#%d %s" % (u["n"], core.visible(" ".join(self._title(u).split()))[:160]) for u in waiting)
        if not waiting:
            there = sum(n for _, n, is_open in self._others() if is_open)
            opened = asked and not there and os.environ.get("CLAUDE_CODE_ENTRYPOINT") != "sdk-cli" and self._open()  # to pair a phone there, before the first job
            return (opened + " " if opened else "") + (self.approved_and_waiting() + "\n" if approved else "") + "Nothing is waiting for the user%s." % (
                " here, but another window of %s has %d change%s waiting in this folder: %s opens them there" % (
                    APP["app"], there, "" if there == 1 else "s", do("review")) if there else "") + (
                "\n" + self._decided() if self._decided() else "")
        if os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "sdk-cli":  # claude -p: it ends with the answer, and the page would end with it
            return ("Waiting for the user:\n%s\nNothing has happened for real yet. This Claude Code ends with its answer, so the review page "
                    "isn't opened now. The changes are kept: the user can open the page by typing /rehearse:review in Claude Code, in this "
                    "folder." % listed)
        if self.waits and not asked:
            return ("Waiting for the user:\n%s\nNothing has happened for real yet. They have set Rehearse to open the review page only when they "
                    "ask for it, by typing %s. Only they can approve or discard a change, on that page." % (listed, do("review")))
        how = self._open()
        if not how:
            return ("The review page wasn't opened: this computer has no browser, and the user didn't open the address that %s showed "
                    "them. Waiting there:\n%s\nNothing has happened for real yet. The changes are kept, and %s in %s, in "
                    "this folder, asks again." % (APP["app"], listed, do("review"), APP["app"]))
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

    def _open(self, part=""):
        """Show the person the page, without telling the AI where it is. What to tell the AI, or nothing if the person has no page."""
        if open_browser(self.review.address() + part):
            return "The review page is open in the user's browser."
        if "url" not in (self.can.get("elicitation") or {}):
            return ""
        me, address = secrets.token_hex(8), self.review.address(seconds=3600)
        code, address = address.rsplit("=", 1)[-1], address + part
        self.review.opened = lambda used: used == code and self.wire.tell("notifications/elicitation/complete", {"elicitationId": me})
        answer = self.wire.ask("elicitation/create", {"mode": "url", "elicitationId": me, "url": address, "message": (
            "See the changes that are waiting for you. The address works once, on this computer.")})
        return "%s has shown the user the address of the review page." % APP["app"] if (answer or {}).get("action") == "accept" else ""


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
