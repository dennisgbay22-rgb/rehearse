# Security policy

Rehearse stands between AI agents and real systems, so a flaw in it can let an agent do something nobody approved.
Please report one privately first, not in a public issue.

## Supported versions

| Version | Supported |
|---|---|
| 0.2.x | Yes |
| 0.1.x | No |

## Reporting a vulnerability

- **On GitHub (preferred):** use **Security → Report a vulnerability** on this repository.
- **By email:** write to Dennis Norman Brown at [dennisgbay22@gmail.com](mailto:dennisgbay22@gmail.com), with
  "rehearse security" in the subject.

Include the version (`rehearse --version`), how Rehearse was started, and the shortest sequence of tool calls that
shows the problem. You will get a reply, and credit in the changelog if you want it. Please give a fix the chance to
ship before you publish the details.

## What counts

- **An effect that escapes the rehearsal.** Anything an agent does through Rehearse that changes the real world
  before it is approved: a file, a row, a request, an email, another tool's action.
- **Something applied that wasn't approved.** A change that happens though it was unticked or discarded, or happens
  twice.
- **A placeholder that leaks.** A request, email, file, statement or tool call sent with an `rh-…` placeholder still
  in it, or a value escaped wrongly for where it lands.
- **A drift check that misses.** A real change to a file, a database answer or something the agent read that
  approval doesn't report.
- **A secret that leaks.** A `${secret:…}` value sent to a host it isn't bound to, shown to the agent, written to
  disk, or committed to a repository.
- **The review page or the GitHub integration reachable by someone who shouldn't reach it.** For example, applying
  changes without the page's key, from a fork, without write access, or around an approval policy; or a changeset
  changed after review and applied anyway.

## Out of scope

The limits in the README are known: tools an agent has outside Rehearse can change things directly (Rehearse shows
such changes at review, but can't prevent them), and a service that ignores `Idempotency-Key` can still do a change
twice if you retry one marked "may or may not have happened".
