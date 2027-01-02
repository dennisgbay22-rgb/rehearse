"""The `rehearse` command."""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import sys
import time
import webbrowser

from . import __version__
from . import budgets, plans, plugins, updates
from .core import APPLYING, PENDING, Busy, file_title, is_open, parse_secrets, ping_review, strip_password, visible
from .ready import budget as _budget, covered, governance, governed, needs, servers, wait, websites, within_plan

def _home():
    from .session import default_home
    return os.path.abspath(default_home())


def _say(msg):
    print("rehearse: " + msg, file=sys.stderr, flush=True)


def cmd_key(args):
    """Show, save or remove this computer's licence key."""
    home = _home()
    if args.key == "remove":
        print("The key was removed from this computer." if plans.forget(home) else "No key is saved on this computer.")
        return 0
    if args.key:
        plan = plans.keep(home, args.key.strip())
        if plan is None:
            from .licence import PORTAL
            print("That key isn't valid. Copy it from your customer portal again (a change of plan gives a new key): " + PORTAL)
            return 1
        print("Saved. This computer has the %s plan." % plans.called(plan) if plan != "unverified" else
              "Saved. Polar couldn't be reached to check it, so Rehearse checks it again later.")
        return 0
    from . import running
    plan = plans.current(home)
    print("Polar couldn't be reached to check this computer's key. Everything works meanwhile." if plan == "unverified" else
          "This computer has the %s plan." % plans.called(plan))
    for feature, name in (("phone", "Approving from your phone, which rings"), ("phones", "More than one phone"), ("programs", "Programs and tests without a limit"),
                          ("tests", "Nothing happens unless the tests pass"), ("websites", "Websites that programs may use"),
                          ("inside", "Nothing goes around your approval"), ("postgres", "Postgres"),
                          ("rules", "Rules and checks of your own"), ("budgets", "A budget for every agent together"), ("wait", "Time to change your mind"), ("undo", "Undo"),
                          ("grants", "Grants for a while"), ("escalation", "Escalation"), ("advice", "Advice from an AI of your own"),
                          ("policies", "Approval policies on pull requests"), ("engines", "Your own policies in OPA or Cedar"), ("alerts", "Alerts in Slack, Teams or a webhook")):
        print("  %-42s %s%s" % (name, "yes" if plans.includes(plan, feature) else "comes with %s" % plans.called(plans.NEEDS[feature]),
                                ". Until then they run %d times a day" % running.TASTE if feature == "programs" and not plans.includes(plan, feature) else ""))
    return 0


def cmd_phone(args):
    """Pair a phone that may approve for this computer, show which ones may, or take that back."""
    from . import phone, qr
    book = phone.Book(_home())
    if args.phone == "remove":
        gone = [book.remove(p["id"]) for p in book.phones()]
        for p in gone:
            phone.forget_at_relay(p["key"])
        print("%s no longer approve for this computer." % ("1 phone can" if len(gone) == 1 else "%d phones can" % len(gone)) if gone else "No phone is paired with this computer.")
        return 0
    for p in book.phones():
        print("%s, paired on %s%s" % (p["name"], time.strftime("%d %B %Y", time.localtime(p["added"])), ", gets alerts" if p.get("push") else ""))
    if args.phone is None and book.phones():
        print("`rehearse phone pair` pairs another one, and `rehearse phone remove` takes them all off.")
        return 0
    if not (sys.stdin.isatty() and sys.stdout.isatty()):  # an agent with a shell can't say yes to a phone
        raise SystemExit("rehearse: pairing a phone needs a person at the terminal")
    needs("phones" if book.phones() else "phone")
    p = phone.Pairing(book)
    print("\n%s\n\nPoint your phone's camera at this, and open the page that it finds.\nOr open this there: %s\nOr type %s at %s\nIt works once, and for five minutes." % (
        qr.in_a_terminal(qr.code(p.address)), p.address, p.typed, p.page.split("://", 1)[-1]))
    said = ""
    while p.state == "waiting":
        if p.why != said:
            said = p.why
            print(said or "Now it works.")
        time.sleep(0.3)
    if p.state == "number":
        p.answer(input("%s has read the code. Does it show %s too? [y/N] " % (p.name, p.number)).strip().lower() in ("y", "yes"))
        time.sleep(1.5)  # for what that phone is told
    print("Paired. Keep Rehearse open on this computer, and approve from there." if p.state == "done" else p.why or "Nothing was paired.")
    return 0 if p.state == "done" else 1


def cmd_passkey(args):
    """Show whose fingerprint or face a yes takes here, or end that when a device is lost."""
    from . import passkeys
    home = _home()
    try:
        with open(os.path.join(home, passkeys.FILE), encoding="utf-8") as f:
            found = [p for p in json.load(f)["passkeys"] if p.get("since")]
    except (OSError, ValueError, KeyError, TypeError):
        found = []
    if args.passkey == "remove":
        if not (sys.stdin.isatty() and sys.stdout.isatty()):  # an agent with a shell can't say that a yes takes nobody any more
            raise SystemExit("rehearse: this needs a person at the terminal")
        if not found:
            print("There is none on this computer.")
            return 0
        if input("From then on, a yes takes no fingerprint on this computer, and the review page says for a week that this was done. Type remove to go on: ").strip().lower() != "remove":
            print("Nothing was changed.")
            return 1
        passkeys.end_all(home)
        print("Done. To set one up again, press \"Fingerprint or face\" on the review page.")
        return 0
    for p in found:
        print("%s, with %s, since %s" % (p["person"], p["name"], time.strftime("%d %B %Y", time.localtime(p["added"]))))
    print("Every yes on this computer takes one of these. Lost the device? `rehearse passkey remove` ends that." if found else
          "A yes takes no passkey here. To set one up, press \"Fingerprint or face\" on the review page (rehearse review).")
    return 0


