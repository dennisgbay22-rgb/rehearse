"""Puts Rehearse's plugin for one of the other apps together: python3 tools/plugins.py grok|gemini|antigravity|copilot|codex FOLDER

Everything is made from what the Claude Code plugin has (claude-plugin/ and rehearse/), with the lock of plugins/ added and the words of
plugins/apps.json. What an app's own plugin format asks for stands here.
"""
import json
import os
import re
import shutil
import sys

import claude_plugin
from claude_plugin import OWN, PACKAGE, ROOT, write

HERE = os.path.join(ROOT, "plugins")
SITE = "https://dennisgbay22-rgb.github.io/rehearse/"
STARTS = "Rehearse this job for the user, from beginning to end."
ENDS = "The user has ended the rehearsal in this conversation."
# Codex and Grok Build 2 start Rehearse's server with only a few of the person's variables. Without these, no browser opens on Linux, and
# nothing on the internet is reached from a network with a proxy.
PASS_ON = ["REHEARSE_HOME", "BROWSER", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
           "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy", "SSL_CERT_FILE"]
MARK = ".rehearse-plugin"  # stands in a folder that this file has made, so that it may be made again


def read(*path):
    with open(os.path.join(*path), encoding="utf-8") as f:
        return f.read()


def about(name):
    me = dict(json.loads(read(HERE, "apps.json"))[name], name=name, starts=STARTS, ends=ENDS)
    me["page"] = SITE + me["page"]
    return me


def how_to_work(me):
    """What the limited agent of Claude Code is told, in this app's words."""
    text = read(OWN, "agents", "rehearsal.md").split("---\n", 2)[2].strip()
    tools, do = me["tools"], me["do"]
    for old, new in (
            ("You do the user's job as a rehearsal. What you read is real.", "What you read is real."),
            ("on a page that only the user can open.\n", "on a page that only the user can open. Until the user ends the rehearsal, %s lets you use only "
             "Rehearse's tools and those that just look something up.\n" % me["app"]),
            ("Their full names start with mcp__plugin_rehearse_rehearse__.", "Their full names start with %s.%s" % (tools.format(""), me["call"])),
            ("Glob and Grep search the real files, where your changes aren't yet.", me["search"]),
            ("To search or read, use Grep and read_file instead.", "To search or read, use %s and read_file instead." % me["finds"]),
            ("/rehearse:review", do.format("review")),
            ("/mcp in Claude Code shows why it didn't start", me["why"])):
        if old not in text:
            raise SystemExit("claude-plugin/agents/rehearsal.md doesn't say this any more: %s" % old)
        text = text.replace(old, new)
    return text


def texts(me):
    """What the AI reads for each command: {command: (what it is for, the text)}."""
    review = read(OWN, "skills", "review", "SKILL.md").split("---\n", 2)
    out = {
        "task": ("Do a job as a rehearsal. %s works through all of it, and every change (files, database, web requests, email) is held back until the "
                 "user approves it on a review page. Use this only when the user asks for a rehearsal, or asks to hold changes back until they have "
                 "looked at them." % me["ai"], "%s\n\n%s\n\n%s" % (STARTS, me["job"], how_to_work(me))),
        "review": (review[1].split("description: ", 1)[1].split("\n", 1)[0], review[2].strip()),
        "end": ("End the rehearsal in this conversation. Only the user does this, by typing the command.", (
            "%s You can use all your tools again, and what you change with them happens at once.\n\nDon't do anything else now. Tell the user in one "
            "sentence that the rehearsal has ended, and that changes which are still waiting stay on the review page until they decide." % ENDS)),
        "settings": ("Open Rehearse's settings: licence key, mail server, database, budget, rules and more. Use this when the user wants to see or change "
                     "them, or has a licence key to enter.", (
                         "Call rehearse_review with settings set to true. It opens Rehearse's settings in the user's browser. Then say so in one "
                         "sentence.\n\nOnly the user can change the settings, on that page. Never ask for a key or a password in this conversation."))}
    for what, (use, text) in out.items():
        if "Claude" in use + text or "mcp__plugin" in text:
            raise SystemExit("The text of %s still speaks of Claude" % what)
    return out


HOLDS_BACK = ("read_file", "write_file", "copy_file", "move_file", "edit_file", "list_directory", "delete_file", "sql", "http_request", "send_email",
              "run_program", "rehearse_status", "rehearse_take_back", "rehearse_apply_now", "rehearse_review")  # http_read isn't among them: what it reads from the web is real


def skills(out, me):
    """me["allows"]: how a skill says that these tools of Rehearse's need no question of the app's, where there is a way."""
    allowed = "allowed-tools: %s\n" % " ".join(me["allows"].format(t) for t in HOLDS_BACK) if me.get("allows") else ""
    for what, (use, text) in texts(me).items():
        write(os.path.join(out, "skills", what, "SKILL.md"), "---\nname: %s\ndescription: %s\n%s---\n\n%s\n" % (
            what, json.dumps(use, ensure_ascii=False), allowed if what != "end" else "", text))


