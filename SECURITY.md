# Security policy

Rehearse stands between AI agents and real systems, so a flaw in it can let an agent do something nobody approved.
Please report one privately first, not in a public issue.

## Supported versions

| Version | Supported |
|---|---|
| 0.3.7 and newer | Yes |
| Older | No: please update |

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
- **A yes from a phone that nobody paired.** Or anything that the relay, or somebody who has seen the pairing code, can read, change or make up between a computer and its phone. And
  anything that a paired phone can do beyond deciding about changes, such as seeing a key or a setting.
- **What the agent read ending up in a repository.** Only fingerprints of it belong there.
- **A program that gets past its wall.** Anything that a program run with `run_program` changes outside its copy of the workspace, reaches over the network,
  or reads of your keys, your documents or another project. And anything that it leaves in the copy and that then makes Rehearse itself do something.

## Out of scope

These limits are known:

- **What a program in a rehearsal can see.** It sees the system's own folders, and languages and tools in your home folder. What it prints goes to the agent.
- **Websites that you name for programs.** What a program does there is real at once.
- **That a phone is paired, and when it is used.** The relay's host, Cloudflare, sees the two internet addresses, the times and the sizes, as with any website. It doesn't see what is
  said. A company can run the relay itself.
- **Whoever holds your unlocked phone** can approve with it. Remove a lost phone on the computer; from then on it opens nothing.
- **The kernel.** Programs behind the wall use the same one as everything else. If you run code from people who mean you harm, use a virtual machine as well.
- **Tools an agent has outside Rehearse** can change things directly, and Rehearse's own files with them. Rehearse shows such changes at review,
  but can't prevent them, unless the app was started with `rehearse run`.
- **Reads are real.** An agent can put what it has read into the address of a page it asks for. A key waits for your yes then, also in
  disguise, and after the agent has read one, so does anything that isn't words. What it says in plain words goes out. For work with private
  data, name the only websites that it may read (`reading.web.only`), start Rehearse with `--no-http`, or use a network that only reaches the
  hosts you choose.
- **A token in the agent's hands.** In GitHub Actions, an agent that holds a token that can write to the repository can
  act without Rehearse. Check out with `persist-credentials: false`, as [the example](examples/github/agent.yml) does,
  and keep the token out of the agent's environment.
- **People with write access** to a repository can already run workflows with its secrets. An approval policy keeps an
  agent, or a hurried colleague, to the rules. To stop someone who sets out to break them, run the approval workflow in a
  GitHub environment with required reviewers.
- **A service that ignores `Idempotency-Key`** can still do a change twice if you retry one marked "may or may not have
  happened".