def cmd_budget(args):
    """Show or set the budget every agent on this computer shares."""
    home = _home()
    if args.budget and args.budget != ["clear"]:
        needs("budgets")
    if args.budget == ["clear"]:
        budgets.set_computer_limits(home, [])
    elif args.budget:
        try:
            found = budgets.computer_limits(home)
        except budgets.BudgetError:
            found = []
        try:
            new, seen = [], set()
            for part in ",".join(args.budget).split(","):
                name, _, value = part.partition("=")
                kind = budgets.kind_of(name)
                seen.add(kind)
                if value.strip().lower() != "off":
                    new.append((kind,) + budgets.limit(name.strip(), value))
        except ValueError as e:
            raise SystemExit("rehearse: %s" % e)
        budgets.set_computer_limits(home, [x for x in found if x[0] not in seen] + new)
    try:
        shared = budgets.for_computer(home)
        usage = shared.usage() if shared else []
    except budgets.BudgetError as e:
        raise SystemExit("rehearse: %s" % e)
    if not usage:
        print("No budget across agents is set. Set one with, for example: rehearse budget email=20/day web=100/day")
        return 0
    print("Every agent on this computer together:")
    for u in usage:
        print("  %d of %s in the last %s" % (u["used"], budgets.count(u["kind"], u["limit"]), u["period"]))
    return 0


def _says_rule(r):
    from . import alerts, rules
    if not isinstance(r, rules.Rule):
        return "lends   %s: may read %s (%s)" % (r.name, ", ".join(r.list.patterns), r.kind)
    limits = ["%s a %s" % (n if k.endswith("\nmost") else "%s %s" % (k.split("\n")[1], n), p) for k, n, p in r.limits()] if r.do == "allow" else []
    return "%s  %s%s%s%s" % ({"allow": "allows", "ask": "asks  ", "block": "blocks"}[r.do], r.name, " (%s)" % ", ".join(limits) if limits else "",
                             ", %d approvals" % r.approvals if r.approvals > 1 else "", " from " + ", ".join(r.approvers) if r.approvers else "") + "".join(
        "; after %s also %s" % (alerts.about(s), ", ".join(p)) for s, p in r.escalate or [])


def cmd_rules(args):
    """Show and check this computer's rules, or a file with rules, or see what they would have said about what agents did before."""
    from . import engines, hooks, reading, rules
    path = args.file or os.environ.get("REHEARSE_RULES") or os.path.join(_home(), rules.RULES)
    if args.file:  # before it is in force, such as in a test of the repository that holds it
        try:
            found = rules._load(args.file)
            if found is None:
                raise rules.RuleError("%s isn't there" % args.file)
            allowed = rules.read(found.pop("grants", []), True) if isinstance(found, dict) else []
            g = rules.Governance(grants=allowed, version=rules.version_of(rules._load(args.file)), **rules.settings(found, args.file, os.path.dirname(os.path.abspath(args.file))))
        except rules.RuleError as e:
            raise SystemExit("rehearse: %s" % e)
        within_plan(g)
    else:
        g = governed()
    if not g:
        print("There are no rules. Put them in %s. How to write them: https://github.com/dennisgbay22-rgb/rehearse#rules" % path)
        return 0
    if args.questions:
        for _, _, asked in _earlier():
            print("\n".join(json.dumps(q, ensure_ascii=False, sort_keys=True, default=str) for q in asked))
        return 0
    print("The rules in %s can be read. The strictest one that fits decides, and what none mentions waits for you." % path)
    if g.version:
        print("They are version %s, which stands on the receipt of everything that is approved under them." % g.version)
    for line in reading.Limits(g.reading).lines():
        print("  " + line)
    for p in g.policies:
        print("  asks    %s: %s%s" % (p.name, p.at, "" if p.enforce else ", only to try it out (enforce is false)"))
        try:
            p.ask(engines.questions(rules.facts_of("web", {"method": "POST", "url": "https://example.com/", "headers": {}, "body": {}}, "trial", {"carries": [], "outside": []}), {"reads": False}),
                  hooks.environment(()))
            print("          It answers. Its version is %s." % (p.version() or "not known, because the server doesn't say it"))
        except engines.PolicyError as e:
            raise SystemExit("rehearse: %s can't be asked: %s" % (p.name, e))
    for r in g.all() + g.to_read:
        print("  " + _says_rule(r) + (" until %s" % time.strftime("%H:%M on %d %B", time.localtime(r.until)) if r.until else ""))
        for x in r.advice() if isinstance(r, rules.Rule) else ():
            print("          Look again: %s." % x)
    if args.replay:
        _replay(g)
    return 0


def _earlier():
    """(a changeset, a change in it, what OPA or Cedar would be asked about it) for the changes that agents made before on this computer."""
    from . import engines, rules
    for _, st in _sessions(_home())[:200]:
        for u in sorted(st.get("units", {}).values(), key=lambda u: u["n"]):
            yield st, u, engines.questions(rules.facts_of(u["kind"], u["payload"], st.get("agent"), u.get("marks")), {"session": st["session"], "change": u["n"], "reads": bool(u.get("read"))})


