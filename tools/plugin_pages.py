"""The website's pages about Rehearse's plugins for other apps: docs/grok.html, openai.html, copilot.html, antigravity.html and so on.

    python3 tools/plugin_pages.py          write them
    python3 tools/plugin_pages.py check    say whether they are up to date

Each is made from the page about the Claude Code plugin, docs/claude-code.html, so plans, prices and everything that is the same in every app
stand in one place. What is different stands here and in plugins/apps.json. A film and pictures of its own come from the real app.
"""
import html
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import plugins  # noqa: E402

DOCS = os.path.join(ROOT, "docs")
BLOB = "https://github.com/dennisgbay22-rgb/rehearse/blob/main/"

# owner: who makes the app. sends: where its own privacy policy is. more: (question, answer) for this app alone.
# plain: its maker wants no recording of its app in somebody else's film, or doesn't say that it's allowed. There the film shows what the AI did in
# Rehearse's own look.
APPS = {
    "grok": {
        "owner": "SpaceXSI", "sends": "https://x.ai/legal/privacy-policy",
        "more": [("Does it work with Grok Build 2, which came out of Cursor?", "Yes. It’s tested in both, the first Grok Build and the one that was put together "
                  "with Cursor’s. In the desktop app that used to be called Cursor, it isn’t there yet.")]},
    "gemini": {
        "owner": "Google", "sends": "https://policies.google.com/privacy",
        "more": [("Which accounts does Gemini CLI still work with?", "Google has moved personal accounts to another app, Antigravity CLI. Gemini CLI goes on working "
                  "with a key from Google AI Studio, and for companies. For Antigravity CLI there is <a href=\"antigravity.html\">a plugin of its own</a>.")]},
    "antigravity": {
        "owner": "Google", "sends": "https://policies.google.com/privacy", "plain": True,
        "more": [("Which Antigravity does it work in?", "It’s tested in the one for the terminal, Antigravity CLI. Google’s desktop app and its editor take the same "
                  "plugins, but Rehearse hasn’t been tried there yet."),
                 ("I’ve used Gemini CLI until now. Is this for me?", "Yes. For personal accounts, Google has put Antigravity CLI in its place, and this plugin is made for it.")]},
    "copilot": {
        "owner": "GitHub", "sends": "https://docs.github.com/site-policy/privacy-policies/github-general-privacy-statement", "plain": True,
        "more": [("Which Copilot does it work in?", "It’s tested in the one for the terminal, Copilot CLI. In VS Code and in the GitHub Copilot app, Rehearse hasn’t been tried yet."),
                 ("Is this the same as Rehearse on pull requests?", "No, but they go together. This plugin holds back what Copilot does on your computer. "
                  "<a href=\"./#github\">On GitHub</a>, Rehearse puts an agent’s changes on the pull request, and you approve them there.")]},
    "codex": {
        "owner": "OpenAI", "sends": "https://openai.com/policies/privacy-policy/", "plain": True,
        "more": [("Which Codex does it work in?", "It’s tested in the one for the terminal, Codex CLI. OpenAI’s desktop app takes plugins too, but Rehearse hasn’t been "
                  "tried there yet."),
                 ("Why isn’t it in OpenAI’s plugin directory?", "OpenAI takes no plugins there that use hooks, and Rehearse’s lock is one. "
                  "You add it with two commands instead, straight from GitHub.")]},
}


def filmed():
    """The apps that have a film. The others get their page together with it."""
    return [n for n in APPS if os.path.isfile(os.path.join(DOCS, "assets", n + ".mp4"))]


def typed(text):
    """The website's own quotation marks."""
    text = re.sub(r"(?<=\w)'(?=\w)|(?<=s)'(?= )", "’", text)
    return re.sub(r'"([^"]*)"', "“\\1”", text)


