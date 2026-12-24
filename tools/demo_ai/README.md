# The live AI of the demo

A visitor of `docs/demo.html` gives an AI agent a task. The agent's steps go to Rehearse, which runs in the visitor's browser.

- `live.js` is that part of the page. `tools/build_demo.py` puts it in.
- `worker.js` is the Cloudflare Worker `rehearse-demo-ai`. It asks an open model on Workers AI for one step at a time, and it is the only
  thing that runs on a server. It keeps no task and no answer, only a count for the day. The most for a day is `DAY`, below what is free.
- It needs the bindings `AI` (Workers AI), `COUNT` (the Durable Object class `Count`) and `TRIAL` (the first part of the address
  that shows the count, `/<TRIAL>/used`).
- Models are retired now and then: the names and their prices are in `MODELS`. The first one is used, the second when it fails.