def _replay(g):
    from . import engines, hooks, rules
    n, counts = 0, {}
    print("\nWhat they would have said about earlier changes:")
    for st, u, asked in _earlier():
        heard = []
        for p in g.policies:
            try:
                answers = p.ask(asked, hooks.environment(()))
            except engines.PolicyError as e:
                answers = e
            heard.append((p, answers, not any(q["context"]["unknown"] for q in asked)))
        v = rules.judge(g.all(), rules.facts_of(u["kind"], u["payload"], st.get("agent"), u.get("marks")), heard=heard)
        said = "block" if v.blocked else "allow" if v.allowed else "ask"
        who = v.blocked or (v.asks + v.later + v.allowed + [None])[0]
        n, counts[said] = n + 1, counts.get(said, 0) + 1
        if n <= 200:
            print("  %-5s  %s #%d %s%s" % (said, st["session"], u["n"], visible(" ".join(str(u["title"]).split()))[:70], "  (%s)" % who.name if who else ""))
            for x in v.notes:
                print("           " + x)
    print("%d change%s: %s. Limits such as `most` aren't counted here." % (n, "" if n == 1 else "s", ", ".join("%d %s" % (counts.get(k, 0), w) for k, w in (
        ("allow", "allowed"), ("ask", "waiting for a person"), ("block", "blocked")))) if n else "  There are none on this computer.")


def cmd_grant(args):
    """Let agents do something by themselves for a while, or take that back."""
    from . import events, rules
    home = _home()
    path = os.path.join(home, rules.GRANTS)
    now = time.time()
    try:
        found = [x for x in rules._load(path) or [] if rules.read([x], True)[0].until > now]
    except rules.RuleError as e:
        raise SystemExit("rehearse: %s" % e)
    if args.end:
        left = [x for x in found if args.end != "all" and x["name"] != args.end]
        if len(left) == len(found):
            raise SystemExit("rehearse: no grant is called %s" % args.end)
        _write_json(path, left)
        events.emit("grant.ended", rule=args.end, actor=events.person(via="command line"))
        print("Ended.")
        return 0
    if args.on:
        needs("grants")
        if os.environ.get("REHEARSE_RULES"):
            raise SystemExit("rehearse: your organization's rules (%s) decide what may be allowed here" % os.environ["REHEARSE_RULES"])
        if not args.time or not args.most and not args.read:
            raise SystemExit("rehearse: say for how long and how much, such as: rehearse grant email --for 2h --most 20/hour, or what may be read, such as: "
                             "rehearse grant web --read api.github.com --for 1h")
        if args.read and (args.most or args.when or args.total):
            raise SystemExit("rehearse: --read says what may be read, and has no --most, --when or --total")
        try:
            until = now + rules.duration(args.time)
            k = 1 + max([int(x["name"][6:]) for x in found if re.fullmatch(r"grant-\d+", x["name"])] or [0])
            one = {"name": args.name or "grant-%d" % k, "on": args.on.split(","), "from": time.strftime(
                "%Y-%m-%dT%H:%MZ", time.gmtime(now)), "until": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(until)), "by": events.person()["name"]}
            one.update({k: v for k, v in (("read", args.read), ("most", args.most), ("when", args.when), ("agent", args.agent), ("why", args.why)) if v})
            if args.total:
                one["total"] = dict([args.total.split("=", 1)]) if "=" in args.total else args.total
            rule = rules.read(found + [one], True)[-1]
        except rules.RuleError as e:
            raise SystemExit("rehearse: %s" % e)
        _write_json(path, found + [one])
        events.emit("grant.given", rule=rule.name, until=one["until"], reason=args.why, actor=events.person(via="command line"))
        print("Until %s, agents on this computer may do this without asking: %s." % (time.strftime("%H:%M on %d %B", time.localtime(rule.until)), _says_rule(rule)[8:]))
        for x in rule.advice() if not args.read else ():
            print("Look again: %s." % x)
        if args.read and not governance().reading:
            print("Nothing limits what agents may read here, so this changes nothing. Limits go in %s, as `reading`." % os.path.join(home, rules.RULES))
        print("%s Take it back with: rehearse grant --end %s" % ("What is never read stays so." if args.read else "A rule that asks or blocks still wins.", rule.name))
        return 0
    if not found:
        print("No grants. Give one with, for example: rehearse grant email --for 2h --most 20/hour --when \"within(domains, ['example.com'])\"")
    for x in found:
        r = rules.read([x], True)[0]
        print("%s until %s%s" % (_says_rule(r)[8:], time.strftime("%H:%M on %d %B", time.localtime(r.until)), ": " + x["why"] if x.get("why") else ""))
    return 0


def _name_for(cmd):
    last = next((p for p in reversed(cmd) if not p.startswith("-")), cmd[0])
    name = os.path.basename(last.rstrip("/\\")) or "server"
    return re.sub(r"[^A-Za-z0-9_\-]", "-", name)[:40]


def _sessions(home):
    root = os.path.join(home, "sessions")
    if not os.path.isdir(root):
        return []
    out = []
    for sid in sorted(os.listdir(root), reverse=True):
        path = os.path.join(root, sid, "state.json")
        try:
            with open(path, "rb") as f:
                out.append((os.path.join(root, sid), json.loads(f.read().decode("utf-8"))))
        except (OSError, ValueError):
            continue
    return out