def commands(out, me):
    """Gemini's commands: what the person typed goes in at {{args}}."""
    for what, (use, text) in texts(me).items():
        if "'''" in text or "!{" in text or "@{" in text:
            raise SystemExit("Gemini would read the text of %s in another way" % what)
        write(os.path.join(out, "commands", "rehearse", what + ".toml"), "description = %s\nprompt = '''\n%s\n'''\n" % (json.dumps(use, ensure_ascii=False), text))


def settings(me):
    """The settings of the Claude Code plugin, for the review page."""
    out = []
    for name, f in json.loads(read(OWN, ".claude-plugin", "plugin.json"))["userConfig"].items():
        one = {"name": name, "title": f["title"], "description": f["description"].replace("/rehearse:review", me["do"].format("review"))}
        one.update({k: f[k] for k in ("options", "default", "sensitive") if k in f})
        out.append(json.loads(json.dumps(one, ensure_ascii=False).replace("the mcpServers format that Claude uses", "the mcpServers format").replace(
            "Claude may run them in a copy", "%s may run them in a copy" % me["ai"]).replace("Whether Claude may", "Whether %s may" % me["ai"]).replace(
                "/rehearse:review", me["do"].format("review"))))
    if "Claude" in json.dumps(out):
        raise SystemExit("The settings still speak of Claude")
    return out


def guide(me):
    """The README: that of the Claude Code plugin, with what is different here."""
    text, ai, app, do = read(OWN, "README.md"), me["ai"], me["app"], me["do"]
    if not os.path.isfile(picture(me["name"])):
        text = re.sub(r"!\[[^\]]*\]\(\./review\.png\)\n\n", "", text)
    parts = text.split("\n## ")
    sections = {p.split("\n", 1)[0]: p.split("\n", 1)[1] for p in parts[1:]}
    order, lock = list(sections), "https://github.com/%s/blob/main/guard.py" % me["repository"]
    sections["Install"] = """
%s:

```
%s
```

It needs %s, and Python 3.9 or newer as the command `python3`. %s

To run programs and tests on Linux, it also needs [Bubblewrap](https://github.com/dennisgbay22-rgb/rehearse#programs-and-tests); a Mac has what it takes, and on Windows itself they can't run in a rehearsal yet.

Installing it changes nothing about how %s works. It keeps its own tools and permissions, and Rehearse does something only when you ask for a rehearsal.
""" % (me["where"], "\n".join(me["install"]), me["needs"], me["first"], ai)
    closed = "- If %s still has a terminal open from before, a rehearsal doesn't start until you have closed it with `%s`.\n" % (
        app, me["terminal"]["stop"]) if me.get("terminal") else ""
    wall, page = [x for x in sections["Why Claude can't get around it"].split("\n") if x.startswith(("- Programs and tests run behind", "- Claude can ask for the page"))]
    sections["Why Claude can't get around it"] = """
- From the moment a rehearsal starts, %s itself refuses its other tools, except those that just look something up. Before every step it asks [Rehearse's lock](%s), one small file that you can read. It does that in the mode where it approves everything by itself, too.
- The lock stays on until you end the rehearsal, by typing `%s` or with the button on the review page. %s can't end it.
- If %s doesn't ask the lock, because its hooks are switched off, Rehearse does nothing at all and says why.
%s%s
%s

Outside a rehearsal, %s works as it always does, with its own tools and %s's own questions.
""" % (app, lock, do.format("end"), ai, app, closed, wall, page, ai, app)
    settings_ = sections["Settings"].split("\n- **Licence key", 1)
    sections["Settings"] = """
None of them is needed to start. Type `%s`: they open in your browser, on Rehearse's own page, which %s never sees. A licence key and the mail server count at once, the rest from your next conversation on.

- **Licence key%s""" % (do.format("settings"), ai, settings_[1])
    out = "\n## ".join([parts[0]] + ["%s\n%s" % (name, sections[name]) for name in order])
    for old, new in (
            ("/rehearse:review", do.format("review")), ("/rehearse:task", do.format("task")),
            ("the Claude Code plugin's page", "the plugin's page"), ("claude-code.html", me["page"].rsplit("/", 1)[-1]),
            ("Type `/mcp`: it shows whether `rehearse` is connected, and why not.", "Type `%s`: it shows whether `rehearse` is connected, and why not." % me["why"].split(" ")[0]),
            ("after Claude Code's usual check or question", me["web"]),
            ("**Runs:** one small Python program", "**Runs:** a small Python program"),
            ("that is deleted when the session ends.", "that is deleted when the session ends. The lock is a second small program: %s asks it before each step of its AI, and it "
             "ends as soon as it has answered." % app),
            ("**Let Claude finish", "**Let %s finish" % me.get("who", ai)),  # some makers don't want their names in other people's headlines
            ("Files, database, web requests, email: every change waits on one page.", "A plugin for %s. Files, database, web requests, email: every change waits on one page." % me.get("named", app)),
            ("comes with a [commercial licence](COMMERCIAL.md).", "comes with a [commercial licence](COMMERCIAL.md). %s, which has no part in Rehearse." % me["marks"]),
            ("Claude Code", app), ("Claude", ai)):
        out = out.replace(old, new)
    for word in ("Claude", "/plugin", "--agent"):
        if word in out:
            raise SystemExit("The guide for %s still says %s: ...%s..." % (app, word, out[max(0, out.index(word) - 60):out.index(word) + 60]))
    return out


