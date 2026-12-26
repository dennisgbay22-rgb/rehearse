# The relay for approving from a phone

A computer with Rehearse and a paired phone both connect here, because neither can reach the other directly. This passes their messages on.

- **It can't read them.** The key is agreed between the two during the pairing and never travels. A message that was changed on the way is thrown away.
- **It keeps none.** For each pair it keeps a fingerprint of the password that both use here, so that nobody else can listen in. That is gone after 90 days
  without use, or as soon as the computer forgets the phone.
- **It writes no log.** Cloudflare, which runs it, sees what any website sees: from which internet address somebody connects, when, and how much.

`worker.js` is all of it: a Cloudflare Worker with one Durable Object for each pair. It runs in the free plan. When a day's free share is used up, it answers with an
error until the next day (00:00 UTC), and Rehearse's page on the computer goes on working as always.

| Setting | What it is |
|---|---|
| `PAIRS` | The Durable Object, class `Pair` (SQLite storage) |
| `SITES` | The websites whose pages may connect as a phone, with a space between them |
| `CALLS` | A rate limit: 60 connections a minute from one address |

**A company can run its own.** Put `worker.js` into its own Cloudflare account with these settings, put `docs/phone.html` and what it uses on a website of its own with
the relay's address in it, and give each computer `REHEARSE_PHONE_RELAY` (`wss://...`) and `REHEARSE_PHONE_SITE` (`https://.../`).

The tests run against a stand-in with the same rules (`tests/standin_relay.py`), and against this very file in Cloudflare's own runtime when
`REHEARSE_TEST_WORKERD` names the `workerd` program (`npm install workerd`).