def _waiting(state):
    return [u for u in state.get("units", {}).values() if u["status"] in PENDING + (APPLYING,)]


def _open(url, quiet=False):
    if not quiet:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass


def _secret_hosts(items):
    try:
        return parse_secrets(list(items or []) + [os.environ.get("REHEARSE_SECRETS", "")])
    except ValueError as e:
        raise SystemExit("rehearse: %s" % e)


def _read_json(path):
    try:
        with open(path, "rb") as f:
            return json.loads(f.read().decode("utf-8") or "{}")
    except FileNotFoundError:
        return {}
    except ValueError:
        raise SystemExit("rehearse: %s is not valid JSON; fix or move it first" % path)


def _write_json(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")


def _desktop_config():
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/Claude/claude_desktop_config.json")
    if os.name == "nt":
        return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "Claude",
                            "claude_desktop_config.json")
    return os.path.expanduser("~/.config/Claude/claude_desktop_config.json")


def cmd_setup(args):
    """Put Rehearse into an agent app, and close the agent's own way around it where the app allows."""
    from .apis import Apis
    from .services import read_rules
    here = os.path.abspath(args.dir or os.getcwd())

    def own(path):
        """A path as this app needs it: Claude Code starts Rehearse in the project, the others start it anywhere."""
        return path if args.client == "claude-code" else os.path.normpath(os.path.join(here, path))
    # what would stop Rehearse from starting is said here, where someone reads it, and not in an agent app's log
    if _budget(args.budget)[1]:
        needs("budgets")
    _secret_hosts(args.secret)
    extra = []
    for given in args.api or []:
        base, sep, path = given.partition("=") if re.match(r"https?://[^=]+=", given) else ("", "", given)
        Apis([base + sep + os.path.join(here, path)])
        extra += ["--api", base + sep + own(path)]
    if args.undo:
        read_rules(os.path.join(here, args.undo))
        extra += ["--undo", own(args.undo)]
    if args.sqlite:
        extra += ["--sqlite", own(args.sqlite)]
    if covered(args.database):  # never a password in a settings file: it goes in the entry's environment
        extra += ["--database", strip_password(args.database)]
        if strip_password(args.database) != args.database:
            print("Left the database password out of the settings; put it in PGPASSWORD in the server's env.")
    for b in args.budget:
        extra += ["--budget", b]
    if args.tests:
        needs("tests")
    for t in args.tests:
        extra += ["--tests", t]
    if wait(args.wait):
        extra += ["--wait", args.wait]
    for sec in args.secret:
        extra += ["--secret", sec]
    if args.client == "claude-code":
        mcp = os.path.join(here, ".mcp.json")
        conf = _read_json(mcp)
        conf.setdefault("mcpServers", {})["rehearse"] = {"type": "stdio", "command": "rehearse",
                                                          "args": ["serve"] + extra}
        _write_json(mcp, conf)
        settings = os.path.join(here, ".claude", "settings.json")
        st = _read_json(settings)
        perms = st.setdefault("permissions", {})
        deny = perms.setdefault("deny", [])
        blocked = ["Edit", "Write", "MultiEdit", "NotebookEdit"] + ([] if args.allow_shell else ["Bash"])
        for tool in blocked:
            if tool not in deny:
                deny.append(tool)
        allow = perms.setdefault("allow", [])
        if "mcp__rehearse" not in allow:
            allow.append("mcp__rehearse")  # staging asks nothing: you approve once, on the review page
        _write_json(settings, st)
        print("Added Rehearse to %s" % mcp)
        print("Turned off Claude Code's own %s in %s, so changes go through Rehearse" % (
            ", ".join(blocked), settings))
        print("Next: start `claude` in %s and approve the rehearse server when it asks." % here)
        print("When the agent is done, run `rehearse review`.")
        return 0
    if args.client == "cursor":
        path = os.path.join(here, ".cursor", "mcp.json")
        conf = _read_json(path)
        conf.setdefault("mcpServers", {})["rehearse"] = {"command": "rehearse",
                                                          "args": ["serve", "--workspace", here] + extra}
        _write_json(path, conf)
        print("Added Rehearse to %s" % path)
        print("Cursor's agent also has its own editing and terminal tools. Keep them on manual approval, and ask "
              "the agent to use Rehearse's tools; `rehearse review` also lists any file changed outside Rehearse.")
        return 0
    path = _desktop_config()
    conf = _read_json(path)
    if os.path.exists(path):
        with open(path, "rb") as f, open(path + ".rehearse-backup", "wb") as b:
            b.write(f.read())
    conf.setdefault("mcpServers", {})["rehearse"] = {"command": sys.executable,
                                                      "args": ["-m", "rehearse", "serve", "--workspace", here] + extra}
    _write_json(path, conf)
    print("Added Rehearse to %s%s" % (path, " (the old file is saved beside it)" if os.path.exists(
        path + ".rehearse-backup") else ""))
    if args.secret:
        print("Put each secret's value in that entry's \"env\" block.")
    print("Restart Claude Desktop, then ask it to do something in %s. Review with `rehearse review`." % here)
    return 0