def js(out, name, what):
    write(os.path.join(out, *name.split("/")), json.dumps(what, indent=2, ensure_ascii=False) + "\n")


def describe(me, **more):
    return dict({"name": "rehearse", "version": claude_plugin.version(), "description": me["says"], "author": {
        "name": "Dennis Norman Brown", "email": "dennisgbay22@gmail.com", "url": SITE}, "homepage": me["page"],
        "repository": "https://github.com/" + me["repository"], "license": "PolyForm-Noncommercial-1.0.0",
        "keywords": ["approval", "review", "dry-run", "human-in-the-loop", "agent-safety"]}, **more)


def ask(root, event):
    return 'python3 "%s/guard.py" %s' % (root, event)


def grok(out, me):
    skills(out, me)
    js(out, ".grok-plugin/plugin.json", describe(me))
    js(out, ".mcp.json", {"mcpServers": {"rehearse": {"command": "python3", "args": ["${GROK_PLUGIN_ROOT}/start.py"],
                                                      "env": {n: "${%s:-}" % n for n in PASS_ON}}}})  # start.py leaves out the empty ones
    js(out, "hooks/hooks.json", {"hooks": {event: [{"hooks": [{"type": "command", "command": ask("${GROK_PLUGIN_ROOT}", what), "timeout": 20}]}]
                                           for event, what in (("UserPromptSubmit", "prompt"), ("PreToolUse", "tool"))}})


def gemini(out, me):
    commands(out, me)
    js(out, "gemini-extension.json", {"name": "rehearse", "version": claude_plugin.version(), "description": me["says"], "mcpServers": {
        "rehearse": {"command": "python3", "args": ["${extensionPath}${/}start.py"], "cwd": "${workspacePath}"}}})
    js(out, "hooks/hooks.json", {"hooks": {event: [{"hooks": [{
        "name": "rehearse-" + what, "type": "command", "command": ask("${extensionPath}", what), "timeout": 20000}]}]
        for event, what in (("BeforeAgent", "prompt"), ("BeforeTool", "tool"))}})


