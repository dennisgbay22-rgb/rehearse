# Changelog

## 0.3.5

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