def _session(args, upstream, **more):
    """A rehearsal as the options ask for it."""
    from .session import Session, workflow_run
    ups, envs = {}, {}
    if args.servers:
        ups, envs = servers(args.servers)
    if upstream:
        name = _name_for(upstream)
        ups[name] = upstream
    if not args.workspace:
        here = os.path.abspath(os.getcwd())
        if os.path.dirname(here) == here:
            raise SystemExit("rehearse: give --workspace: the current folder is %s, the whole disk" % here)
        _say("no --workspace given, so the workspace is the current folder: %s" % here)
    per_changeset, across = _budget(args.budget)
    if across:
        needs("budgets", wait=False)
    if args.tests and workflow_run():
        raise SystemExit("rehearse: --tests works where somebody approves on this computer. On a pull request, make your test workflow a required check")
    if args.tests:
        needs("tests", wait=False)
    if args.wait and workflow_run():
        raise SystemExit("rehearse: --wait works where somebody approves on this computer. On a pull request, put `wait` in .github/rehearse.json")
    waiting = wait(args.wait)
    governed(wait=False)
    return Session(**dict(dict(
        workspace=args.workspace, sqlite=args.sqlite, upstreams=ups, upstream_env=envs, budget=per_changeset, shared_budget=across, read_tools=args.read_tool,
        write_tools=args.write_tool, http=not args.no_http, email=not args.no_email, tests=args.tests, websites=websites(args.website),
        wall=args.wall or os.environ.get("REHEARSE_WALL"), new=args.new, review_port=args.port, secret_hosts=_secret_hosts(args.secret),
        database=covered(args.database or os.environ.get("REHEARSE_DATABASE") or None), plugin_args=args, undo_rules=args.undo, apis=args.api,
        max_file=args.max_file, agent=args.agent, wait=waiting), **more))


def cmd_serve(args, upstream):
    from .server import serve
    session = _session(args, upstream, programs=not args.no_run, apply_now=not args.no_apply_now)
    if args.open:
        _open(session.review.url)
    if updates.line(session.home):
        _say(updates.line(session.home))
    serve(session)
    return 0


def cmd_run(args):
    """An AI app behind the wall. It ends when the app has ended and the person is done with what waits."""
    from .inside import Inside, waiting
    from .wall import NoWall
    needs("inside")

    def ended(*_):
        raise SystemExit(1)
    for name in ("SIGTERM", "SIGHUP"):  # a closed window, for example: what the app has done until then is kept all the same
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), ended)
    session = _session(args, None, log=lambda m: None)
    again = "rehearse review" + "".join(" --secret " + shlex.quote(x) for x in args.secret)  # where a secret may go isn't saved with the changes
    try:
        it = Inside(session, [args.app] + args.arguments, asks=args.ask, forks=args.forks)
    except NoWall as e:
        raise SystemExit("rehearse: nothing was started. %s" % e)
    try:
        it.prepare()
        _say("%s works in %s of %s. Whatever it changes waits for you here%s:" % (
            it.app.title, "a copy" if (it.w.forks or 1) == 1 else "%d forks" % it.w.forks, session.root, ", once it has ended and been checked" if it.w.forks else ""))
        print("  " + session.review.url, file=sys.stderr, flush=True)
        _open(session.review.url, args.no_open)
        ran = it.run()
    except NoWall as e:
        raise SystemExit("rehearse: %s" % e)
    except KeyboardInterrupt:  # in a terminal, the app gets it and decides what it means
        left = len(waiting(session))
        _say("%s was stopped. %s" % (it.app.title, "Nothing is waiting." if not left else "%s: %s" % ("1 change is waiting" if left == 1 else "%d changes are waiting" % left, again)))
        return 130
    finally:
        it.close()
    for line in ran.said:
        _say(visible(line))
    if ran.refused_why:
        _say("nothing of this run is kept: %s" % visible(ran.refused_why))
    for name, why in sorted(it.live.others.items())[:20]:
        _say("not kept: %s (%s)" % (visible(name), why))
    closed = session.state["inside"].get("closed")
    if closed:
        _say("%s wanted to reach %s%s. If it needs that, start it with --website and the name." % (
            it.app.title, ", ".join(visible(x)[:100] for x in closed[:5]), " and %d more" % (len(closed) - 5) if len(closed) > 5 else ""))
    left = waiting(session)
    _say("%s has ended%s. %s" % (it.app.title, "" if ran.code == 0 else " (exit code %d)" % ran.code, "Nothing is waiting." if not left else
                                 "1 change is waiting:" if len(left) == 1 else "%d changes are waiting:" % len(left)))
    for c in left[:50]:
        print("  #%d %s" % (c["n"], visible(" ".join(c["title"].split()))[:150]), file=sys.stderr)
    if left and (args.no_wait or not sys.stdin.isatty()):
        _say("approve or discard them with: %s" % again)
    elif left:
        _say("approve or discard them at %s. Ctrl+C ends this. What waits is kept, and `%s` opens it again." % (session.review.url, again))
        try:
            while waiting(session) or session.state.get("grace"):
                time.sleep(0.5)
        except KeyboardInterrupt:
            print(file=sys.stderr)
    session.review.last_look()
    return ran.code if ran.code >= 0 else 128 - ran.code