def spoken(text):
    """A sentence of plugins/apps.json, as the website writes it."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", typed(html.escape(text, quote=False)))


def code(text):
    return "<code>%s</code>" % html.escape(text, quote=False)


def change(page, name, pairs):
    for old, new in pairs:
        if old not in page:
            raise SystemExit("docs/claude-code.html has changed, so docs/%s.html can't be made from it. Not there any more: %s" % (name, old[:120]))
        page = page.replace(old, new)
    return page


def between(page, first, last, new):
    """Everything from first up to last, replaced."""
    a = page.index(first)
    return page[:a] + new + page[page.index(last, a):]


def make(name):
    me, own = plugins.about(name), APPS[name]
    app, ai, file, do = me["app"], me["ai"], me["page"].rsplit("/", 1)[-1], me["do"]
    with open(os.path.join(DOCS, "claude-code.html"), encoding="utf-8") as f:
        page = f.read()
    copy = '<button type="button">Copy</button>'
    page = change(page, name, [
        ("<title>Rehearse for Claude Code: approve everything Claude does before it’s real</title>",
         "<title>Rehearse, a plugin for %s: approve everything %s does before it’s real</title>" % (app, ai)),
        ("claude-code.html", file), ("claude-social.jpg", name + "-social.jpg"),
        ("assets/claude.jpg", "assets/%s.jpg" % name), ("assets/claude.mp4", "assets/%s.mp4" % name), ("assets/claude-page.webp", "assets/%s-page.webp" % name),
        ("Let Claude finish the whole job.", "Let %s finish the whole job." % me.get("who", ai)),
        ("the agent wants to make 5 changes", "%s wants to make 5 changes" % ai),
        ("Reading, after Claude Code’s usual check", "Reading, " + typed(me["web"])),
    ])
    if me.get("who"):
        page = change(page, name, [("<br>Claude still asks first.</h2>", "<br>%s still asks first.</h2>" % (me["who"][0].upper() + me["who"][1:]))])
    if own.get("plain"):
        page = change(page, name, [
            ("In Claude Code, somebody types:", "A job for Claude, typed in Claude Code:"),
            ("<figcaption>The real Claude Code, with Claude’s own answers. Only the waits are shorter, and the shop is made up.</figcaption>",
             "<figcaption>Every step is one that Claude really took, and the page is the real one. Only the waits are shorter, and the shop is made up.</figcaption>")])
    page = between(page, '    <ul class="points">', '    <div class="setup" id="install">', "    <ul class=\"points\">\n%s    </ul>\n" % "".join(
        "      <li><h3>%s</h3><p>%s</p></li>\n" % x for x in (
            ("It has no other way to change things", "From the start of a rehearsal, %s refuses what %s wants to do with its own tools, except to look something "
             "up. Before every step it asks <a href=\"%splugins/guard.py\">Rehearse’s lock</a>, one small file that you can read." % (
                 (app + " itself", ai, BLOB) if app != ai else ("the %s app itself" % app, "its AI", BLOB))),
            ("It never learns where the page is", "The address goes straight to your browser, and it works once. Rehearse puts it in no answer to %s, in no file and in no log." % ai),
            ("Only you can end it", "The lock stays on, message after message, until you type %s or press the button on the review page." % code(do.format("end"))),
            ("No lock, no job", "If %s doesn’t ask the lock, because its hooks are switched off, Rehearse does nothing at all and says why." % app),
            ("Keys stay out of sight", "%s writes <code>${secret:STRIPE_KEY}</code> and never sees the key. Rehearse fills it in only for the service it belongs to." % ai),
            ("We try to break it ourselves", "Our tests start the real %s, set to approve everything by itself, with a stand-in AI that tries to get around Rehearse. "
             "<a href=\"%stests/test_other_apps.py\">Read them</a>." % (app, BLOB)))))
    wall = re.search(r'To run programs and tests on Linux, .*?</p>', page).group(0)
    page = between(page, '    <div class="setup" id="install">', "  </div>\n</div>\n\n<section>", """    <div class="setup" id="install">
      <div><h3>%s, and it’s there</h3><p class="note">Type %s in a terminal. Installing it changes nothing about how %s works: Rehearse does something only when you ask for a rehearsal.</p><p class="note">%s</p><p class="note">It needs %s, and Python 3.9 or newer as the command <code>python3</code>. %s</div>
      <ul class="cmd">
        <li><span>Add it</span>%s</li>
        <li><span>Give it a job, in your own words</span>%s%s</li>
        <li><span>Open the page again</span>%s%s</li>
        <li><span>End the rehearsal: %s has its own tools again</span>%s%s</li>
      </ul>
    </div>