def antigravity(out, me):
    skills(out, me)
    os.makedirs(os.path.join(out, "assets"), exist_ok=True)
    shutil.copyfile(os.path.join(OWN, ".claude-plugin", "icon.png"), os.path.join(out, "assets", "logo.png"))
    what = describe(me, displayName="Rehearse", logo="assets/logo.png")
    what["author"] = {"name": what["author"]["name"], "url": SITE}
    js(out, "plugin.json", dict({"$schema": "https://antigravity.google/schemas/v1/plugin.json"}, **what))
    # "eager": its AI gets to see how these work at once. Otherwise it would have to look each one up in a file first
    js(out, "mcp_config.json", {"mcpServers": {"rehearse": {"command": "python3", "args": ["${PLUGIN_ROOT}/start.py"], "tools": {
        n: {"eager": True} for n in [t["name"] for t in json.loads(claude_plugin.tools(out))] + ["sql"]}}}})
    js(out, "hooks.json", {"rehearse": {  # an app that waits too long for the lock goes on without it, so there is a lot of time
        "PreInvocation": [{"type": "command", "command": "python3 ./guard.py prompt", "timeout": 120}],
        "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "python3 ./guard.py tool", "timeout": 120}]}]}})


def copilot(out, me):
    """The open format "Agent Plugins", with what only Copilot has in a folder of its own. GitHub's list of plugins takes no other."""
    schema = "https://agent-plugins.org/schemas/1.0.0/%s.schema.json"
    skills(out, me)
    shutil.copyfile(os.path.join(OWN, ".claude-plugin", "icon.png"), os.path.join(out, "icon.png"))
    js(out, "plugin.json", dict({"$schema": schema % "plugin"}, **describe(me, extensions={"com.github.copilot": {"logo": "icon.png"}})))
    js(out, ".github/plugin/marketplace.json", {"name": "rehearse", "owner": {"name": "Dennis Norman Brown", "email": "dennisgbay22@gmail.com"},
                                                "metadata": {"description": me["says"], "version": claude_plugin.version()}, "plugins": [{
                                                    "name": "rehearse", "source": "./", "description": me["says"], "version": claude_plugin.version()}]})
    js(out, "mcp.json", {"$schema": schema % "mcp", "mcpServers": {"rehearse": {"type": "stdio", "command": "python3", "args": ["${PLUGIN_ROOT}/start.py"]}}})
    js(out, "com.github.copilot/hooks/hooks.json", {"version": 1, "hooks": {event: [{
        "type": "command", "bash": ask("${PLUGIN_ROOT}", what), "powershell": ask("$env:PLUGIN_ROOT", what), "timeoutSec": 20}]
        for event, what in (("userPromptSubmitted", "prompt"), ("preToolUse", "tool"))}})


def codex(out, me):
    skills(out, me)
    js(out, ".codex-plugin/plugin.json", describe(me, skills="./skills/", mcpServers="./.mcp.json", hooks="./hooks/hooks.json", interface={
        "displayName": "Rehearse", "shortDescription": me["says"], "developerName": "Dennis Norman Brown", "category": "Productivity",
        "websiteURL": me["page"], "privacyPolicyURL": me["page"] + "#privacy", "termsOfServiceURL": "https://github.com/dennisgbay22-rgb/rehearse/blob/main/COMMERCIAL.md"}))
    js(out, ".agents/plugins/marketplace.json", {"name": "rehearse", "interface": {"displayName": "Rehearse"}, "plugins": [{
        "name": "rehearse", "source": {"source": "local", "path": "./"}, "category": "Productivity",
        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}}]})
    js(out, ".mcp.json", {"mcpServers": {"rehearse": {"command": "python3", "args": ["./start.py"], "cwd": ".", "env_vars": PASS_ON}}})
    js(out, "hooks/hooks.json", {"hooks": {event: [{"hooks": [{
        "type": "command", "statusMessage": "Rehearse's lock", "command": ask("${PLUGIN_ROOT}", what), "timeout": 20}]}]
        for event, what in (("UserPromptSubmit", "prompt"), ("PreToolUse", "tool"))}})


KINDS = {"grok": grok, "gemini": gemini, "antigravity": antigravity, "copilot": copilot, "codex": codex}


def picture(name):
    """The review page with what this app's own AI made, from its film. An app without a film yet has none."""
    return os.path.join(HERE, "pictures", name + ".png")


def build(name, out):
    out, me = os.path.abspath(out), about(name)
    kept = [n for n in (os.listdir(out) if os.path.isdir(out) else []) if n != ".git"]
    if kept and MARK not in kept:
        raise SystemExit("%s has something else in it" % out)
    for n in kept:  # a plugin that was put together before
        path = os.path.join(out, n)
        shutil.rmtree(path) if os.path.isdir(path) and not os.path.islink(path) else os.unlink(path)
    os.makedirs(os.path.join(out, "rehearse"), exist_ok=True)
    write(os.path.join(out, MARK), "%s %s\n" % (name, claude_plugin.version()))
    for n in ["__init__.py", "page.html"] + [m + ".py" for m in claude_plugin.parts()]:
        shutil.copyfile(os.path.join(PACKAGE, n), os.path.join(out, "rehearse", n))
    for n in ("app.py", "start.py", "rehearsal.py"):
        shutil.copyfile(os.path.join(OWN, n), os.path.join(out, n))
    if os.path.isfile(picture(name)):
        shutil.copyfile(picture(name), os.path.join(out, "review.png"))
    for n in ["guard.py", "held.py", "settings.py"] + (["search.py"] if me.get("search_tool") else []):
        shutil.copyfile(os.path.join(HERE, n), os.path.join(out, n))
    claude_plugin.licences(out)
    js(out, "app.json", dict({k: me[k] for k in (
        "name", "app", "ai", "do", "tool", "tools", "server", "hooks", "reads", "path", "may", "says_no", "asks", "terminal", "web_asks", "starts", "ends",
        "page") if k in me},
        **({"handed": PASS_ON} if name == "grok" else {})))
    if me.get("search_tool"):
        js(out, "app.json", dict(json.loads(read(out, "app.json")), search=True))
    js(out, "settings.json", settings(me))
    write(os.path.join(out, "README.md"), guide(me))
    KINDS[name](out, me)
    write(os.path.join(out, "tools.json"), claude_plugin.tools(out))
    return out


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in KINDS:
        raise SystemExit(__doc__)
    folder = build(sys.argv[1], sys.argv[2])
    print("Rehearse %s for %s is in %s" % (claude_plugin.version(), about(sys.argv[1])["app"], folder))