def cmd_review(args):
    home = _home()
    sessions = _sessions(home)
    current = os.path.join(home, "current.json")
    dirs = []
    try:
        with open(current, "rb") as f:
            dirs.append(json.loads(f.read().decode("utf-8"))["dir"])
    except (OSError, ValueError, KeyError):
        pass
    dirs += [d for d, _ in sessions]
    for d in dirs:
        info = ping_review(d)
        if info:
            print(info["url"])
            _open(info["url"], args.no_open)
            return 0
    target = next((d for d, st in sessions if _waiting(st)), None)
    if target is None:
        print("Nothing is waiting for review.")
        return 0
    from .session import Session
    envs = servers(args.servers)[1] if args.servers else {}
    until = time.time() + 20
    while True:
        try:
            session = Session(home=home, session_dir=target, upstream_env=envs, review_port=args.port,
                              log=lambda m: None, secret_hosts=_secret_hosts(args.secret), plugin_args=args)
            break
        except Busy:  # another Rehearse has it open, and is only too busy to answer. Two pages for one rehearsal would know nothing of each other
            info = ping_review(target, timeout=5)
            if info:
                print(info["url"])
                _open(info["url"], args.no_open)
                return 0
            if time.time() > until:
                print("Another Rehearse has this rehearsal open, and doesn't answer. Close the app that it belongs to, or wait a moment, and try again.", file=sys.stderr)
                return 1
            time.sleep(0.2)
    print("Reviewing %s" % target)
    print(session.review.url)
    if updates.line(session.home):
        print(updates.line(session.home))
    print("Press Ctrl+C when you are done.")
    _open(session.review.url, args.no_open)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print()
    return 0


def cmd_status(args):
    sessions = _sessions(_home())
    target = next(((d, st) for d, st in sessions if _waiting(st)), None)
    if target is None:
        print("Nothing is waiting for review.")
        return 0
    d, st = target
    units = sorted(_waiting(st), key=lambda u: u["n"])
    print("%d change%s waiting in %s (workspace %s):" % (len(units), "" if len(units) == 1 else "s", st["session"],
                                                       st["workspace"]))
    for u in units:
        title = u["title"]
        if u["kind"] == "file":
            title = file_title(u["payload"])
        elif u["kind"] == "db":
            n = sum(1 for x in u["payload"]["statements"] if x["kind"] == "write")
            title = "Database: %d change%s in one transaction" % (n, "" if n == 1 else "s")
        print("  #%-3d %-6s %-9s %s" % (u["n"], u["kind"], u["status"], visible(" ".join(title.split()))[:100]))
    print("Run `rehearse review` to see and approve them.")
    return 0


def cmd_sessions(args):
    sessions = _sessions(_home())
    if not sessions:
        print("No sessions yet.")
        return 0
    for d, st in sessions:
        counts = {}
        for u in st.get("units", {}).values():
            counts[u["status"]] = counts.get(u["status"], 0) + 1
        live = " (open now)" if is_open(d) else ""
        summary = ", ".join("%d %s" % (n, s) for s, n in sorted(counts.items())) or "empty"
        print("%s  %s  %s%s" % (st["session"], summary, st.get("workspace", ""), live))
    return 0


def cmd_clean(args):
    cutoff = time.time() - args.keep_days * 86400
    removed = 0
    for d, st in _sessions(_home()):
        if _waiting(st) or is_open(d):
            continue
        if os.path.getmtime(os.path.join(d, "state.json")) > cutoff:
            continue
        shutil.rmtree(d)
        removed += 1
    print("Removed %d finished session%s older than %d day%s." % (
        removed, "" if removed == 1 else "s", args.keep_days, "" if args.keep_days == 1 else "s"))
    return 0