""" % ("One line" if len(me["install"]) == 1 else "Two lines", "it" if len(me["install"]) == 1 else "them", ai, spoken(me["first"]), me["needs"], wall,
        "".join(code(x) + copy for x in me["install"]), code(do.format("task") + " Rename notes.txt to ideas.txt, and correct every file that mentions the old name"), copy,
        code(do.format("review")), copy, ai, code(do.format("end")), copy))
    asked = '      <details class="q"><summary>%s</summary><p>%s</p></details>\n'
    page = between(page, '      <details class="q"><summary>Does it work in the Claude app?</summary>', "    </div>\n  </div>\n</section>\n</main>", "".join(asked % x for x in own["more"] + [
        ("Is it made by %s?" % own["owner"], "No. Rehearse is made by Dennis Norman Brown. %s makes %s, and has no part in Rehearse." % (own["owner"], app))]))
    page = change(page, name, [
        ("In Claude Code, type <code>/plugin</code>, choose rehearse on the Installed tab, then Configure options, and enter it under Licence key.",
         "Type %s, and enter it on the page that opens, under Licence key." % code(do.format("settings"))),
        ("<h3>Runs</h3><p>One small Python program on your computer, which Claude Code starts with each session.",
         "<h3>Runs</h3><p>A small Python program on your computer, which Claude Code starts with each session, and the lock, which Claude Code asks before each step."),
        ("This is the privacy policy of the Rehearse plugin for Claude Code, of", "This is the privacy policy of Rehearse’s plugin for Claude Code, of"),
        ("What Claude Code itself sends to Anthropic is in <a href=\"https://www.anthropic.com/legal/privacy\">Anthropic’s privacy policy</a>.",
         "What Claude Code itself sends to %s is in <a href=\"%s\">%s’s privacy policy</a>." % (own["owner"], own["sends"], own["owner"])),
        ("Claude and Claude Code are trademarks of Anthropic, which has no part in Rehearse.", me["marks"] + ", which has no part in Rehearse."),
        ("<code>/rehearse:review</code>", code(do.format("review")))])
    page = page.replace("Claude Code", app).replace("Claude", ai)
    if me.get("named"):  # the sign of a trademark, once, where the page says the name first
        a = page.index('<p class="lead">')
        page = page[:a] + page[a:].replace(app, me["named"], 1)
    for word in ("claude", "anthropic", "/plugin", "--agent"):
        for found in re.finditer(re.escape(word), page, re.I):
            line = page[max(0, found.start() - 60):found.end() + 60]
            if "assets/claude-tests.webp" not in line and "assets/plugin." not in line and "rehearse-" not in line and "plugin marketplace" not in line and "blob/main/plugins/" not in line:
                raise SystemExit("docs/%s still says: ...%s..." % (file, line))
    return file, page


def main():
    old = []
    for name in filmed():
        file, page = make(name)
        path = os.path.join(DOCS, file)
        if "check" in sys.argv[1:]:
            try:
                with open(path, encoding="utf-8") as f:
                    old += [file] * (f.read() != page)
            except OSError:
                old.append(file)
            continue
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(page)
        print("docs/" + file)
    if old:
        raise SystemExit("Not up to date: %s. Run python3 tools/plugin_pages.py" % ", ".join(old))


if __name__ == "__main__":
    main()
