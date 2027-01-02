<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.png">
  <img src="docs/assets/logo-light.png" alt="Rehearse" width="380">
</picture>

**Let AI agents do the work. Approve it before it's real.**

<a href="https://dennisgbay22-rgb.github.io/rehearse/"><img src="docs/assets/card-website.png" alt="Visit the website" width="32%"></a>
<a href="https://dennisgbay22-rgb.github.io/rehearse/demo.html"><img src="docs/assets/card-demo.png" alt="Try the live demo" width="32%"></a>
<a href="https://github.com/dennisgbay22-rgb/rehearse/discussions"><img src="docs/assets/card-ask.png" alt="Ask us a question" width="32%"></a>

**Plugins for your AI**

<a href="https://dennisgbay22-rgb.github.io/rehearse/claude-code.html"><img src="docs/assets/card-claude-code.png" alt="The plugin for Claude Code" width="32%"></a>
<a href="https://dennisgbay22-rgb.github.io/rehearse/grok.html"><img src="docs/assets/card-grok-build.png" alt="The plugin for Grok Build" width="32%"></a>
<a href="https://dennisgbay22-rgb.github.io/rehearse/openai.html"><img src="docs/assets/card-codex.png" alt="The plugin for Codex" width="32%"></a>
<a href="https://dennisgbay22-rgb.github.io/rehearse/copilot.html"><img src="docs/assets/card-copilot-cli.png" alt="The plugin for Copilot CLI" width="32%"></a>
<a href="https://dennisgbay22-rgb.github.io/rehearse/antigravity.html"><img src="docs/assets/card-antigravity.png" alt="The plugin for Antigravity CLI" width="32%"></a>
<a href="https://dennisgbay22-rgb.github.io/rehearse/#phone"><img src="docs/assets/card-phone.png" alt="Approve from your phone" width="32%"></a>