def _rehearsal_options(p):
    """What any rehearsal can be asked for, whichever command begins it."""
    p.add_argument("--workspace", "-w", help="the folder the agent may read and change (default: the current one)")
    p.add_argument("--sqlite", help="a SQLite database the agent may query and change")
    p.add_argument("--database", metavar="URL",
                   help="a database URL (sqlite:///file.db, or postgres://... with the Pro plan and up). The password "
                        "comes from the URL or PGPASSWORD, and is never stored")
    p.add_argument("--servers", help="a JSON file of MCP servers to stand in front of (the mcpServers format)")
    p.add_argument("--budget", action="append", default=[], metavar="KIND=N",
                   help="most changes per changeset, such as email=5 or web=20 (files, sql, web, email, tools); "
                        "with a period, such as email=20/day, most that may really happen across every agent on "
                        "this computer (see `rehearse budget`)")
    p.add_argument("--read-tool", action="append", default=[], metavar="NAME",
                   help="treat this other-server tool as read-only (its calls happen for real)")
    p.add_argument("--write-tool", action="append", default=[], metavar="NAME",
                   help="treat this other-server tool as one that changes things (its calls are staged)")
    p.add_argument("--max-file", metavar="MB", type=float, help="the largest file the agent may stage (default 100 MB)")
    p.add_argument("--api", metavar="FILE", action="append",
                   help="a service's OpenAPI 3 description; requests to it are checked against it before they are staged "
                        "(repeatable; URL=FILE when the file doesn't say where the service is)")
    p.add_argument("--undo", metavar="FILE",
                   help="a JSON list of how to undo actions of your own services and tools")
    p.add_argument("--agent", metavar="NAME", help="what this agent is called, for rules that are only for some agents")
    p.add_argument("--no-http", action="store_true", help="don't offer the http_request tool")
    p.add_argument("--no-email", action="store_true", help="don't offer the send_email tool")
    p.add_argument("--tests", action="append", default=[], metavar="COMMAND",
                   help="tests that must pass, such as \"npm test\": they run on exactly the changes you ticked, and nothing happens if they fail (Pro plan and up)")
    p.add_argument("--wait", metavar="TIME",
                   help="time to change your mind, such as 10m: what can't be taken back, such as an email, waits that long after you approved it, and you can still "
                        "stop it (Team plan and up)")
    p.add_argument("--website", action="append", default=[], metavar="HOST",
                   help="a website that programs in a rehearsal may reach over https, such as registry.npmjs.org or *.pythonhosted.org. What they do there is "
                        "real at once (Pro plan and up)")
    p.add_argument("--wall", metavar="COMMAND",
                   help="another wall than Rehearse's own, for programs, tests and `rehearse run`: the command of one that keeps to the contract in "
                        "rehearse/walls.py. What they change waits for you, whichever wall it is")
    p.add_argument("--port", type=int, default=0, help="the review page's port (default: any free port)")
    p.add_argument("--new", action="store_true", help="start a new changeset instead of resuming a waiting one")
    p.add_argument("--secret", action="append", default=[], metavar="NAME@HOST",
                   help="let the agent use ${secret:NAME} for this host only (value from the environment variable)")


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:  # lines appear at once, also through a pipe (the MCP channel uses the binary layer); a folder name
            # the output can't show (Japanese on a Windows pipe, say) is written as an escape instead of a crash
            stream.reconfigure(line_buffering=True, errors="backslashreplace")
        except (AttributeError, ValueError, OSError):
            pass
    argv = list(sys.argv[1:] if argv is None else argv)
    upstream = None
    if "--" in argv and argv[0] != "run":  # what comes after the app's name there is the app's own
        i = argv.index("--")
        upstream, argv = argv[i + 1:], argv[:i]
    parser = argparse.ArgumentParser(
        prog="rehearse",
        description="A dress rehearsal for everything your AI agent does: its changes are staged, you review "
                    "them, and only what you approve happens, exactly once.")
    plans.use_saved(_home())
    api = plugins.load()
    parser.add_argument("--version", action="version", version="rehearse " + __version__ + (
        " (with %s)" % ", ".join(api.names) if api.names else ""))
    sub = parser.add_subparsers(dest="cmd")

    s = sub.add_parser("serve", help="run as an MCP server (your agent app starts this)",
                       description="Run as an MCP server over stdio. Put another server's command after -- to "
                                   "stand in front of it.")
    _rehearsal_options(s)
    s.add_argument("--no-run", action="store_true", help="don't offer the run_program tool, which runs programs and tests in a walled-off copy of the workspace")
    s.add_argument("--open", action="store_true", help="open the review page when it starts")
    s.add_argument("--no-apply-now", action="store_true",
                   help="don't offer rehearse_apply_now (for runs with nobody watching, such as CI)")

    rn = sub.add_parser("run", help="run an AI app behind a wall, so that it can't go around your approval",
                        description="Run an AI app, such as claude or codex, in a copy of your folder behind a wall. It works there with all its own tools, and whatever it "
                                    "changes waits for your yes on the review page. It reaches its own AI, Rehearse's tools and the websites that you name, and nothing else. "
                                    "These options go before the app's name; what comes after it is the app's own. With the Pro plan and up.")
    _rehearsal_options(rn)
    rn.add_argument("--ask", action="store_true", help="let the app go on asking before each step. Otherwise it doesn't, because nothing it does there is real")
    rn.add_argument("--forks", type=int, metavar="N", help="for a wall that can do it (--wall): run the app N times at once, each time in a fork of its own. Only what "
                                                           "the one that the wall chooses has changed waits for you")
    rn.add_argument("--no-open", action="store_true", help="don't open the review page in a browser")
    rn.add_argument("--no-wait", action="store_true", help="end when the app ends, also while changes wait")
    rn.add_argument("app", help="the app's command, such as claude")
    rn.add_argument("arguments", nargs=argparse.REMAINDER, help="what the app is started with")

    st = sub.add_parser("setup", help="add Rehearse to Claude Code, Cursor or Claude Desktop",
                        description="Add Rehearse to an agent app. For Claude Code it also turns off the agent's own "
                                    "file and shell tools in this project, so every change goes through Rehearse.")
    st.add_argument("client", choices=["claude-code", "cursor", "claude-desktop"])
    st.add_argument("--dir", help="the project folder (default: the current one)")
    st.add_argument("--sqlite", help="a SQLite database the agent may query and change")
    st.add_argument("--database", metavar="URL", help="a database URL (see rehearse serve --help)")
    st.add_argument("--budget", action="append", default=[], metavar="KIND=N")
    st.add_argument("--tests", action="append", default=[], metavar="COMMAND", help="tests that must pass before anything happens, such as \"npm test\"")
    st.add_argument("--wait", metavar="TIME", help="time to change your mind after an approval, such as 10m (see rehearse serve --help)")
    st.add_argument("--secret", action="append", default=[], metavar="NAME@HOST")
    st.add_argument("--api", action="append", metavar="FILE", help="a service's OpenAPI 3 description (see rehearse serve --help)")
    st.add_argument("--undo", metavar="FILE", help="how to undo actions of your own services (see rehearse serve --help)")
    st.add_argument("--allow-shell", action="store_true", help="Claude Code: keep its shell tool on")

    r = sub.add_parser("review", help="open the review page")
    r.add_argument("--no-open", action="store_true", help="print the address instead of opening a browser")
    r.add_argument("--port", type=int, default=0)
    r.add_argument("--servers", help="the same servers file given to serve, if tool actions need their settings")
    r.add_argument("--secret", action="append", default=[], metavar="NAME@HOST", help="the same as given to serve or run, if a web request needs it")

    b = sub.add_parser("budget", help="show or set how much every agent on this computer may do together",
                       description="Show what every agent on this computer has really done against the budget they "
                                   "share, or set it. Checked when you approve. Set KIND=off to remove one, or "
                                   "`rehearse budget clear` to remove them all.")
    b.add_argument("budget", nargs="*", metavar="KIND=N/PERIOD",
                   help="such as email=20/day, web=100/week or sql=50/hour")
    k = sub.add_parser("key", help="show or save this computer's licence key",
                       description="Save the licence key from your customer portal, for the features of a paid plan on this "
                                   "computer. Without a key it shows which plan this computer has. `rehearse key remove` "
                                   "takes the key away.")
    k.add_argument("key", nargs="?", help="the key, or remove")
    ph = sub.add_parser("phone", help="approve from your phone",
                        description="Pair your phone with this computer. It opens the review page wherever you are, for as long as Rehearse is open here. "
                                    "Everything between the two is sealed, so nobody on the way can read it. With the Pro plan and up; more than one phone with Team.")
    ph.add_argument("phone", nargs="?", choices=("pair", "remove"), help="pair one more, or take them all off")
    pk = sub.add_parser("passkey", help="approve with your fingerprint or your face",
                        description="Shows whose fingerprint or face a yes takes on this computer. It is set up on the review page. A lost device is taken off here.")
    pk.add_argument("passkey", nargs="?", choices=("remove",), help="a yes takes none of them any more, for when a device is lost")
    ru = sub.add_parser("rules", help="show and check this computer's rules",
                        description="Show and check the rules in rules.json in your Rehearse home, or in a file before it is in force.")
    ru.add_argument("file", nargs="?", metavar="FILE", help="check this file instead. It ends with 1 if the rules in it can't be used")
    ru.add_argument("--replay", action="store_true", help="also show what they would have said about earlier changes on this computer")
    ru.add_argument("--questions", action="store_true", help="only print what OPA or Cedar would be asked about those, one in each line, to test a policy with")
    gr = sub.add_parser("grant", help="let agents do something by themselves for a while",
                        description="Let agents on this computer do something without asking, for a limited time and a limited number. "
                                    "Without arguments it lists what is granted. Rules that ask or block still win.")
    gr.add_argument("on", nargs="?", metavar="KIND", help="files, sql, web, email or tools (several with commas)")
    gr.add_argument("--for", dest="time", metavar="TIME", help="such as 30m, 2h or 1d")
    gr.add_argument("--most", metavar="N/PERIOD", help="such as 20/hour")
    gr.add_argument("--read", metavar="WHAT", action="append", help="let agents read this for a while, where your rules limit what they may read: a file or a folder, a "
                                                                    "table, a website or a tool")
    gr.add_argument("--total", metavar="FIELD=N/PERIOD", help="such as args.amount=50000/day")
    gr.add_argument("--when", metavar="CONDITION", help="such as \"within(domains, ['example.com'])\"")
    gr.add_argument("--agent", metavar="NAME", help="only for the agent that is started with this --agent")
    gr.add_argument("--why", metavar="TEXT")
    gr.add_argument("--name")
    gr.add_argument("--end", metavar="NAME", help="take a grant back (or: all)")
    sub.add_parser("status", help="list the changes waiting for review")
    sub.add_parser("sessions", help="list changesets")
    c = sub.add_parser("clean", help="delete finished changesets")
    c.add_argument("--keep-days", type=int, default=7)

    g = sub.add_parser("github", help="Rehearse on GitHub pull requests (inside GitHub Actions)",
                       description="publish: post the agent's changeset on its pull request. run: react to pull "
                                   "request comments and reviews (/rehearse apply and friends). init: add the "
                                   "workflow to this repository.")
    g.add_argument("mode", choices=["publish", "run", "init", "demo-agent"])

    d = sub.add_parser("demo", help="try Rehearse in two minutes with a made-up task")
    d.add_argument("--no-open", action="store_true")
    d.add_argument("--dir", help="where to put the demo (default: a new folder in your Rehearse home)")

    for fn in api.option_hooks:
        for name, p in (("serve", s), ("run", rn), ("review", r), ("setup", st), ("github", g)):
            fn(name, p)
    for name, (help_text, setup, _) in sorted(api.commands.items()):
        setup(sub.add_parser(name, help=help_text))

    args = parser.parse_args(argv)
    args.upstream = upstream  # what comes after --, for a plugin's command
    if args.cmd in api.commands:
        return api.commands[args.cmd][2](args) or 0
    if upstream and args.cmd != "serve":
        parser.error("a command after -- is only for `rehearse serve`")
    if args.cmd == "serve":
        return cmd_serve(args, upstream)
    if args.cmd == "run":
        return cmd_run(args)
    if args.cmd == "review":
        return cmd_review(args)
    if args.cmd == "setup":
        return cmd_setup(args)
    if args.cmd == "github":
        from .github import main as github_main
        return github_main(args.mode)
    if args.cmd == "budget":
        return cmd_budget(args)
    if args.cmd == "key":
        return cmd_key(args)
    if args.cmd == "phone":
        return cmd_phone(args)
    if args.cmd == "passkey":
        return cmd_passkey(args)
    if args.cmd == "rules":
        return cmd_rules(args)
    if args.cmd == "grant":
        return cmd_grant(args)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "sessions":
        return cmd_sessions(args)
    if args.cmd == "clean":
        return cmd_clean(args)
    if args.cmd == "demo":
        from .demo import run
        return run(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
