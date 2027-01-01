# Rehearse

**Let Claude finish the whole job. Then decide if it happened.**

Files, database, web requests, email: every change waits on one page. Nothing is real until you say yes.

![Rehearse's review page, with the changes that Claude made in a rehearsal, waiting for a yes](./review.png)

## How it works

Type `/rehearse:task` and the job, in your own words:

```
/rehearse:task Remind every customer whose invoice is late, and mark them as reminded
```

1. **Claude does all of it.** What it reads is real. What it changes is held back, and Claude sees it as done, so it can work to the end. It runs your tests too, in a copy of the project that has its changes in it.
2. **You get one page.** It opens in your browser and shows every change in full: each line of a file, each row of a table, each email.
3. **You tick what may happen.** Only that happens: once, in the right order, and only if nothing has changed underneath in the meantime.

`/rehearse:review` opens the page again whenever you like. What you haven't decided on is kept.

## Approve from your phone

[![A phone in front of a computer. On both is the same review page. Above them stands: Nobody refunded Alan.](https://dennisgbay22-rgb.github.io/rehearse/assets/phone.jpg)](https://dennisgbay22-rgb.github.io/rehearse/#phone)

Leave your desk while Claude works. When something waits, your phone rings. Read it wherever you are, untick what shouldn't happen, and approve the rest. It happens on your computer. [Watch it](https://dennisgbay22-rgb.github.io/rehearse/#phone)

Pair your phone once: press **On your phone** on the review page, and point the phone's camera at the code (or copy the code over). Both show the same number, and you press **Yes, it's my phone**. After that, leave Claude Code open and go. Nobody on the way can read along, or say yes for you. It comes with the Pro plan. With Team, more than one phone can ring, and the first answer counts.

If a yes has to be yours alone, press **Fingerprint or face** on the page, on the computer or on the phone. From then on your device asks for your finger, your face or its PIN each time, and signs exactly what you ticked. This comes with the Pro plan too.

## Install

In Claude Code:

```
/plugin marketplace add dennisgbay22-rgb/rehearse-plugin
/plugin install rehearse@rehearse
```

It needs Claude Code 2.1.340 or newer, and Python 3.9 or newer as the command `python3`. To run programs and tests on Linux, it also needs [Bubblewrap](https://github.com/dennisgbay22-rgb/rehearse#programs-and-tests); a Mac has what it takes, and on Windows itself they can't run in a rehearsal yet. It works in Claude Code, and in the Claude desktop app when Claude works on your own computer.

Installing it changes nothing about how Claude works. Claude keeps its own tools and permissions, and Rehearse does something only when you ask for a rehearsal.

## Three jobs to try

- `/rehearse:task Write a file called WELCOME.md that explains this project to a new colleague in five sentences`
- `/rehearse:task Rename notes.txt to ideas.txt, and correct every file that mentions the old name`
- `/rehearse:task Look at orders.csv and write a thank-you email to everyone who ordered for the first time`

## What is held back

| | Real at once | Held back until you approve it |
|---|---|---|
| **Files** in the folder that Claude Code is open in | Reading | Every new, changed, copied, moved or deleted file |
| **Web requests** | GET, HEAD and OPTIONS, after Claude Code's usual check or question | POST, PUT, PATCH and DELETE |
| **Email** | Nothing | Every email |
| **A database**, if you give Rehearse one | Reading | Every change to it, as one transaction |
| **Programs and tests** | They run at once, but in a copy of the project: without internet, and without your keys | Every file that they change |
| **Other tools** (MCP servers), if you put Rehearse in front of them | The tools that only read | Everything else that they would do |

## Why Claude can't get around it

- The job is done by an agent that has Rehearse's tools and a few that only read: Glob, Grep, WebSearch and WebFetch. It has no shell and no other way to change a file. Claude Code itself sees to that.
- Programs and tests run behind a wall that your operating system builds. They can't change anything outside their copy of the project, and they reach no network. If the wall can't be built, nothing runs.
- A key that Claude could have read, in your project's files or in an answer, leaves only with your yes, also in a request that only reads.
- Claude can ask for the page to be opened, but it is never told where the page is. The address goes to your browser and works once. Only you can say yes.
- If the agent isn't there, Claude Code refuses to run the job. It never falls back to an ordinary agent.

Outside a rehearsal, Claude works as it always does, with its own tools and Claude Code's own questions. To hold back everything in a whole session, start Claude Code with `claude --agent rehearse:rehearsal`. If it then asks about each of Rehearse's tools, add `--allowedTools mcp__plugin_rehearse_rehearse`.

## What it runs, keeps and sends

- **Runs:** one small Python program on your computer, which Claude Code starts with each session. Until you ask for a rehearsal, it only says which tools there are. In a rehearsal it shows you the review page, at an address that only your own computer can reach, and opens it in your browser. It starts the programs and tests that Claude asks for behind a wall, in a copy of the project that is deleted when the session ends.
- **Keeps:** the changes that are waiting and a record of what was decided, in a folder called `.rehearse` in your home folder. You can delete it whenever nothing is waiting.
- **Sends:** only what your job needs, which is what Claude reads from the web, and the web requests and emails that you approve. If you enter a licence key, it is checked with Polar (`api.polar.sh`), where the plans are sold, at most once a day. If you enter an address for alerts, it gets the titles of the changes that wait, and the names of the folder and the computer. If you pair a phone, what it shows goes there through our relay at Cloudflare, sealed so that only your two devices can read it. [The relay](https://github.com/dennisgbay22-rgb/rehearse/tree/main/tools/phone_relay) keeps no message and writes no log. Alerts come through the service that your phone's browser uses for all alerts, and it can't read them either. Nothing else is sent, to us or to anybody.

## Settings

None of them is needed to start. Type `/plugin`, choose **rehearse** on the Installed tab, then **Configure options**. What you save counts at once:

- **Licence key:** for a paid plan.
- **When a rehearsal is done:** whether the review page opens by itself, or waits until you ask for it.
- **Database:** a SQLite file, or a Postgres address (Pro plan and up).
- **Other tools:** a file with MCP servers whose actions should wait for you too.
- **Mail server:** for sending the emails that you approve. Without it you can still rehearse them.
- **Alerts:** a paired phone needs no address. This one is for others who should hear when changes wait for you: a topic of the free [ntfy](https://ntfy.sh) app for your phone (Pro plan and up), or a webhook of Slack, Microsoft Teams or another service (Team plan and up). Anyone who knows such an address can use it, so treat it as a password.
- **Budget:** how much all the agents on the computer may really do together, such as `email=20/day, web=100/day` (Pro plan and up).
- **Programs and tests:** whether Claude may run them in a rehearsal at all.
- **Tests that must pass:** a command, such as `npm test`. When you say yes, it runs once more on exactly the changes that you ticked, and nothing happens if it fails (Pro plan and up).
- **Time to change your mind:** such as `10m`, up to a day. What can't be taken back, such as an email, waits that long after you said yes, and the page has a button that still stops it. The rest happens at once (Team plan and up).
- **Websites for programs:** programs in a rehearsal have no internet, except for the websites named here, such as `registry.npmjs.org`. What a program does there is real at once (Pro plan and up).
- **Rules:** a file that says, for example, that small refunds go ahead, large ones wait, dropped tables are blocked, and which tables and websites Claude may read (Pro plan and up). It can also name your company's own policy in OPA or Cedar (Team plan and up). [How to write one](https://github.com/dennisgbay22-rgb/rehearse#rules). Keep it outside the folder that Claude works in, so that only you change it.

## Free and paid

Rehearse is free for personal and noncommercial use. A company that uses it for its business needs a plan after [trying it](TRIAL.md) for up to 31 days, and plans add more: approving from your phone and with your fingerprint or face, programs and tests without a limit, tests that must pass before anything happens, Postgres, rules, limits on what may be read and a budget for all your agents with Pro, and more than one phone, time to change your mind, undo, a second opinion from an AI of your own, your company's own policies in OPA or Cedar, and alerts in Slack or Teams with Team. Without a plan, programs run 5 times a day. The review page shows how many runs are left, and when they're used up, only programs wait until midnight. One plan covers Rehearse everywhere, with the same key: in this plugin, in other AI apps and on GitHub. The [plans and prices](https://dennisgbay22-rgb.github.io/rehearse/claude-code.html#plans) are on the plugin's page. Each paid plan can start with a 14-day free trial.

## Help

- **It doesn't start?** Type `/mcp`: it shows whether `rehearse` is connected, and why not. Most often `python3` is missing or older than 3.9.
- **Questions and ideas:** the [discussions](https://github.com/dennisgbay22-rgb/rehearse/discussions).
- **A security problem:** please tell us [in private](https://github.com/dennisgbay22-rgb/rehearse/blob/main/SECURITY.md).

Made by Dennis Norman Brown. Licensed under the [PolyForm Noncommercial License 1.0.0](LICENSE.md). Each paid plan comes with a [commercial licence](COMMERCIAL.md).