[![tests](https://img.shields.io/github/actions/workflow/status/dennisgbay22-rgb/rehearse/test.yml?branch=main&label=tests&labelColor=14231D&color=137347)](https://github.com/dennisgbay22-rgb/rehearse/actions/workflows/test.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-137347?labelColor=14231D)](#try-it-in-two-minutes)
[![Linux, macOS and Windows](https://img.shields.io/badge/runs%20on-Linux%20%7C%20macOS%20%7C%20Windows-137347?labelColor=14231D)](#tests)
[![No dependencies](https://img.shields.io/badge/dependencies-none-137347?labelColor=14231D)](pyproject.toml#L22)<br>
[![MCP server](https://img.shields.io/badge/MCP-server-137347?labelColor=14231D)](#use-it-with-your-agent)
[![GitHub Action](https://img.shields.io/badge/GitHub-Action-137347?labelColor=14231D)](https://github.com/marketplace/actions/rehearse-approve-ai-agent-changes)
[![Licence](https://img.shields.io/badge/licence-PolyForm%20Noncommercial-137347?labelColor=14231D)](LICENCE.md)
[![Listed on mcpservers.org](https://img.shields.io/badge/listed%20on-mcpservers.org-137347?labelColor=14231D)](https://mcpservers.org/servers/dennisgbay22-rgb/rehearse)

[All&nbsp;it&nbsp;does](#all-that-rehearse-does) |
[On&nbsp;your&nbsp;phone](#approve-from-your-phone) |
[Install](#try-it-in-two-minutes) |
[Pull&nbsp;requests](#on-github-pull-requests) |
[Pricing](#pricing)

</div>

<div align="center">

<a href="https://dennisgbay22-rgb.github.io/rehearse/demo.html"><picture><source type="video/mp4" srcset="docs/assets/live.gif"><source type="image/avif" srcset="docs/assets/live.avif"><img src="docs/assets/live.gif" width="760" alt="A recording of the live demo. The task: Alan paid for shipping twice, repair invoice.py, run its tests, and write him a kind email. A real AI runs the tests, which fail, repairs one line of code, and runs them again until they pass. Then it writes to Alan that his shipping charge has been refunded, though nobody refunded anything. The email is unticked. The tests run once more on what is left, and only the repair is applied."></picture></a>

<sub>**The code was right. The email wasn't.** The AI repaired the invoices and tested them. Then it told Alan that he got his money back, and nobody gave it to him.<br>
Its own work in the [live demo](https://dennisgbay22-rgb.github.io/rehearse/demo.html), with only the waits shortened. The email never went out. The repair went in.</sub>

</div>

Your agent edits files, runs the tests, updates the database, calls Stripe and drafts the customer's email. With Rehearse it all
happens in a **dress rehearsal** first: the agent sees its work as done, nothing real has changed, and you get **one
changeset** to approve, on a local page or on the pull request. Tick what should happen. Rehearse checks that nothing
moved underneath, then does exactly that, **once, in the right order**. Reject it, and nothing ever happened.

|  | Approval popups | Dry-run sandboxes | **Rehearse** |
|---|---|---|---|
| The agent keeps working | ❌ stops at every call | ✅ | ✅ |
| You approve the whole job at once | ❌ one popup per call | nothing to approve | ✅ one changeset |
| What you approved happens | ✅ | ❌ the work is thrown away | ✅ exactly once |
| Results that don't exist yet (a new ticket's link) | the agent waits | ❌ faked | ✅ real, filled in at approval |
| The agent tests its own work | ✅ on your real files | ✅ | ✅ in a copy that has its changes in it |
| Checks nothing moved before applying | ❌ | ❌ | ✅ replays and compares |
| Setup | per tool | containers or VMs | ✅ one command |

## All that Rehearse does

| | |
|---|---|
| **Where your AI works** | [Claude Code](#in-claude-code), [Grok Build](#in-grok-build), [Codex](#in-codex), [Copilot CLI](#in-copilot-cli) and [Antigravity CLI](#in-antigravity-cli) with a plugin, Cursor and Claude Desktop [with one command](#use-it-with-your-agent), any app that uses MCP tools, and [GitHub pull requests](#on-github-pull-requests) |
| **What waits for your yes** | [Files](#files-and-email) of any kind, [web requests and APIs](#what-happens-to-each-kind-of-change), email, SQLite and [Postgres](#postgres), your other tools, and whatever [programs and tests](#programs-and-tests) change |
| **What can't get past you** | Your AI app itself, if you start it with [`rehearse run`](#nothing-goes-around-your-approval): all its tools work in a copy of your project, and there is no way around your yes |
| **How you decide** | On one page, [on your phone](#approve-from-your-phone) or on the pull request, [with your fingerprint or your face](#with-your-fingerprint-or-your-face), with ["what if"](#how-it-works), [approval policies](#approval-policies), [a second opinion](#rules) from an AI of your own, and escalation when nobody answers |
| **What you needn't look at** | What your [rules](#rules) let through or block, or your company's own policies in [OPA and Cedar](#opa-and-cedar), inside a [budget](#budgets) for all agents, or with a grant for a while. [Slack, Teams or a webhook](#alerts) tells you when something needs you |
| **What stays where it is** | [A key that the agent has read](#what-the-agent-may-read) leaves only with your yes, and there can be files, tables, websites and tools that it may not read at all |
| **After your yes** | [One more look](#more-than-an-approval-button), then everything in the right order, once, and on record. Your tests can have to [pass first](#programs-and-tests), what can't be taken back can [wait a while](#time-to-change-your-mind), and the rest can be [undone](#undo) |
| **For your company** | [Your own sign-in](#rehearse-enterprise), an audit trail for your SIEM, and all of it inside your network |

[See it all light up](https://dennisgbay22-rgb.github.io/rehearse/#features), plan by plan, on the website. [Which plan has what](#pricing) is in a table below.

## More than an approval button

Holding a change back is the easy part. The work is in making sure that what you approved is still right when it happens, that it
happens once, and that nothing else does. These are the decisions behind that. Each one has tests that hold Rehearse to it, and
they run on every push.

- **Approval doesn't trust the rehearsal.** Everything the agent read is read again at that moment. Web pages and tools are read
  twice, so that a clock isn't mistaken for a change. If anything really moved, nothing happens and you see what it was.
  <sub>[`TheWorldMovedMeanwhile`](tests/test_rehearse.py)</sub>
- **The database is replayed inside one transaction.** Every answer is compared with the one the agent worked from: the rows it read
  and the rows it changed. One difference, and nothing is committed.
  <sub>[`TheWorldMovedMeanwhile`](tests/test_rehearse.py), [`test_postgres.py`](tests/test_postgres.py)</sub>
- **Every file must still be the version the agent started from,** or it isn't touched. Nobody's work is written over.
  <sub>[`TheWorldMovedMeanwhile`](tests/test_rehearse.py)</sub>
- **"It failed" and "it may have happened" are different answers.** When a connection breaks after a request went out, you're told
  that it may have happened, not that it failed. A retry carries the same `Idempotency-Key`, so a service that honours it won't do it
  twice. Postgres is asked whether the commit went through.
  <sub>[`FailedOrUnknown`, `CrashRecovery`](tests/test_rehearse.py), [`CutOff`](tests/test_postgres.py)</sub>
- **Every secret is bound to the hosts it may go to.** The agent never sees the value. It travels over HTTPS, it never follows a
  redirect to another site, and it's masked in whatever comes back.
  <sub>[`SecretsStayHome`, `OtherServersAndSecrets`](tests/test_security.py)</sub>
- **Another key that the agent comes across leaves only with your yes,** also in a request that only reads, and also in disguise: base64, hex, backwards, or with dots in between.
  <sub>[`AKeyLeavesOnlyWithAYes`](tests/test_reading.py)</sub>
- **A yes can take your finger or your face.** What the device then signs is exactly what you ticked, as it stood on the screen. It's good for that, once, and for nothing else.
  <sub>[`test_passkeys.py`](tests/test_passkeys.py)</sub>
- **Programs run behind a wall that the operating system builds.** They see a copy of the project and the tools they need, and no key, no other project and no
  network. If the wall can't be built, nothing runs. And what a program leaves in the copy is never trusted: no link in it is followed.
  <sub>[`Attacks`, `Tricks`](tests/test_running.py)</sub>
- **The security tests attack it.** They try to get secrets out. And they try to get something applied that nobody approved, with an
  unticked box, a stranger's comment, a change made after you looked, a branch that was tampered with, and two approvals at the same
  moment. <sub>[`test_security.py`](tests/test_security.py)</sub>

Every step is put on record before it happens and again afterwards, with who approved it, and under which version of your [rules](#rules).

## Try it in two minutes

```
pipx install git+https://github.com/dennisgbay22-rgb/rehearse@v1
rehearse demo
```

A scripted agent works through a made-up support task against a pretend helpdesk on your own computer: refund a
customer, email her the case link, update the notes and the shop database, and tell the manager only if the refund is
over $100. It also repairs the program that writes the invoices, and tests it in the rehearsal. Then the review page opens. Untick the ticket and watch everything that uses it untick too. Edit the
notes before you approve and watch Rehearse stop. Apply, and watch the placeholders turn into the real ticket link
and refund number. Nothing leaves your computer.

To update later, run `pipx upgrade rehearse`. `@v1` is the tested release: the same version GitHub Action users
get. `@v0`, its name before 1.0, leads to the same one. Rehearse looks for a newer release at most once a day (one request to GitHub) and says so in one line on the
review page and in the terminal. It never installs anything itself. `REHEARSE_NO_UPDATE_CHECK=1` turns the look
off; it's off on CI, and with a signed Enterprise licence.

No Python handy? [The live demo](https://dennisgbay22-rgb.github.io/rehearse/demo.html) runs Rehearse itself in
your browser, in a made-up shop. Give a live AI agent a task there, let it run the tests, and approve what it wants to do.

## Plugins

<a href="https://dennisgbay22-rgb.github.io/rehearse/plugins.html"><img src="docs/assets/claude-social.jpg" alt="Let Claude finish the whole job. Then decide if it happened. Rehearse for Claude Code" width="760"></a>

Type one command and a job, in your own words. The AI does all of it and runs your tests in a copy until they pass, and every change waits on the
review page until you say yes. The AI can't say yes itself: until the rehearsal ends, it has only Rehearse's tools and those that look something up,
and the page's address goes straight to your browser. Outside a rehearsal, everything works as it always does. All it needs is Python 3.9 or newer.

### In Claude Code

```
/plugin marketplace add dennisgbay22-rgb/rehearse-plugin
/plugin install rehearse@rehearse
```

Then type `/rehearse:task` and the job. [See it at work in Claude Code](https://dennisgbay22-rgb.github.io/rehearse/claude-code.html)

### In Grok Build

```
grok plugin install dennisgbay22-rgb/rehearse-for-grok --trust
```

Then type `/rehearse:task` and the job. [See it at work in Grok Build](https://dennisgbay22-rgb.github.io/rehearse/grok.html)

### In Codex

```
codex plugin marketplace add dennisgbay22-rgb/rehearse-for-codex
codex plugin add rehearse@rehearse
```

Then type `$rehearse:task` and the job. [See it at work in Codex](https://dennisgbay22-rgb.github.io/rehearse/openai.html)

### In Copilot CLI

```
copilot plugin marketplace add dennisgbay22-rgb/rehearse-for-copilot
copilot plugin install rehearse@rehearse
```

Then type `/rehearse:task` and the job. [See it at work in Copilot CLI](https://dennisgbay22-rgb.github.io/rehearse/copilot.html)

### In Antigravity CLI

```
agy plugin install https://github.com/dennisgbay22-rgb/rehearse-for-antigravity
```

Then type `/rehearse:task` and the job. [See it at work in Antigravity CLI](https://dennisgbay22-rgb.github.io/rehearse/antigravity.html)

## Use it with your agent

In other apps, and for a whole project in Claude Code, add Rehearse as a tool server. It needs the command from
[above](#try-it-in-two-minutes).

```
rehearse setup claude-code       # in your project: adds Rehearse, and turns off Claude Code's own file and shell tools
rehearse setup claude-desktop    # adds Rehearse to Claude Desktop for the current folder
rehearse setup cursor            # adds Rehearse to this project in Cursor, now called the Grok Build desktop app
```

Add `--sqlite app.db`, `--secret STRIPE_KEY@api.stripe.com`, `--api stripe.json`, `--budget email=10`, `--wait 10m` or `--tests "npm test"` to any of them.
Then ask your agent to do something, and when it's done run `rehearse review`.

Or by hand, for any app that uses MCP tools:

```json
{
  "mcpServers": {
    "rehearse": {
      "command": "rehearse",
      "args": ["serve", "--workspace", "/path/to/project", "--sqlite", "/path/to/app.db"]
    }
  }
}
```

**In front of servers you already use.** Put a server's own command after `--`, or list several in a file in the
usual `mcpServers` format and run `rehearse serve --servers servers.json`. Their read tools run for real; everything
else is staged. Secrets bound with `--secret` aren't handed on to them: what a server needs goes in its own `env`.

```
rehearse serve --workspace ~/project -- npx -y @modelcontextprotocol/server-github
```

> [!IMPORTANT]
> Rehearse only sees what goes through it. If your agent also has its own file or shell tools, turn them off for
> rehearsed work (`rehearse setup claude-code` does it for Claude Code), or start it with [`rehearse run`](#nothing-goes-around-your-approval).
> At review, Rehearse also lists any file in the workspace that was changed outside it. It can't see anything else that other tools do.

### Nothing goes around your approval

With the [Pro plan](#pricing) and up, one command starts your AI app so that it can't get past the review page, whatever it tries:

```
rehearse run claude      # or codex, grok, copilot, agy
```

The app works as it always does, with all its own tools, in a copy of your project. What it changes there appears on the review page while it works, and **nothing is real
until you say yes**. So you needn't turn its tools off, and it needn't ask you before each step.

- **Databases, web requests, email and your other tools** it gets through Rehearse. Those changes wait for you in the same list.
- **Your keys stay outside.** If you work with an API key, the app only gets a word that opens Rehearse's own door, and Rehearse puts the real key in on the way to the AI.
  If you sign in instead, the app asks you to do that once, and keeps it in a home folder of its own. What you have connected to that account, such as Gmail in
  ChatGPT, is switched off in there, because it wouldn't wait for your approval. The app does hold your sign-in then, so for the strictest wall, work with a key.
- **Nothing else is in its reach:** no other project, no key of yours, and no website but its AI and those that you name with `--website`.

What you want from Rehearse goes before the app's name and what you want from the app after it, as in `rehearse run --tests "npm test" claude --model opus`.
With `--ask`, the app goes on asking you before each step as well.

It's tested with Claude Code, Codex, Grok Build, Copilot CLI and Antigravity CLI themselves. The last two need a key for their AI, because signed in to GitHub or Google
they could do things there with your account. If that's fine with you, name those websites. Any other AI app for the terminal can be started the same way: name its AI's
website, sign in there once, and give it Rehearse's tools from the file that `$REHEARSE_TOOLS` names.

It is the same wall as for [programs and tests](#programs-and-tests), so Linux needs Bubblewrap, macOS has what it takes, and on Windows it works in WSL 2. If you have a
stronger one, such as a container or a small computer of its own, `--wall COMMAND` puts that in its place. What such a command has to do is written at the top of
[`walls.py`](rehearse/walls.py). Whichever it is, it only holds the app, and the approval stays yours.

## Approve from your phone

<a href="https://dennisgbay22-rgb.github.io/rehearse/#phone"><picture><source type="video/mp4" srcset="docs/assets/phone.gif"><source type="image/avif" srcset="docs/assets/phone.avif"><img src="docs/assets/phone.gif" width="760" alt="A film of 38 seconds. Leave your desk, your AI still asks first. A phone's camera reads a code on the computer's review page, and both show the same number, 009 735. The AI goes on working by itself. The phone rings: 2 changes are waiting for your approval. One is the repair of invoice.py. The other is an email that tells Alan his shipping charge has been refunded, and nobody refunded him. The email is unticked, the rest is approved, and on the computer the repair is done. Walk away. Nothing happens without you."></picture></a>

Leave your desk while your agent works. When its changes are waiting, **your phone rings.** Read them wherever you are, untick what shouldn't happen, and
approve the rest. It happens on your computer, once, after the same checks as always. With the [Pro plan](#pricing) and up.

You pair your phone once, and it takes a minute:

1. **On the computer,** press **On your phone** on the review page. Or run `rehearse phone` in a terminal. That works on a server without a screen, too.
2. **On the phone,** point the camera at the code and open the page it finds. If you'd rather not use the camera, copy the code or the link over.
3. **Both show the same number.** Press **Yes, it's my phone**, and choose on the phone whether it should ring.

Then leave Rehearse open on the computer, and go.

- **Nobody on the way can read it, or say yes for you.** The computer and the phone can't reach each other directly, so a relay passes their messages on. They're
  sealed with a key that only those two have. The relay can't read them, change them or make one up, and it keeps none.
  <sub>[The relay, all of it](tools/phone_relay)</sub>
- **Nothing slips past you on a small screen.** If some changes haven't been on it yet, **Apply** takes you to them first.
- **Your keys and settings stay on the computer.** From the phone you can look, decide, undo and stop, and nothing else.
- **You lost your phone?** Press **Remove** beside its name on the computer, and it's shut out at once. `rehearse phone remove` does the same.
- **On Android,** it rings through your browser. **On an iPhone,** add the page to your Home Screen first, and type the code there.

With the [Team plan](#pricing) and up, several phones can be paired with one computer. All of them ring, and **the first answer counts. It isn't a vote:** one yes is
enough, and the others then see what was decided. If nobody answers, your [escalation](#rules) reminds them all. Where several people have to say yes, a [rule](#rules)
can ask for that, or an [approval policy](#approval-policies) on pull requests. A company can also [run the relay itself](tools/phone_relay).

### With your fingerprint or your face

Whoever has the review page open can say yes there. If that has to be **you,** press **Fingerprint or face** on the page, on the computer or on your paired phone, and give your name.
From then on your device asks for your finger or your face each time, before anything happens. Where neither is set up, it asks for the code that unlocks it, which counts just as much.
With the [Pro plan](#pricing) and up.

- **It signs exactly what you ticked,** as it stood on the screen. A program that gets hold of the page's address can't say yes for you, and an old yes is good for nothing else.
- **Your name is on the receipt,** and the signature is kept beside the changes, so that it can be checked later who approved what.
- **Everybody has their own.** A second one, for a colleague or for your phone, counts only when somebody who has one already allows it. With Team, a [rule](#rules) can ask for two
  approvals, and then it takes two people.
- **You lost the device?** Use another one that you have set up, or run `rehearse passkey remove` in a terminal. It asks you at the keyboard, and the review page says for a week that it was
  done, so that it can't happen behind your back.
- **Your finger and your face stay in your device.** So does the key, unless your system keeps passkeys in a password manager of your own, such as iCloud Keychain. Rehearse gets a
  signature and nothing else. These are passkeys, by the open standard WebAuthn (FIDO2), so a security key works too.

On pull requests it's GitHub that knows who you are, with Enterprise it's your own sign-in, and both can ask for a passkey themselves.

## On GitHub pull requests

Run your agent in GitHub Actions with Rehearse as its tool server, and its changeset lands on the pull request: a
diagram of what depends on what, a box for every change, and every diff, SQL statement, request and email in full.
Untick a box and what uses it unticks too. **Approve with a comment, from anywhere, including the GitHub mobile app.**

| Comment | What happens |
|---|---|
| `/rehearse apply` | The ticked changes happen, in order, exactly once |
| `/rehearse apply 1 3` | Those changes, and whatever they use |
| `/rehearse apply anyway` | Even though something changed since the rehearsal |
| `/rehearse approve` | Adds your approval, where the repository's policy asks for more than one |
| `/rehearse stop` | Stops what was approved and still waits, where there is [time to change your mind](#time-to-change-your-mind) |
| `/rehearse discard 2` | Discards a change for good, and whatever uses it |
| `/rehearse check` | Checks again whether anything has moved |
| `/rehearse what if 1.total=50` | Shows what would happen with a pretend result; nothing is sent |
| `/rehearse undo 2` | Takes back something that happened, where that's possible |

It runs inside **your own GitHub Actions with your own secrets**: there's no server, and your keys never leave your
account. Progress is recorded in the pull request's branch as it happens, so a cancelled run leaves an exact record,
and the receipt stays in the pull request's history. The changeset is tamper-evident: if it's edited after it was
shown, or the comment is edited to show something else, nothing is applied. What the agent read isn't put in the
repository, only fingerprints that tell whether it has changed since. Changesets from forks are never applied.

About a thousand changes fit on one pull request. The list is always whole, and what doesn't fit in the comment in full
is a link away, on pages that nobody can change unnoticed.

**Set it up** in two steps:

1. Add the approval workflow, `.github/workflows/rehearse.yml` (or run `rehearse github init`):

```yaml
name: Rehearse
on:
  issue_comment: { types: [created, edited] }
  pull_request_review: { types: [submitted] }
  pull_request: { types: [opened, reopened, synchronize, closed] }
  # With rules or escalation, look at what is waiting without a comment:
  # schedule: [{cron: "7 7-18 * * 1-5"}]  # hourly on workdays, UTC: about 260 minutes a month on a private repository
  # workflow_run: {workflows: ["Agent"], types: [completed]}  # the name of your agent's workflow
  merge_group:
permissions: { contents: write, pull-requests: write, issues: write, statuses: write }
concurrency: { group: "rehearse-${{ github.event.issue.number || github.event.pull_request.number || github.ref }}", queue: max }
jobs:
  rehearse:
    if: ${{ github.event.pull_request || (github.event.issue.pull_request && contains(github.event.comment.body, 'rehearse')) || github.event.schedule || github.event.workflow_run }}
    runs-on: ubuntu-latest
    steps:
      - uses: dennisgbay22-rgb/rehearse@v1
        with:
          license-key: ${{ secrets.REHEARSE_LICENSE_KEY }}   # the key of your plan; the free plan has none
```

2. End your agent's workflow with the publish step ([a full example](examples/github/agent.yml)):

```yaml
      - uses: dennisgbay22-rgb/rehearse@v1
        with:
          mode: publish
```

The publish step needs none of your keys or secrets, unless you want [alerts](#alerts). The approval workflow has them, and it
looks at everything again before anything happens. When the run has no pull request yet, Rehearse opens one. GitHub allows that only with **Allow
GitHub Actions to create and approve pull requests** ticked, under Settings → Actions → General. Without it, the run
gives you a link to open it yourself, and the changeset is posted there.

| Input | What it does | Default |
|---|---|---|
| `mode` | `run` reacts to `/rehearse` comments, ticked boxes and approving reviews; `publish` posts the agent's changeset | `run` |
| `license-key` | The key of your plan. Without one, a public repository has [what is free](#pricing) | |
| `apply-on` | `comment`; add `review` to apply on an approving review too, or `merge` to apply once the pull request is merged ([Pro](#pricing) and up) | `comment` |
| `org-token` | Only when approvers or CODEOWNERS name teams: a token that may read your organization's members | |
| `secrets` | Secrets the agent may use, one `NAME@host` per line, each sent only to its hosts | |
| `database` | A Postgres URL with its password, from a secret, when the agent changes a database | |
| `github-token` | The token for comments and the branch's record | `github.token` |
| `session` | For `publish`: which changeset to post | the latest waiting |
| `enterprise-path` | Where your Rehearse Enterprise package is checked out | |

### Approval policies

With the [Team plan](#pricing) and up. They set how many people must approve each
kind of change, and who may. Put them in `.github/rehearse.json`. They're read from the base branch, so a pull request can't loosen
its own rules. If your default branch has rules too, both count, and the stricter one holds. An approval covers what was ticked when
it was given:

```json
{ "approvers": ["alice", "@acme/payments"], "required_approvals": 1, "required_approvals_for": {"db": 2, "web": 2},
  "code_owners": true, "budgets": {"email": "20/day", "web": "10/hour, 100/week"} }
```

- **Teams.** `@acme/payments` in `approvers` means anyone in that GitHub team. Give the approval workflow an `org-token` that may
  read who is in it; the run's own token can't.
- **Code owners.** With `"code_owners": true`, every file change also needs one of the owners your `CODEOWNERS` file
  names for it. An owner's approval counts for their own files and for nothing else.

`budgets` limits what every agent in the repository may really do together, and comes with the Pro plan and up (it needs no
approvers). The count is kept in the repository itself, in the git ref `refs/rehearse/budgets`.

### Rules

Rules look at what a change would really do: its amounts, recipients, tables and rows. They are optional. Without them, everything waits
for you, as ever. An `allow` rule is your approval, given in advance, and with a limit. With the [Pro plan](#pricing) and up; approvals by
name, grants, escalation and an AI judge come with Team. On GitHub they go in `.github/rehearse.json`, on a computer in `rules.json` in your
Rehearse home (`~/.rehearse`), where `rehearse rules` checks them and `rehearse rules --replay` shows what they would have said about
earlier changes.

```json
{ "rules": [
    { "name": "Small refunds", "on": "web", "do": "allow", "most": "20/day", "total": {"args.amount": "50000/day"},
      "when": "host == 'api.stripe.com' and path == '/v1/refunds' and 0 < args.amount <= 5000 and within(fields, ['amount', 'charge'])" },
    { "name": "Large refunds", "on": "web", "do": "ask", "approvers": ["@acme/finance"],
      "when": "path == '/v1/refunds' and args.amount > 50000", "escalate": [{"after": "4h", "to": ["dana"]}] },
    { "name": "Nothing is dropped", "on": "sql", "do": "block", "when": "contains(verbs, 'drop') or whole_table" },
    { "name": "Only to us", "on": "email", "do": "ask", "when": "not within(domains, ['acme.com'])" } ] }
```

| For | A rule can ask about |
|---|---|
| `web` | `method`, `host`, `path`, `url`, `args` (the body and the query: `args.amount`), `fields` (the names in it), `headers` (unusual ones) |
| `tools` | `server`, `tool`, `args`, `fields` |
| `sql` | `verbs`, `tables`, `rows` (how many it really changed in the rehearsal), `whole_table`, `text` |
| `email` | `recipients` and `domains` (to, cc and bcc together), `subject`, `body` |
| `files` | `path`, `deleted`, `new` |
| all of them | `agent`, `carries` (what it has in it [of what the agent has read](#what-the-agent-may-read)), `outside` (websites it has read that you haven't named) |

- **The strictest rule wins:** `block`, then `ask`, then `allow`. Nobody can apply what a rule blocks, also not with "apply anyway".
- **What a rule can't tell counts against the change.** An amount that is missing, sent twice or written as "$50" is never "under 50". When
  it is a placeholder, the rule is asked again with the real value, just before the change is sent.
- **Every `allow` has a limit.** `most` is how often, `total` limits a sum, so that one large refund can't be split into many small ones. After
  that, people are asked again.
- **Files that steer an agent,** such as `.mcp.json`, `.claude/` and `.github/`, are never changed by a rule alone.
- **On GitHub,** only the default branch can allow something, name who stands in, or say which checks run. A branch can only be stricter. What
  is allowed happens when the workflow looks: uncomment `schedule` or `workflow_run` in it. See what that costs, below.

**Grants.** `rehearse grant email --for 2h --most 20/hour --when "within(domains, ['acme.com'])"` lets agents do that by themselves for two hours.
`rehearse grant` lists them, `--end NAME` takes one back. In `.github/rehearse.json`, `grants` is a list like `rules`, with `until`. A rule that asks
or blocks still wins.

**Escalation.** `"escalate": [{"after": "4h", "to": ["dana"]}]`, for one rule or for everything: after that time these people are told, and
their approval counts as well. Waiting never approves anything, and never lowers a number.

**Your own checks.** `"hooks": {"before": [{"command": ["python3", "check.py"]}], "after": [{"url": "https://tickets.example.com/hook"}]}`. Each gets the
changes as JSON. If a check before doesn't say yes, nothing happens. On GitHub, commands run in a copy of your default branch, never in the
pull request's files.

**What looking by the clock costs.** Only escalation, and rules that allow something on GitHub, need the workflow to look without a comment. On
a private repository each look takes at least one minute of your GitHub Actions allowance. **Hourly checks on a private repository use about 720
minutes a month.** That is about $4.30 at GitHub's price of December 2026 ($0.006 a minute), or a third of what a free GitHub account includes.

| How often | Minutes a month | Good for |
|---|---|---|
| Only when your agent's workflow is done (`workflow_run`) | 1 for each run | Rules that allow something. No clock needed |
| Every 4 hours: `7 */4 * * *` | about 180 | Escalation after a day |
| Hourly on workdays: `7 7-18 * * 1-5` | about 260 | Escalation after a few hours. A good start for most teams |
| Every hour: `7 * * * *` | about 720 | Escalation at night and at weekends too |
| Every 15 minutes: `*/15 * * * *` | about 2,900 | Seldom worth it |

The times are in UTC. Escalation comes at the first look after its time, and **GitHub's clock isn't punctual**: it
starts scheduled runs late when it is busy, and leaves some out. In our own trial the first one came after an hour and a half. So use escalation
to keep work from being forgotten, and not where minutes count; [alerts](#alerts) go out at once. **Public repositories and
[self-hosted runners](https://docs.github.com/en/actions/concepts/runners/self-hosted-runners) use none of these minutes.** On a public repository, GitHub switches
a schedule off after 60 days without activity. Approving with a comment needs no clock, and neither does anything on your own computer.

**An AI judge of your own.** `"judge": {"command": ["python3", "judge.py"]}` adds a second opinion (`/rehearse advise`, or a button on the review
page). [`examples/judge.py`](examples/judge.py) asks Claude with your key. It only advises: it can add a worry, and nothing in Rehearse decides by it.
What stands out by arithmetic (an odd amount, a repeat, many just under a limit) is marked without any AI.

**One rules file for the whole company** (Pro and up): `REHEARSE_RULES` names it on every computer, and then only that file can allow anything.

**Which rules applied** stands on the receipt of everything that happens: `[rules k3j9-xq2a-7mnp]`. The same rules always have the same version, so you can find the file in your
Git history that was in force. `rehearse rules FILE` checks a file before it counts, in CI for example, and says its version.

### OPA and Cedar

Larger companies often keep their rules in one of these two programs. Rehearse asks it about every change, beside the rules above, and the stricter answer wins. With the
[Team plan](#pricing) and up, in the same file:

```json
{ "policy": { "opa": "https://opa.acme.com/v1/data/rehearse/decision", "most": "50/day" } }
```

| | |
|---|---|
| OPA on a server | `{"opa": "https://opa.acme.com/v1/data/rehearse/decision"}`, or `http://localhost:8181/…` |
| OPA, from files | `{"opa": "policy/", "query": "data.rehearse.decision"}`, with the program `opa` on the computer |
| Cedar | `{"cedar": "policy.cedar", "entities": "entities.json", "schema": "schema.cedarschema"}`, with the program `cedar`. The last two can be left out |

It gets a question for each part of a change: who (`principal`) does what (`action`) to what (`resource`), and everything else that is known (`context`).

```json
{ "principal": {"type": "Agent", "id": "support"}, "action": "web:POST", "resource": {"type": "Website", "id": "api.stripe.com"},
  "context": {"path": "/v1/refunds", "args": {"amount": 4000}, "carries": ["sql:customers"], "unknown": [], "reads": false, "…": "…"} }
```

- **Three answers.** With `deny`, nobody can approve it. With `allow`, it may happen without you, as often as `most` says, and not at all without `most`. Anything else, such as
  `escalate` or no answer, leaves it to a person, and OPA can say to whom: `{"decision": "escalate", "reason": "More than $500", "approvers": ["finance@acme.com"]}`.
- **Nothing gets through on a guess.** What can't be known yet is named in `unknown`, and then a person decides. If the program doesn't answer, nothing is approved until it does.
- **It's asked before the agent reads, too:** from a database (`sql:select`), the web (`web:GET`) and other tools. That is real at once, so there only a clear no stops it, or an answer that names a reason or people to ask.
- **Try it first.** With `"enforce": false` it only shows what it would have said. `rehearse rules --replay` asks it about your earlier changes, and `rehearse rules --questions` writes
  the questions down, one on each line, for the tests of your policy.
- **Its version stands on the receipt as well:** `[rules k3j9-xq2a-7mnp; OPA acme r41]`.

There is a policy for each to start from in [`examples/policy`](examples/policy). On GitHub, only the one that your default branch names counts, and a step
before Rehearse's has to install `opa` or `cedar` if your policy is in files.

### What the agent may read

Reading happens at once. That is how an agent learns how things are, and it is also the one way in which something could get out without your yes: an address can carry a key that the
agent has found in a file a moment ago. So Rehearse watches what leaves.

**A key leaves only with your yes.** This is for everybody, on the free plan too. Rehearse knows the keys in your project's own files and in your computer's environment, and those that the
agent comes across in a table, a file or an answer. Each may go where it belongs: a Stripe key to Stripe, and a key that came from a website back to that website. On its way to anywhere
else, it's held back like a change, also in a request that only reads. What waits for you says so: *"Look closely: it would send a Stripe key (sk_liv…) that stands in .env to
evil.example."* It isn't ticked until you tick it yourself. You say yes once, and in that rehearsal the key may go there again. And once the agent has read a
key, an address waits for you too if it takes something along that isn't words and that the agent has read nowhere: it could be that key, in a code of the agent's own. On GitHub, a change with a key in it never gets into the
pull request, where others could read it: the agent hears how to write `${secret:NAME}` in its place.

The company that runs your AI sees what the AI reads, as always. A key that it must never see, you keep out of its reach: name its file under `never` below, and give the key to Rehearse
[as a secret](#safe-by-default).

**You see where something comes from.** Under each request and email stands what it has in it from your tables and files: *"Has something from: the table customers."* Rules can ask about
that, and then they count for what only reads, too:

```json
{ "rules": [
    { "name": "Customers stay here", "on": ["web", "email"], "do": "block", "when": "contains(carries, 'sql:customers')" } ] }
```

**Limits,** with the [Pro plan](#pricing) and up. They stand in the same file as your rules:

```json
{ "reading": { "files": {"never": [".env*", "secrets/"]},          "sql":   {"never": ["salaries", "customers.card"]},
               "web":   {"only": ["api.github.com", "*.acme.com"]}, "tools": {"never": ["crm.export"]} } }
```

- **`never` is refused,** whichever way the agent asks: a table also through a view, and a file also to programs and tests, whose copy of the project comes without it.
- **`only` names what may be read.** Another website or tool waits for your yes, like a change. Another file or table is refused, and the agent hears how you can lend it.
- **For a while,** with Team: `rehearse grant web --read docs.stripe.com --for 1h`.

What this can't do stands in the [limits of this version](#limits-of-this-version).

### A check before merging, and applying on merge

On public repositories the check is free. Applying on merge comes with the [Pro plan](#pricing) and up.

- **A required check.** The workflow above reports a check named `rehearse` on every pull request: green when no
  agent's changes are waiting, yellow while they are. Require it under **Settings → Rules → Require status checks
  to pass**, and nothing merges before someone has decided.
- **Your other checks.** Rehearse records its work in the pull request's branch, and GitHub holds back your workflows
  for a commit that a workflow made until someone clicks **Approve workflows to run** on the pull request. To have them
  run by themselves, give both Rehearse steps the same token of your own (a GitHub App's or a person's) in `github-token`.
- **Apply on merge.** With `apply-on: comment,merge`, merging the pull request applies its ticked changes, if the
  person who merged may approve them. The record then goes to the branch it was merged into; if the workflow may not
  write there, nothing is applied.

**See it live:** [pull request #1](https://github.com/dennisgbay22-rgb/rehearse/pull/1) on this repository, where a
scripted support agent's changeset was posted by the same Action.

## How it works

**1. Placeholders, not fake answers.** When a staged action's result doesn't exist yet, the agent gets a placeholder
such as `rh-k3j9xq2a` and is told plainly what it is. It writes `rh-k3j9xq2a.url` into the email it drafts, the same
way it would copy any ID. At approval the real call runs, and the real value replaces the placeholder before anything
that uses it is sent, escaped for where it lands: SQL text, URLs, form bodies, JSON and email headers.

**2. The placeholders are the dependency map.** A change depends on another exactly when it contains one of that
change's placeholders, and a text search finds it. Untick the ticket and the email that links to it unticks too.

**3. Branch without waiting.** An agent can't see a real result during the rehearsal, but it can say what should
happen in each case. Give any web request, email or other tool's action a condition, and it's checked with the real
values when its turn comes:

```python
send_email(to="manager@example.com", subject="Large refund", body="...", when="rh-k3j9xq2a.amount > 10000")
http_request(method="POST", url="https://api.example.com/users", body={...}, accept_status=[409])
send_email(..., when="rh-p2x7mq4b._status == 409")      # the user already existed
```

The other branch is `else`, so nothing has to be written twice, and there are a few helpers for the usual questions:

```python
send_email(to="manager@example.com", ..., when="rh-k3j9xq2a.amount > 10000")                 # change 2
send_email(to="team@example.com", ..., when="else #2 and rh-k3j9xq2a.amount > 100")          # change 3
send_email(to="log@example.com", ..., when="else #2, #3")                                    # everything else
# exists(x), empty(x), len(x), lower(x), contains(x, "vip"), starts(x, "a"), ends(x, "a"), matches(x, "INV-*"), days_since(x)
```

**What if?** On the review page, type a pretend result ("the refund is 50") and see at once which changes would happen,
which would be skipped, why, and exactly what would be sent. Nothing is. The agent can check its own branches the same
way, with `rehearse_status(assume={"1": {"amount": 50}})`.

When an agent notices a mistake of its own, such as an email to a wrong address, it takes that step back with `rehearse_take_back`. The page shows you what it took back, and why.

When an agent truly needs a real value to carry on, it calls `rehearse_apply_now` with its reason. You see the
request at the top of the review page, apply that change early (or decline), and the agent continues with the real
result.

**4. Approval never trusts the rehearsal.** Before anything happens:

- every file to be changed must still be the version the agent started from;
- the database statements are replayed inside one real transaction, and every answer (rows read, rows changed, new
  row ids) must match what the agent was told, or nothing is committed;
- everything the agent read is read again. Web pages and other tools are read twice, so fields that change on their
  own (clocks, request IDs, rotating tokens) aren't mistaken for real changes.

If anything really changed, nothing happens and you see exactly what moved. You can still apply anyway. Approval
replays the recorded actions; it doesn't run the agent again, and the agent is never fooled about what is real.

<a name="undo"></a>**5. A way back** ([Team plan](#pricing) and up). A change that happened can often be taken back, and you see which before
you approve:

- Rehearse knows how to undo the usual actions on Stripe, Slack, GitHub, Notion, HubSpot, Asana,
  Trello, Google Calendar, Jira, Zendesk and Twilio, and says what can't be undone (a sent email, a refund).
- For any other service, the agent says how when it stages the request (`undo="DELETE /tickets/{id}"`), or you do, in
  a file: `rehearse serve --undo undo.json`.
- A file goes back to what it was, unless someone has changed it since.
- If an approval stops partway, the review page and the pull request offer to take back what had already happened.

An undo is a new, real action: it needs an approver, asks twice, runs once, and is in the receipt.

<a name="time-to-change-your-mind"></a>**6. Time to change your mind** ([Team plan](#pricing) and up). Some things have no way
back: an email that has gone out, a refund, a committed database change. So they can wait a little after you said yes, and a button still stops them. That works for each of them,
because until then nothing has been sent. What could be undone afterwards, such as a file, happens at once.

- Tick *10 minutes to change my mind* beside the Apply button, or set it for good with `rehearse serve --wait 10m`. Any time up to a day will do, such as `30s` or `1h`. With `"wait": "10m"` in a company's
  `rules.json`, nobody can skip it.
- You can close the page meanwhile, and the agent's app too. When the time is up, everything is checked once more, and then it happens. `rehearse review` opens the page again.
- If the agent changes something that you had approved, it needs your yes again. If the computer was asleep or switched off when the time was up, nothing happens, and it's back on
  your list.
- On pull requests, put `"wait": "10m"` in `.github/rehearse.json`. `/rehearse stop` stops it, and so does unticking a change. The approval's run lasts that much longer, an hour
  at most, and on a private repository that uses your GitHub Actions minutes.
- With [alerts](#alerts), your colleagues hear what waits and until when. Any of them who may approve can stop it too.

**7. Mistakes are caught in the rehearsal.** Give Rehearse a service's own description (OpenAPI 3, which Stripe, GitHub,
Twilio and most others publish) with `rehearse serve --api stripe.json`. An address that doesn't exist, a missing field, a
wrong type, or JSON where a form is expected goes straight back to the agent, with what is close to it. So does a
placeholder for a field that the answer isn't described as having. If the description is out of date, the agent can
insist, and you see the warning.

### Safe by default

- **Secrets only go where they belong.** Start Rehearse with `--secret STRIPE_KEY@api.stripe.com` and the agent writes
  `${secret:STRIPE_KEY}` in a header, URL or body. The value is filled in only when the request goes to that host, over
  HTTPS, and it never follows a redirect to another site. The agent never sees it, it's masked in answers, and it's
  never written to disk or committed. Where it may go isn't saved either, so if you open `rehearse review` after the
  agent's app is closed, give it the same `--secret`.
- **Other keys stay where they are.** One that the agent comes across in a file, a table or an answer [leaves only with your yes](#what-the-agent-may-read).
- **You approve what you saw.** If the agent changes something after you last looked, nothing is applied and you're
  shown how it is now. Text from the agent is shown exactly as it is, with hidden characters written out.
- **Typed tools take placeholders.** Other servers' tools accept a placeholder wherever their schema would refuse one
  (an integer, an enum, a pattern). The real values are checked against the tool's own schema before it's called.
- **Crashes leave a record.** Each change is marked as underway before its irreversible step. After a crash, files
  are settled automatically, Postgres is asked, and anything else is reported as "may or may not have happened", never guessed. So is
  a request that a server answered with an error of its own (HTTP 500 and the like). A retried web request sends the same
  `Idempotency-Key`, and a retried email the same `Message-ID`.
- **The review page is yours alone.** It listens only on `127.0.0.1`, on a random port, and answers only to a random key
  in its address. The agent can't reach it through Rehearse's tools, and other web pages can't trigger it.

## What happens to each kind of change

| | While the agent works | When you approve |
|---|---|---|
| **Files** of any kind: `read_file`, `write_file`, `edit_file`, `copy_file`, `move_file`, `delete_file`, `list_directory` | Reads are real, pictures included; changes go to a private copy the agent sees | Each file must still be the version the agent started from; written in one step, byte for byte |
| **SQLite**: `sql` | Reads are real; writes run on a private copy, so the agent sees their effect | Replayed in one real transaction; every answer must match, or nothing is committed |
| **Postgres**: `sql` | Reads are real; writes are tried in a transaction that is always rolled back, and new ids are placeholders | The same as SQLite |
| **Web**: `http_request` | GET, HEAD and OPTIONS are real; POST, PUT, PATCH and DELETE are staged | Sent in order, each with its own `Idempotency-Key` |
| **Email**: `send_email` | Staged | Sent through your mail server with a fixed `Message-ID`, or saved as `.eml` files |
| **Other servers' tools** | Read tools run for real; the rest are staged | Called in order, after checking the real values fit the tool's schema |

### Postgres

With the [Pro plan](#pricing) and up. Your own server or a hosted one, directly or through PgBouncer, with nothing else to
install:

```
rehearse serve --workspace . --database "postgres://agent@db.example.com/shop?sslmode=verify-full&sslrootcert=system"
```

Put the password in `PGPASSWORD`, where Rehearse finds it; it's never stored. Give the agent a database user of its own, with
only the rights that the task needs. That is also the firmest limit on [what it may read](#what-the-agent-may-read). If the connection breaks at the very moment Postgres commits, Rehearse asks the database
whether that happened, so nothing is done twice.

On GitHub, two steps need the database. The approval workflow connects to the one that you name there and to no other, whatever the
branch says:

```yaml
      - name: Run your agent                          # in the agent's workflow, with the command above
        env:
          PGPASSWORD: ${{ secrets.AGENT_DB_PASSWORD }}
          REHEARSE_LICENSE_KEY: ${{ secrets.REHEARSE_LICENSE_KEY }}     # Postgres comes with your plan

      - uses: dennisgbay22-rgb/rehearse@v1            # in the approval workflow
        with:
          license-key: ${{ secrets.REHEARSE_LICENSE_KEY }}
          database: ${{ secrets.DATABASE_URL }}       # the same URL, this time with its password
```

### Budgets

`--budget email=5 --budget web=20` caps how many changes of each kind can wait for review at once
(`files`, `sql`, `web`, `email`, `tools`).

**Across agents**, with the [Pro plan](#pricing) and up: add a period, and the budget limits what really happens, counted over every
agent together. `rehearse budget email=20/day web=100/week` covers every agent on the computer. On GitHub,
`"budgets": {"email": "20/day"}` in `.github/rehearse.json` covers every pull request in the repository. Approving more
than is left applies nothing, and says when there's room again. Two approvals at the same moment can't both take the
last place, and what didn't happen after all (a condition that didn't hold, a refusal) isn't counted.

### Alerts

With the [Team plan](#pricing) and up; [on your phone](#approve-from-your-phone) with Pro and up. Hear about it when a changeset needs you, when something changed since the rehearsal, when a
change fails, or when the agent asks for a real result now. Set `REHEARSE_SLACK_WEBHOOK` (an incoming webhook),
`REHEARSE_TEAMS_WEBHOOK` (a Workflows webhook) or `REHEARSE_ALERT_WEBHOOK` (any address that takes JSON) in the environment where
Rehearse runs. `REHEARSE_ALERT_DETAIL=counts` leaves out what the changes are.

A paired phone rings by itself. You can also get the news without pairing one, and without approving from there: install the free [ntfy](https://ntfy.sh) app, subscribe to a topic with a name that nobody can guess, and set
`REHEARSE_NTFY_TOPIC` to its address, such as `https://ntfy.sh/rehearse-7hq2xk9d`. Anyone who knows the name can read along, so treat it as a
password, or run ntfy yourself.

On GitHub, set them in the `env` of both Rehearse steps. The one that publishes says when changes are waiting, and the approval
workflow says when something was stopped or failed. The publish step needs your key for this too:

```yaml
      - uses: dennisgbay22-rgb/rehearse@v1
        with:
          mode: publish
          license-key: ${{ secrets.REHEARSE_LICENSE_KEY }}
        env:
          REHEARSE_SLACK_WEBHOOK: ${{ secrets.SLACK_WEBHOOK }}
```

### Programs and tests

An extra, for agents that write code: they can run their tests inside a wall, and **anything that would touch the real world still waits for you in the same changeset**.
`--no-run` switches it off.

Programs, builds and tests run with `run_program`, in a copy of the workspace that has the staged changes in it. So the agent can repair the code until the tests pass, and
your real files stay as they are. What a program changes there is staged like any other change. Caches, installed packages and whatever git ignores aren't kept.

<div align="center">

<img src="docs/assets/demo.gif" width="700" alt="The review page of the live demo. The agent wants to make 7 changes, and the first one repairs invoice.py. That one is unticked, and the tests have to pass first. They fail on the other six, so nothing is applied. With the repair ticked again, the tests pass, and all seven happen.">

<sub>Leave the repair out, and the tests say no. Then nothing happens.</sub>

</div>

The copy is behind a wall. A program there can't change anything outside it, has no network, and sees nothing of your home folder but languages and tools. It
gets none of your keys. Everything it has started ends with it. Without the wall, nothing runs:

- **macOS** has what it takes. `/tmp` is closed there, so programs get a temporary folder of their own, `$TMPDIR`.
- **Linux** (and WSL 2) needs Bubblewrap, a small free program: `sudo apt install bubblewrap`, or the same with dnf, pacman, zypper or apk.
- **Ubuntu 24.04 and newer** also want to be told that Bubblewrap may build a wall:

  ```
  sudo tee /etc/apparmor.d/bwrap > /dev/null <<'EOF'
  abi <abi/4.0>,
  include <tunables/global>

  profile bwrap /usr/bin/bwrap flags=(unconfined) {
    userns,
    include if exists <local/bwrap>
  }
  EOF
  sudo systemctl reload apparmor
  ```
- **On Windows** itself it isn't there yet. In WSL 2 it is.
- **In GitHub Actions**, the agent's job runs on Ubuntu. [The example](examples/github/agent.yml) has the line that it takes.

Without a plan, programs can run 5 times a day, to see what it's like. The review page shows how many runs are left today, and your agent hears it with every run. When they're
used up, only programs wait until midnight, and everything else goes on as always. With the [Pro plan](#pricing) and up there is no limit, and two more things:

- **Nothing happens unless the tests pass.** Tick "Must pass first" beside a program on the review page, or start Rehearse with `--tests "npm test"`. When you say yes, the
  tests run once more, on exactly the changes that you ticked. If one fails, nothing happens, and the agent hears what it has to repair. A company can put
  `"tests": ["npm test"]` in its `rules.json`: then no approval on that computer gets around them, and no rule either. When only an email or a web request is ticked and no file, there is nothing to test.
- **Websites that you name.** `--website registry.npmjs.org --website "*.pythonhosted.org"` lets programs reach these over https, and nothing else, for example to download
  packages. What a program does there is real at once, so name only websites where it can't do harm.

### Files and email

**Files of any kind and size.** Pictures, PDFs, archives and big texts are copied aside when they are staged, compared by
their SHA-256, and put in place byte for byte. The review page shows pictures before and after. Up to 100 MB each, or
more with `--max-file`. Moving a file deletes the old one only once the new one is there.

**Sending email.** Give Rehearse `REHEARSE_SMTP_HOST`, `REHEARSE_SMTP_PORT` (587), `REHEARSE_SMTP_SECURITY` (`starttls`,
`ssl` or `none`), `REHEARSE_SMTP_USER`, `REHEARSE_SMTP_PASSWORD` and `REHEARSE_SMTP_FROM` in its environment, or
`REHEARSE_EMAIL_DIR` to save emails as files. The password is read only from the environment.

## Commands

| Command | What it does |
|---|---|
| `rehearse setup claude-code\|claude-desktop\|cursor` | Add Rehearse to an agent app |
| `rehearse serve` | Run as an MCP server (your agent app starts this) |
| `rehearse run claude` | Start Claude Code, Codex or another AI app so that [nothing goes around your approval](#nothing-goes-around-your-approval) |
| `rehearse review` | Open the review page; if the agent app is closed, Rehearse serves the waiting changeset itself |
| `rehearse status` | List the changes waiting for review |
| `rehearse budget` | Show or set the budget every agent on the computer shares, such as `email=20/day` |
| `rehearse phone` | Pair your phone, so that you can approve from there; `rehearse phone remove` shuts it out |
| `rehearse passkey` | List who approves with a [fingerprint or a face](#with-your-fingerprint-or-your-face); `rehearse passkey remove` ends that when a device is lost |
| `rehearse rules` | Check your [rules](#rules) and say their version; `--replay` shows what they would have said about earlier changes |
| `rehearse grant` | Let agents do or read something [for a while](#rules) |
| `rehearse key` | Save your licence key on this computer, and show what your plan has |
| `rehearse demo` | Try it with a made-up task |
| `rehearse github init` | Add the approval workflow to a repository |
| `rehearse sessions`, `rehearse clean` | List changesets; delete finished ones older than a week |

## Rehearse Enterprise

For companies that run agents against production. It comes with the plan [Production Control](#pricing), and adds to everything above:

- **Sign-in with your identity provider** (Okta, Microsoft Entra ID, Google Workspace, Auth0, Keycloak and any
  OpenID Connect provider). Serve the review page to your team over HTTPS; every approval carries the person's name,
  and only the approvers you name can apply.
- **Only the tools you approved.** Each tool of the servers behind Rehearse is kept as it was when you looked at it. One that is new, or that
  changes later, isn't offered to your agents until you approve it.
- **Secrets straight from your own vault,** such as 1Password or HashiCorp Vault. Rehearse asks for one only when a request to the secret's own host
  uses it, and your agents never see it.
- **An audit trail for your SIEM.** Every staged change, approval, discard, refusal, drift and sign-in, chained by
  hashes so a missing or edited record shows, to Splunk, Datadog, Elastic, any syslog collector (JSON or CEF) or a
  webhook.
- **Runs entirely inside your network**: proxies, your own certificate authority, GitHub Enterprise Server, a
  Dockerfile for your own image, and signed licences that work with no internet access at all.
- **Your own isolation stays.** Run your agents in the container, virtual machine or runner that your
  security team already trusts. That decides what they can reach. With Rehearse, your people decide what they may
  change, and there is a record of who said yes.

It is a separate package that plugs into Rehearse, for customers only.
[Start the 14-day free trial](https://buy.polar.sh/polar_cl_IPnnQRYE5spFlewqzgE1PBp9WJsNwF8155wVv1IwHSE?theme=dark), [begin your subscription](https://buy.polar.sh/polar_cl_fjyl1Q0IdKOLl9i30uqKPiOAXHNUTpJz5Z2SZ1yHe2I?theme=dark), or
[write to us](mailto:dennisgbay22@gmail.com?subject=Rehearse%20Enterprise) for a call first, for other terms, or
for a key that lasts 30 days when your security team wants a longer look.

## Pricing

Rehearse is free for personal and noncommercial use. **Companies need a plan,** for their public repositories too. What Pro and
Team add always comes with a plan.
Start one with a **14-day free trial**, or subscribe right away. The trial needs a card, and the plan's price is charged when
the 14 days end unless you cancel first. Without a trial, the first month is charged at once.

**Trying the free version at work is allowed.** A company may use it for up to 31 days to find out whether it fits, [without a plan](TRIAL.md).

| | Free | Pro | Team | Production Control |
|---|---|---|---|---|
| Price | $0 | **$69** a month | **$499** a month | From **$2,000** a month |
| Who | Personal and noncommercial use | Up to 5 people | Up to 25 people | Your whole company, inside your own network |
| Local tool and review page | ✅ | ✅ commercial use | ✅ commercial use | ✅ commercial use |
| Files of any kind, conditions, "what if", checks against an API's own description | ✅ | ✅ | ✅ | ✅ |
| A key that your agent has read leaves only with your yes | ✅ | ✅ | ✅ | ✅ |
| GitHub on public repositories: the list on the pull request, and a check you can require | ✅ | ✅ | ✅ | ✅ |
| The same on private repositories, and apply on merge | | ✅ | ✅ | ✅ |
| Postgres: the agent's SQL is rehearsed, then applied in one checked transaction | | ✅ | ✅ | ✅ |
| Budgets across agents, such as 20 emails a day | | ✅ | ✅ | ✅ |
| Rules about amounts, recipients, tables and rows, your own checks, and one rules file for the whole company | | ✅ | ✅ | ✅ |
| Limits on what your agent may read: files, tables, websites and tools | | ✅ | ✅ | ✅ |
| Approve with your fingerprint or your face, and every yes is signed | | ✅ | ✅ | ✅ |
| Programs and tests in a rehearsal | 5 runs a day | ✅ no limit | ✅ no limit | ✅ no limit |
| Nothing happens unless the tests pass, and internet for the websites you name | | ✅ | ✅ | ✅ |
| Nothing goes around your approval: your AI app works with all its tools behind a wall | | ✅ | ✅ | ✅ |
| Approve from your phone, which rings when something waits | | ✅ | ✅ | ✅ |
| More than one phone for a computer: the first answer counts | | | ✅ | ✅ |
| Approval policies, with GitHub teams and code owners | | | ✅ | ✅ |
| Your company's own policies in OPA or Cedar | | | ✅ | ✅ |
| Undo: take back what has happened | | | ✅ | ✅ |
| Time to change your mind: what can't be taken back waits 10 minutes after your yes, or as long as you set, and can still be stopped | | | ✅ | ✅ |
| Alerts in Slack, Microsoft Teams or any webhook | | | ✅ | ✅ |
| Escalation, grants for a while, and a second opinion from your own AI | | | ✅ | ✅ |
| Sign-in with your identity provider (SSO), team review over HTTPS | | | | ✅ |
| Only the tools you approved, and one that changes later waits for you | | | | ✅ |
| Secrets straight from your own vault, such as 1Password or HashiCorp Vault | | | | ✅ |
| Audit trail for your SIEM (Splunk, Datadog, Elastic, syslog and CEF) | | | | ✅ |
| Runs inside your network, with licences that work offline | | | | ✅ |
| Support | | | Priority | Custom terms |
| | [Install](#try-it-in-two-minutes) | [**Start a free trial**](https://buy.polar.sh/polar_cl_buRpG90vXmcnqbZq9JffFkeUCGAQgHeAO1yZs19Ixm4?theme=dark) or [begin your subscription](https://buy.polar.sh/polar_cl_lDZEvvUvdjJVRA8fMeI5EhZWPk4hhvrdKu9Mj27qdwo?theme=dark) | [**Start a free trial**](https://buy.polar.sh/polar_cl_YCtrZ85fBdFu9W3hNIzDXRnG8SD7ScCYkxeHy3H0IVj?theme=dark) or [begin your subscription](https://buy.polar.sh/polar_cl_h4IP1JD8yZYpdKqas4Z2XgQImoO3eCdqlRsfc37Nzdk?theme=dark) | [**Start a free trial**](https://buy.polar.sh/polar_cl_IPnnQRYE5spFlewqzgE1PBp9WJsNwF8155wVv1IwHSE?theme=dark), [begin your subscription](https://buy.polar.sh/polar_cl_fjyl1Q0IdKOLl9i30uqKPiOAXHNUTpJz5Z2SZ1yHe2I?theme=dark) or [write to us](mailto:dennisgbay22@gmail.com?subject=Rehearse%20Enterprise) |

Every paid plan comes with the [commercial licence](COMMERCIAL.md), which lets you use Rehearse for your business. Everyone
counts whose agent runs through Rehearse, and everyone who approves changes. Someone who only looks doesn't. If you are more than 25, Production Control
is your plan.

After checkout, your licence key is in [your customer portal](https://polar.sh/rehearse/portal) (Polar emails you the link).

- **On GitHub**, add it to the repository as the secret `REHEARSE_LICENSE_KEY`.
- **On a computer**, run `rehearse key` followed by your key. `rehearse key` alone shows what your plan has.
- **If you change plans**, your portal has a new key. Put it in the same places.

Keys are checked directly with Polar, and if Polar can't be reached, your work isn't blocked. With Production Control you can ask for a
signed licence instead, which is never checked over the network. On GitHub, put it in the step's `env` as `REHEARSE_LICENSE`, and the
package's folder in `enterprise-path`.

**Questions about your plan, or something that doesn't work?** Write to [dennisgbay22@gmail.com](mailto:dennisgbay22@gmail.com).
Team and Production Control customers are answered first. **Any other question?** Ask it in the [discussions](https://github.com/dennisgbay22-rgb/rehearse/discussions). Everyone can read
along there, so never post keys or customers' data.

## Limits of this version

- **Your phone needs your computer.** Rehearse has to be open there. When the computer sleeps, the phone can't reach it, and the changes simply wait.
- **An app that `rehearse run` starts can still tell its own maker something.** Where you sign in to it yourself, its maker's websites have to be open, for whatever runs there.
  With an API key they aren't: then everything goes to your own account.
- **It has one home folder for all your projects,** apart from yours. What it keeps there, such as your sign-in and its history, is there the next time.
- **Programs in a rehearsal have no services beside them.** Tests that need a database server or Docker don't pass there. What they start themselves, such as a web
  server for the time of the test, works.
- **A project is copied for its programs**, up to 4 GB. Folders that a build can make again, such as `target`, stay behind when they're large.
- **Line-by-line comparison is for texts up to 5 MB.** For bigger and binary files you see what they are, pictures before
  and after, and the places an edit changed.
- **SQLite and Postgres.** Other databases need a plugin.
- **Postgres can't take everything back.** Sequences go on counting during a rehearsal, so ids can have gaps. And a database
  function that does something outside its transaction does it at once. Rehearse refuses the usual ones, such as `setval` and
  `dblink`; if your database has functions of its own that do, don't give the agent's user the right to run them.
- **A rehearsal takes the same locks as the change itself**, until it is rolled back a moment later. No statement in it may run
  longer than 30 seconds. For a big migration, let the agent work on a copy of the database.
- **Undo isn't time travel.** It sends the opposite request, so people may already have seen the message or the ticket.
- **API descriptions are OpenAPI 3**, as JSON (or YAML if PyYAML is installed).
- **Placeholders can be copied, not read.** For decisions on real values, use conditions or `rehearse_apply_now`.
- **Idempotency depends on the service.** A service that ignores `Idempotency-Key` can still do a change twice if you
  retry one marked "may or may not have happened". Check before you retry.
- **Only what goes through Rehearse is staged and re-checked.** Changes made around it are shown, not prevented, unless the app was started with `rehearse run`.
- **Rehearse finds words again, not what they mean.** In what leaves, it finds keys, numbers, names and passages that the agent has read, in the usual disguises too. A code that the agent
  makes up can't be recognised, so after it has read a key, its characters are counted. What it says in plain words of its own, or spreads over many websites, isn't found. Where you have to
  be certain, name the only websites that it may reach (`reading.web.only`), or use `--no-http`.
- **A website that you name for programs** gets what a program sends there, at once. That can be a key that stands in the project. So name only sites that you trust, or keep the key's
  file out of the copy (`reading.files.never`).
- **Limits on files hold for what goes through Rehearse,** and with `rehearse run` for everything that the app does. In the Claude Code plugin, Claude's own search still looks into every
  file of the project.
- **A passkey shows that it was you, and not that you have read it all.** And whoever can change files as you on your computer, outside Rehearse, can also change Rehearse.

## Tests

**Rehearse runs on Linux, macOS and Windows.** It's tested on every push: on Linux with Python 3.9 to 3.14 and on Windows with Python 3.9 and
3.13, each from the source and again from the installed package. A Mac runs the same with Python 3.13: one
with Apple silicon or one with an Intel chip, whichever GitHub has free.

Also on every push: the review page in Chrome's, Firefox's and Safari's engines, real encrypted web services, every test inside folders
named like "Dennis Brown ü 名前 (José)", and a fresh install with the command above, used the way an agent app uses it, demo included. And
Postgres 14 to 18, directly and through a connection pooler, and the real OPA and Cedar.

```
cd tests && python -m unittest -v
```

The tests start real Rehearse servers over MCP, with a local web API, a local mail server, a second MCP server, a
stand-in GitHub, a stand-in Polar and a real git remote. They cover placeholders and causal order, partial approval,
every kind of drift, conditions, apply-now, secrets, typed schemas, bypass detection, failures, budgets, restarts,
crash recovery, the review page's access checks, and the GitHub flow from publishing to approval policies and
tampering, including this repository's own demo published and applied in separate runs, as on GitHub, and the hooks
that plugins use. `test_security.py` holds what nobody may be able to do.

**Before each version, Rehearse is attacked in eight ways** (`test_hostile.py`): something real past the approval, a step changed after the yes, a network that breaks in the middle of a payment, a
key in a code that nobody knows, a program that wants out of its wall, twelve approvals at the same moment, a computer that stops in the middle of seven changes, and a forged approval. Each test
looks at what really happened afterwards, and not at what Rehearse says.

`python bench/workflows.py` does three everyday jobs directly and then through Rehearse. It shows the time each takes, and
checks that the result is the same.

## About

Rehearse is made by Dennis Norman Brown, from a series of manuscripts on bounded-consequence security for AI agents.
Security reports go privately to [dennisgbay22@gmail.com](mailto:dennisgbay22@gmail.com) ([SECURITY.md](SECURITY.md)).
Rehearse is listed on [Glama](https://glama.ai/mcp/servers/dennisgbay22-rgb/rehearse) and
[mcpservers.org](https://mcpservers.org/servers/dennisgbay22-rgb/rehearse).

Licensed under the [PolyForm Noncommercial License 1.0.0](LICENCE.md). Commercial use needs a [plan](#pricing). The
[commercial licence](COMMERCIAL.md) has the terms.
Copyright 2026 Dennis Norman Brown.
