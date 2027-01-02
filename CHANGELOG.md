# Changelog

## 1.0.1

Rehearse was attacked on purpose in eight ways, and what didn't hold is repaired. Please update. The eight attacks are in `tests/test_hostile.py` and run with every version from now on.

- **The same change could happen twice.** When the program that had a rehearsal open was too busy to answer for a second, `rehearse review` opened it once more. Then there were two review
  pages that knew nothing of each other, and a yes on both did the same thing twice. Now the system itself lets only one program have a rehearsal open.
- **Two rehearsals of one folder don't take each other's work away.** If you approved both at the same moment, both could say that their changes were applied, and one version of a file was gone
  without a word. Now one goes after the other. The second sees what the first has changed, and nothing of it happens before you have looked at it again.
- **Stop counts from the moment you press it.** What waits a while after your yes could still go out, although you had pressed Stop in time, if the agent kept Rehearse busy just then, for example
  with a slow website. Whoever sits at the review page also goes before the agent now.
- **Done means done.** When a service answered a change with "send it to this other address" (HTTP 301, 307 or 308, as from `http://` to `https://`), it was shown as done, although nothing had
  happened. Now it is shown as not done, with the address. The same goes for undoing, and a company's own check that leads to a page to sign in on isn't taken for a yes.
- **Half an answer goes nowhere.** If the line breaks in the middle of an answer, the change is done, and nothing after it uses the half that arrived. A page that is cut off isn't taken for the whole.
- **What may have happened already isn't ticked by itself** any more, after you open the page again. You look there first, and tick it yourself.
- **A key in a code that nobody knows.** Rehearse finds a key in the usual disguises. An agent could invent one of its own. So once it has read a key, Rehearse also counts: an address that takes more
  than a few characters along that are no words, and that the agent has read nowhere, waits for your yes. [What that can't do](README.md#limits-of-this-version)
- **A program behind the wall can't take the whole computer.** It is stopped when it runs more than 3,000 programs at a time (or more than half of what the system allows your account, as on a Mac), or takes nearly all of the memory or of the room on the disk.
- **On a Mac, too, everything that a program has started ends with it,** also a helper that went its own way.
- **Nobody writes an approval into a file.** An approval that waits for its time has a seal, made with a key that is never on the disk. After a restart of the computer you are asked again.
- **What only claims to read waits for you.** That is a tool of another server that says so, although it is called `delete_customer` or gets an `UPDATE`. And it is a GET that sets something off: an
  address of Zapier or IFTTT, one like `/orders/5/cancel`, and those where a computer in the cloud gives out its own keys.
- **Nothing keeps you waiting for ever.** A statement may take 30 seconds in the rehearsal, and a website that sends one letter at a time is given up.
- **After a power cut** the record of what was under way is there, and a file that was half written is taken away.
- **A Mac finds a file under a name with other capitals too.** Rehearse goes by the name that the disk has for it now. Before, an agent on a Mac could miss a rule of yours that
  names a folder, by writing its name with other capitals. And it could read Rehearse's own records that way, if you had put them into the project's folder. They lie in your home folder
  unless you have chosen another place.
- Two rehearsals that begin in the same second can't get the same name. And with Python 3.9 and 3.10, an agent that sends two SQL statements at once gets a clear answer.
- On Linux, `rehearse run` also works with a program that `uv` keeps in your home folder behind a link, as its Pythons are. Before, the wall couldn't be built for those.
- On Windows, a path to another computer (`\\\\server\\share`) is refused before Windows looks there and signs in as you.

## 1.0.0

Everything that Rehearse did, it still does, in the same way. What is new is about who says yes, what an agent may read, and whose rules count.

- **Approve with your fingerprint or your face** (Pro and up). Press **Fingerprint or face** on the review page, on the computer or on your paired phone. From then on, every yes takes
  your finger, your face or the code that unlocks your device, which signs exactly what you have ticked. Nobody who finds the page open can say yes for you, and no program that gets hold of its
  address. Your name stands on the receipt. [How it works](README.md#with-your-fingerprint-or-your-face)
- **A key that an agent has read leaves only with your yes** (for everybody). Rehearse knows the keys in your project's files, in your computer's environment and in what the agent reads.
  Each may go to its own service. On its way to anywhere else it is held back like a change, also in a request that only reads, and also in base64, in hex, backwards or with dots in
  between, and it isn't ticked until you tick it. On GitHub, a change with a key in it never gets into the pull request. And under each request and email stands what it has in it from your tables and files. [How it works](README.md#what-the-agent-may-read)
- **Limits on what an agent may read** (Pro and up): files, tables and their columns, websites and tools. What you name as `never` is refused, whichever way it asks. With Team you can
  lend it something for a while: `rehearse grant web --read docs.stripe.com --for 1h`.
- **A link to OPA and Cedar** (Team and up). If your company keeps its rules in one of these two programs, Rehearse asks it about every change, and the stricter answer wins. You can try
  it on your earlier changes before it counts. [How it works](README.md#opa-and-cedar)
- **Each receipt says which version of your rules applied,** so that you can find the file in your Git history that was in force. `rehearse rules FILE` checks a file and says its version.
- **An agent can take back a step of its own,** such as an email to a wrong address. The review page shows what it took back, and why.
- **A pairing link leads you back.** It works once, and a paired phone that opened it again was only told that the code was gone. Now it shows the computer and its changes.
- **`@v1` is the name for your workflows** from now on. `@v0` leads to the same version, so nothing needs to change.
- For new customers, Team is $499 a month. Pro stays at $69. Whoever has a plan already keeps its price.

## 0.3.18

- **Repaired: amounts from Postgres.** Reading a number with digits after the point (`numeric`, such as 40.50) ended in an error. It is read as it is written now, so that
  nothing is rounded. The same goes for an amount that a statement returns (`RETURNING`), and a condition can compare it.

## 0.3.17

- **What Pro and Team add comes with a plan, on public repositories too.** Until now a public repository had all of it without a key, whoever it belonged to. What is free
  stays free there: the agent's changes wait on the pull request, and a comment approves them. If your repository uses more than that, such as undo, rules, a budget, an
  approval policy or applying on merge, give the Action the key of your plan in `license-key`. Until then nothing is applied there, and Rehearse says what is missing.
- **Companies need a plan for their public repositories as well.** The [commercial licence](COMMERCIAL.md) says so from this version on. Where an organization's repository has
  no key, the answer to an approval says it too.

## 0.3.16

- **Nothing goes around your approval** (Pro and up). `rehearse run claude`, or `codex`, `grok`, `copilot` or `agy`, starts your AI app with all its own tools in a copy of your
  project, behind a wall that the operating system builds. What it changes appears on the review page while it works, and nothing is real until you say yes. So you needn't turn
  its tools off any more, and it needn't ask you before each step. Databases, web requests, email and your other tools it gets through Rehearse, in the same list. Your API key
  stays outside: the app gets a word that only opens Rehearse's door. On Linux, macOS and WSL 2.
- **The Team plan is for up to 25 people.** Larger companies take Production Control. Prices stay the same.
- **Another wall can take the place of Rehearse's own,** for that app and for programs and tests: `--wall COMMAND`. What such a command has to do is written at the top of
  [`walls.py`](rehearse/walls.py). What happens behind it waits for you, whichever wall it is.
- **Repaired:** some projects have names that look like Rehearse's placeholders, such as Red Hat's `rh-python36` and `<rh-accordion>`. Their files were refused, or couldn't be
  approved. In files, such names now stay as they are, and the review page points at a new one, because it could also be a placeholder that the AI copied wrongly.
- **A secret works after the AI app is closed too.** `rehearse review` takes `--secret NAME@host`, as `rehearse serve` does. Without it, a request that needs the secret couldn't be
  sent from the page any more.

## 0.3.15

- **`/rehearse:review` opens the page at any time.** Until now it opened only while something was waiting, so nobody could pair a phone before the first job.
- **The wall around programs is tighter on Linux.** Programs in a rehearsal can open the kinds of sockets that builds and tests use, and no others. The rest
  lead into seldom-used parts of the kernel, where holes have been found again and again.
- **Repaired on Windows:** Windows refuses to replace a file while a virus scanner or another window is looking at it. That could end a step with "Access is
  denied", or stop the alerts to phones until the next start. Rehearse now waits for that moment to pass. And when two things change the list of phones at
  the same time, on any system, both are kept.
- **Two weeks to try a plan.** A free trial lasts 14 days now, for each paid plan. And a company may use the free version at work for up to 31 days to find
  out whether it fits, without a plan: [TRIAL.md](TRIAL.md).
- **The largest plan is called Production Control,** and its package, Rehearse Enterprise 0.5.0, does two things more: agents are offered only the tools that
  you approved, as they were then, and secrets can come straight from your own vault.

## 0.3.14

- **Rehearse is a plugin for Copilot CLI and Antigravity CLI too.** As in Claude Code, Grok Build and Codex: type `/rehearse:task` and a job, your AI does all of it, and every change
  waits on the review page until you say yes. In both, the app itself keeps its AI to Rehearse's tools and those that look something up, for as long as the rehearsal lasts. In
  Antigravity that also holds for the helpers that its AI starts. [All plugins, and how to add them](https://dennisgbay22-rgb.github.io/rehearse/plugins.html)
- **A change to a SQLite database that begins with `WITH` is counted.** The agent was told that it changed 0 rows, and Rehearse didn't notice when the same statement would change
  another number of rows than in the rehearsal. Now it does, as with every other change, and stops.

## 0.3.13

The biggest update so far. There is no 0.3.12: all of it comes at once.

- **Approve from your phone** (Pro and up). Leave your desk while your agent works: your phone rings when something waits, shows you the same review page, and you decide there. Pair
  it once, with "On your phone" on the review page or `rehearse phone` in a terminal: its camera reads a code, and both show the same number. What goes between the two is sealed
  with a key that only they have, so the relay in the middle can't read it, change it or say yes for you, and it keeps nothing. Settings and keys stay on the computer. With Team,
  several phones can be paired: all of them ring, and the first answer counts. A company can run [the relay](tools/phone_relay) itself.
- **Rehearse is a plugin for Claude Code, Grok Build and Codex.** Type `/rehearse:task` and a job, and your AI does all of it while every change waits on the review page until you say
  yes. During a rehearsal the app itself keeps its AI to Rehearse's tools and those that look something up, also in the mode where it approves everything by itself. The page's
  address goes straight to your browser, works once, and is never told to the AI. Installing a plugin changes nothing about how your AI works otherwise.
  [All plugins, and how to add them](https://dennisgbay22-rgb.github.io/rehearse/plugins.html)
- **Time to change your mind** (Team and up, and public repositories). What can't be taken back, such as an email, a refund or a committed database change, can wait a while after
  you approved it, and a button still stops it. What could be undone happens at once. Tick the box beside the Apply button, start Rehearse with `--wait 10m`, or put `"wait": "10m"`
  in `rules.json` (then nobody can skip it) or in `.github/rehearse.json` (`/rehearse stop` stops it there). You can close the page and the agent's app meanwhile. When the time is
  up, everything is checked once more first.
- **As an extra, the agent can run programs and tests.** With `run_program` they run in a copy of the workspace that has the staged changes in it, behind a wall that Linux
  (Bubblewrap) or macOS builds: no network, no keys, and nothing outside the copy can be changed. What a program changes is staged and waits for you. Without a plan they run five
  times a day, and the review page shows how many runs are left. With Pro and up there is no limit. `--no-run` switches it off.
- **Nothing happens unless the tests pass** (Pro and up). Tick "Must pass first" on the review page, use `--tests "npm test"`, or put `tests` in `rules.json`. They run once
  more on exactly what you ticked. If one fails, nothing happens.
- **Websites for programs** (Pro and up): `--website registry.npmjs.org` lets them download packages there, and reach nothing else.
- **On a small screen, Apply takes you to what you haven't seen.** If some of the changes haven't been on it yet, it goes to them first, and only the next press approves.
- **`rehearse demo` and the [live demo](https://dennisgbay22-rgb.github.io/rehearse/demo.html) repair a program and test it.** In the live demo the tests run in your own browser.
- **A read that would change something is no longer sent at once.** Some servers take the real method from a header or from the address, such as
  `X-HTTP-Method-Override: DELETE` or `?_method=DELETE`, and Telegram and Slack also change things on a GET. Rehearse took such a request for a read,
  and reads are real. Now the agent is told to make it as a change, and that waits for you.

## 0.3.11

All of this is about pull requests. It was tried out on GitHub itself, with several hundred difficult texts in every kind of place that a comment has.

- **What an agent wrote is shown letter for letter.** GitHub makes something of its own out of some texts, and then an approver sees something else
  than what will happen: "$30$" became a formula, ":x:" a picture, a commit's number was cut to seven characters, an issue's address to "#12",
  and an address with an & in it was shown with "&amp;amp;". In the list, the details and Rehearse's answers, such a text now stays as it is.
- **A change's number is only a number.** Rehearse counts its changes #1, #2 and so on, and GitHub took these for the issues and pull requests of
  your repository: it linked to them, and wrote a note under each that it had been mentioned. So did the commits in which Rehearse records
  what was applied, and a "#12", "GH-12" or "/issues/12" in what an agent wrote. Notes that GitHub has written before stay where they are.
- **What an agent writes notifies nobody.** An "@name" in it could still do that, if a slash, a dot or a hyphen stood before it, as in "packages/@name",
  or if there was a formula in the same comment. When changes were applied by merging, the receipt could say "@a merge" and call the person of that name.
- An address that a service gave back, such as the one of a new issue, is a link that says exactly where it leads.
- Lists that are already waiting for approval stay good. If yours shows one of these texts in the old way, Rehearse writes it again and asks you to look
  once more.

## 0.3.10

- **A badly written web address is refused at once.** An address such as `https://api.example.com: POST /refunds`, one with a space in it, or one
  with an impossible port was accepted, and only failed after someone had approved it. The agent now hears straight away what is wrong, and
  can correct it. A rule never takes such an address for the real place either. Nothing was ever sent to a wrong place by this.
- **Your AI judge hears the whole story.** It gets what has already happened as well (`already_happened`), and the values that go with a database
  statement (`params`). Without them it took an email about a refund that a rule had allowed for a promise that nobody keeps. If you
  copied `examples/judge.py`, take the new instructions from it.
- **Your own checks and judge work on Windows with every letter.** With an é or a 日 in a change or a folder's name, a program there could stop, or
  read something else.

## 0.3.9

Rehearse can tell a $40 refund from a $4,000 one. Everything here is optional: without rules, nothing is different.

- **Rules** about amounts, recipients, tables and rows, which allow, ask or block. What a rule can't tell counts against the change.
  They come with Pro, as do your own checks, one rules file for the whole company, and alerts on a phone.
- **Grants (Team):** let agents do something by themselves for a while, with a limit.
- **Escalation (Team):** other people are told, and may approve, once something has waited too long.
- **Your own checks** before and after changes happen.
- **A second opinion (Team)** from an AI of your own, which decides nothing, and notes on what stands out, without AI.
- **Alerts on your phone,** through the free ntfy app: `REHEARSE_NTFY_TOPIC`.
- **For plugins:** they can choose which of another server's tools are offered, and give secrets from a place of their own.
- Budgets take a minute as well: `web=30/minute`.
- For new customers, Pro is $69 a month and Team $399. Whoever has a plan already keeps its price.

## 0.3.8

Everything that the plans promise was checked again on the released version, installed as a customer does. This is what that turned up.

- **A server that breaks down hasn't said no.** After an answer such as HTTP 500 or 504, a change was shown as "did not happen",
  although the service may have done it. It says "may or may not have happened" now, and what to know before you retry. A clear
  refusal, such as HTTP 403, is still a failure.
- **Taking something back can be tried again.** When Stripe refused a refund, for example because the balance was too low, it gave
  the same answer to the next try too, for a day. A new try is a new request now, unless the first one may have gone through.
- **With a signed Enterprise licence, Rehearse connects to nothing by itself,** as its guide says. It still looked for a newer
  release once a day. `REHEARSE_UPDATE_CHECK=1` turns that back on.
- **Alerts on GitHub.** On a private repository, the step that publishes needs your licence key to say that changes are waiting. It
  says so now, where it told people with a Team plan to start a trial. The README shows how to set it up.
- **When GitHub has a problem for a moment,** the same is asked again, for a quarter of a minute, where a single HTTP 500 ended the
  run. When the list on the pull request can't be written after something happened, the reply says what did.
- **A connection to Postgres that breaks before it is signed in** is made again. Hosted databases move to another machine now and then.
- **A Python file at the top of your repository can't get in the Action's way.** With a `platform.py` or a `types.py` there, for
  example, publishing failed, because Python took it for its own.
- **Alerts in Slack** have a link to the pull request instead of a button. Slack put a warning beside the button when someone pressed
  it. A long list of what changed says how many more there are at its end, so that it always fits in a message.
- **A key that isn't valid any more** is most often one from before a change of plan. The message says where to find the new one, where
  it only offered a trial.
- When a changeset needs something that the approval workflow doesn't have, such as a plugin for its database, the workflow says so
  on the pull request. It stopped without a word before.
- The README has the engineering behind Rehearse, with the tests for each part, and every paid feature has a heading of its own.
  The thank-you page says how to use your key on a computer, and where to find what your plan has.

## 0.3.7

**Postgres comes with every paid plan now**, and is free on public repositories. It was part of Rehearse Enterprise. Start Rehearse with
`--database postgres://...`, or give the Action the URL in `database`. There is nothing else to install.

- **Security, for everyone who has used Postgres through Rehearse Enterprise 0.4.0 or 0.4.1.** Some statements could end the
  transaction a rehearsal runs in, or act outside it, so that a change was real before anyone approved it. They are refused now,
  however they are written. Update Rehearse itself (`pipx upgrade rehearse`; workflows that use `@v0` have it already). The
  Enterprise package needs no update: Rehearse uses its own Postgres client from now on.
- **An address whose password can't be told apart from the rest is refused.** When a password had a `/`, `?`, `#` or `[` in it that
  wasn't written as `%2F` and so on, the address was shown and stored with the password. If yours was like that, change the password.
- **Nothing is done twice when the connection breaks while Postgres commits.** Rehearse asks the database whether the transaction
  happened, at once or the next time you check or approve the change.
- **On GitHub, the approval workflow connects only to the database that it names itself** in `database`. An address that only the
  branch has gets no connection, and so no password.
- Signing in to Postgres is tied to the encrypted connection where the server offers that (SCRAM-SHA-256-PLUS). `channel_binding=require`
  and `sslrootcert=system`, which hosted databases put in their addresses, do what they say. With your own `sslrootcert`, only
  certificates from that authority count. A server that asks for the password itself, over a network and without encryption, doesn't
  get it, unless the address says `sslmode=disable`.
- A list in `params` is an array where Postgres wants one, as in `WHERE id = ANY($1)`, and JSON everywhere else.
- **A real value can't become a piece of a statement**, on SQLite and Postgres alike. A placeholder in quotes was always escaped. One
  without quotes now becomes a number, `NULL` or a quoted text, so whatever another service answers stays one value.
- An agent on Postgres can read the tables and columns that it has added itself, before they are approved. A query that uses a
  result that doesn't exist yet says so, and one that returns over 100,000 rows or 64 MB is stopped.
- `PGPASSWORD` isn't handed on to other servers when Rehearse uses a database itself.

## 0.3.6

Take back what happened, see what would happen, and approve with your whole team. Workflows that use `@v0` get this version by
themselves; on a computer, run `pipx upgrade rehearse`.

Before you update:

- **Security: other servers don't get your bound secrets any more.** A server that Rehearse stands in front of was started with
  everything in Rehearse's environment, so one with a tool that shows its settings could show the agent a `--secret` value. It
  no longer gets those, nor Rehearse's own settings, nor the run's `GITHUB_TOKEN`, and secrets are hidden in what it answers. If a
  server needs one, give it in the server's own `env` in the servers file.
- **To use the new check, or apply on merge, copy the workflow from the README again.** It now also starts for pull requests
  and merge queues.
- **On a computer, a budget for every agent together now comes with the Pro plan.** One that you've already set with
  `rehearse budget` keeps counting. If an agent app's settings have one, such as `--budget email=20/day`, save your key with
  `rehearse key` first, or take it out: without the plan, Rehearse says so and doesn't start there.

Free:

- **What if?** Type a pretend result and see what every waiting change would do: on the review page, with
  `/rehearse what if 1.total=50`, or for the agent with `rehearse_status`.
- **Files of any kind and size.** Copy, move, pictures, base64, texts over 5 MB, up to 100 MB each (`--max-file`).
- **Better branches.** `else #3` for the other case, and `exists`, `empty`, `len`, `lower`, `contains`, `starts`, `ends`,
  `matches` and `days_since` in conditions.
- **Requests checked against the API's own description** (`--api openapi.json`), and placeholders against what an answer
  is described as having, before anyone is asked to approve.
- **Finding things in a big changeset**: search, filters, open all, and links between connected changes.

Pro (and free on public repositories):

- **A `rehearse` check on every pull request**, which you can require before merging, and `apply-on: merge`.
- **Pull requests with hundreds of changes.** About a thousand fit now, where a few hundred stopped with an error. What the
  comment can't show in full is one link away, on pages in the branch that nobody can change unnoticed. And files are
  committed together: approving 120 of them took hundreds of pushes, and now takes two.

Team (and free on public repositories):

- **Undo.** Take back what happened, from the review page or with `/rehearse undo 2`. Rehearse knows how on Stripe, Slack,
  GitHub, Notion, HubSpot, Asana, Trello, Google Calendar, Jira, Zendesk and Twilio; the agent or a file (`--undo`) can
  say how for others. Before you approve, each change says whether it can be undone. If an approval stops partway, you're
  offered to take back what had already happened.
- **GitHub teams and code owners** as approvers.
- **Alerts** in Slack, Microsoft Teams or any webhook when a person is needed.

Also:

- **A refused request can be retried.** After a clear refusal (a declined card, say) the retry gets a new idempotency key.
  With the old one, services such as Stripe answered with the first refusal again for a day, even once the cause was
  fixed. After an unclear outcome the key stays the same, so nothing happens twice.
- Slack's refusals count as failures now, although Slack sends them with HTTP 200.
- Each request's own reference at the service (such as Stripe's `req_...`) is kept in the receipt, for their support.
- Where only part of a long difference is shown, it says how many lines are missing and where the whole file is.
- `rehearse setup` checks its options at once, takes `--api` and `--undo`, and writes full paths for Cursor and Claude
  Desktop, which start servers in any folder.
- The first comment on a pull request says only what the agent's own job can know. It warned about email settings, secrets
  and licence keys that were missing there, although the approval workflow had them.
- An agent's run that has no pull request, in a repository whose settings don't let runs open one, now gives you a link to open
  it, and the changeset is posted there. It stayed in its branch before, where nobody saw it.
- A tool that answers with an error when it's asked again counts as one that can't be read, not as a different answer.
- Rehearse Enterprise 0.4.0 and 0.4.1 work with this version as they are.

## 0.3.5

**Security.** Checking Rehearse's own code before an outside review turned up ways around an approval, and a way for a
secret to leave its host. Every earlier version has them, so please update. Workflows that use `@v0` get this version by
themselves; on a computer, run `pipx upgrade rehearse`.

Secrets:

- **A secret could follow a redirect.** When the server it's bound to answered with a redirect to another site, the
  secret went there too. A request that carries a `${secret:…}` is no longer followed to another site; the redirect is
  the answer. Other requests are still followed, without the headers they were given.
- A secret is also hidden when it comes back encoded for a URL, in JSON or in base64, or in an error message.

On pull requests:

- **Someone else's comment could pass for the changeset** on a public repository, so that `/rehearse apply` included
  changes the approver had unticked. Only the comment that Rehearse posted counts now, and only while it shows exactly
  what is in the branch. If it was edited to show something else, it's written again and you're asked to look.
- **An unticked change could still be applied:** when the agent's own text held a line that looked like a ticked box,
  when two boxes were clicked within seconds of each other, or when another ticked change needed it. Boxes are read only
  from the changeset's own list, as they are at that moment, and what needs an unticked change waits with it.
- **Two approvals at the same moment could do a change twice** where the workflow had no `concurrency` setting, as in the
  README's example. Only one run at a time works on a changeset now, and another waits for it. Please add the setting as
  well: the README and `rehearse github init` have it, and with `queue: max` no command is dropped.
- **A command could count for a changeset published after it was written.** It's for the one you saw.
- **Approval policies are stricter.** An approval covers what was ticked when it was given. Each person's latest word
  counts, so asking for changes takes an approval back. A bot's word doesn't count, nor a comment that someone else has
  edited. The default branch's rules and budgets always count too, whichever branch the pull request is for. A misspelt
  rule in `.github/rehearse.json` is refused rather than ignored.
- **What the agent read stays out of the repository.** Answers, rows and files were kept whole in the pull request's
  branch, to compare at approval. Now only fingerprints are, which still tell whether something changed, and where.
  Folders that older versions left in `.rehearse/` still hold them.
- **Someone who can push to the branch can't slip anything into a changeset.** Placeholders, servers, databases, reads
  and discarded changes are sealed as the changes already were, the comment names the command that starts another
  server, and looking again at what the agent read never does more than read.
- Publishing the same changeset again never asks for what has already happened, and on a runner that keeps its files, a
  session belongs to the job that made it.
- `/rehearse` in a code block is an example, not a command. Text from the agent or a service can't format, link, hide or
  notify anyone. When a run stops halfway, it says so on the pull request, with what it had done.

On your computer:

- **What you approve is what you saw.** If the agent changed something after you last looked, nothing is applied, and
  you're shown how it is now.
- Characters that show nothing, or turn the text around them, are written out, such as `[U+202E]`. On the review page,
  only the page's own script can run.
- A tool with a reading name ("query", "search") that is asked to change something is staged. Its server can still say
  otherwise, and so can `--read-tool`.
- An agent can't read `.git/config`, which can hold the repository's password, change anything in `.git` or `.rehearse/`,
  or write through a folder that became a link to somewhere else after the rehearsal.

New:

- **Budgets across agents.** Limit what may really happen in a period, counted over every agent together. On a
  computer: `rehearse budget email=20/day web=100/week` (or `--budget email=20/day` in an agent's settings). On
  GitHub: `"budgets": {"email": "20/day"}` in `.github/rehearse.json`, for every pull request of the repository, with
  every paid plan. It's checked at approval: going over applies nothing and says when there's room again. Two approvals
  at the same moment can't both take the last place, and what didn't happen after all isn't counted.
- The review page and the changeset comment show what is left of the budget.

## 0.3.4

- Rehearse Enterprise works on private GitHub repositories. Enterprise licence keys were refused there as "not valid",
  because only Pro and Team keys were looked up.
- A signed Enterprise licence works there too, with no key and no internet access: put it in the step's `env` as
  `REHEARSE_LICENSE`. If it can't be used, the pull request says why.

## 0.3.3

- Rehearse says when a newer release is out: one line on the review page and in the terminal, with the command to
  upgrade and a link to what's new. It looks at most once a day (one request to GitHub, in the background) and
  never installs anything. `REHEARSE_NO_UPDATE_CHECK=1` turns it off; it's off on CI, in GitHub Actions and in
  the demo.
- The install command is the tested release, `pipx install git+https://github.com/dennisgbay22-rgb/rehearse@v0`:
  the same version GitHub Action users get. `pipx upgrade rehearse` updates it.

## 0.3.2

- Rehearse starts in a moment on macOS too. Python's web server asked the network for the computer's name every
  time it started, and some Macs wait about half a minute for that answer, long enough for agent apps to give up
  on the MCP server. The review page and the demo now skip that question.
- No false "this answers differently now" for values that tick once a second. Rehearse ignores what differs
  between two quick reads (a clock, a request id), but a timestamp with one-second steps, or a server on a
  coarse clock, often looks the same in both, so it was reported as a change and held the approval up. When a
  web page or tool answer looks different, Rehearse now reads it once more a second later before calling it a
  change. Real changes are still caught.
- Emails to people whose names have accents (Zoë, José) go out. The mail server was handed the whole
  `Name <address>` instead of just the address, which fails for names beyond plain English letters. Domains
  in other scripts (bücher.de) go out in their standard ASCII form.
- When a mail server refuses an email, Rehearse says it wasn't sent, instead of "may or may not have been
  sent".
- Encrypted connections work with Python from python.org on a Mac before its "Install Certificates" step:
  when Python trusts no certificate at all, Rehearse uses the system's own list. Certificates are always
  checked.
- The review page has its own tab icon, so browsers no longer ask the review page for one without its key (the
  Enterprise audit trail logged that as a refused request). Command output never crashes on a folder name the
  terminal can't show.
- New tests: the review page in a real browser (ticking, unticking, applying, discarding, a phone-sized screen);
  text in many languages through files, the database, web requests and email; real encrypted web services;
  every test inside folders named like "Dennis Brown ü 名前 (José)"; and a client check that installs with
  the README's command, runs `rehearse setup`, uses Rehearse as an agent app does and runs the demo.
- The tests run against the installed package as well as the source, on every system, so a file missing from
  the package can't slip through. Windows is tested with Python 3.9 as well as 3.13.

## 0.3.1

- Emails go out straight away on macOS: Rehearse no longer waits for a DNS lookup of the computer's full name
  before talking to the mail server (`REHEARSE_SMTP_HELO` sets the name it gives, if a server needs a particular one).
- The tests run with a watchdog on CI, so a hang shows exactly where it is.

## 0.3.0

- **Plugins.** Rehearse now has hooks for extensions: notices of everything that happens (for audit trails),
  other databases behind the `sql` tool, a guard in front of the review page, extra options and commands. Rehearse
  Enterprise uses them for sign-in with your identity provider, an audit trail for SIEM tools, Postgres and offline
  licences.
- **Who did what.** Every apply, discard and decline is attributed: to the signed-in person, to the GitHub user who
  commented, or to this computer's user.
- `--database URL` (`sqlite:///file.db` built in; `postgres://...` with Rehearse Enterprise). Passwords are never
  stored or written into settings files.
- `REHEARSE_CA_BUNDLE` trusts your company's certificate authority alongside the system's, for TLS-inspecting proxies
  and internal services. `HTTPS_PROXY` and `NO_PROXY` are honoured as before.
- The GitHub Action takes `database` and `enterprise-path` inputs.
- The Team plan is $299 a month; Enterprise is custom, from $1,500 a month.

## 0.2.0

- **Rehearse on GitHub.** A GitHub Action: an agent's changeset is posted on its pull request with a dependency
  diagram, a box per change and every detail. Untick a box and what uses it unticks too. Approve with
  `/rehearse apply`, from anywhere including the GitHub mobile app. Runs in your own GitHub Actions with your own
  secrets; the receipt stays in the pull request. The changeset in the branch is tamper-evident.
- **Approval policies** (Team plan on private repositories): required approvals per kind of change, and named
  approvers, read from the base branch.
- **Typed tools take placeholders.** Other servers' tools accept a placeholder wherever their schema would refuse
  one; the real values are checked against the tool's own schema before the call.
- **Conditions.** `when="rh-….total > 100"` on web requests, emails and other tools' actions: checked with real values
  at approval, so an agent can branch on results it can't see yet. `accept_status` and `rh-…._status` for HTTP.
- **`rehearse_apply_now`.** When an agent truly needs a real result to carry on, it asks; you apply that change early
  from the review page, and the agent continues with the real value.
- **Secrets bound to hosts.** `${secret:NAME}` is filled in only for the hosts the secret is bound to, never shown to
  the agent, never stored.
- **Changes made around Rehearse are shown** at review, so a bypass is never silent.
- **`rehearse setup`** for Claude Code (also turns off its own file and shell tools for the project), Cursor and
  Claude Desktop.
- An in-browser live demo, and a demo that runs on this repository's own pull requests.
- `rehearse review` and the other commands show their output at once, also when it goes through a pipe or a log.
- A changeset committed to a pull request is kept byte for byte on every operating system, Windows runners
  included, and GitHub folds it away in the pull request's diff.
- `rehearse demo` works on Windows: its notes file is written with the same line endings everywhere.

## 0.1.0

- The first version: files, SQLite, web requests, email and other MCP servers' tools staged into one changeset;
  placeholders for results that don't exist yet; replay-and-compare and double-read drift checks; exactly-once
  apply with crash records; budgets; a local review page.
