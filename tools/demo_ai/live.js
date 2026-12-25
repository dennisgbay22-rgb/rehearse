// A visitor gives a live AI a task: this asks it for one step at a time, and takes each step to Rehearse, which runs in this page.
(function () {
  const base = window.REHEARSE_DEMO, make = (tag, props, ...kids) => { const e = Object.assign(document.createElement(tag), props || {}); e.append(...kids); return e; };
  let live = false, going = false;
  const ai = async (body) => {
    const r = await fetch(window.REHEARSE_AI, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).catch(() => { throw new Error("The live AI can't be reached right now."); });
    const j = await r.json().catch(() => ({ error: "HTTP " + r.status }));
    if (!r.ok) throw new Error(j.error);
    return j;
  };
  window.REHEARSE_DEMO = async (path, body) => {
    if (live && path === "/api/advise") { const j = await ai({ kind: "judge", message: await base("/demo/message") }); await base("/demo/judged", { said: j.judged }); }
    return base(path, body);
  };
  const task = make("textarea", { id: "live-task", rows: 2, maxLength: 400, value: "Alan paid for shipping twice. Repair invoice.py, run its tests, and write him a kind email" });
  const go = make("button", { type: "submit", textContent: "Let the AI do it" }), log = make("ol", { id: "live-log", hidden: true });
  const ideas = ["Work through the open cases in notes.md", "Refund Alan $30 for his kettle and tell him why", "Set the status of all orders to refunded in the database"].map((x) => make("button", { type: "button", className: "idea", textContent: x, onclick: () => { task.value = x; } }));
  const form = make("form", { id: "live" }, make("label", { htmlFor: "live-task" }, make("strong", { textContent: "Give an AI agent a task, live. " }), "It works in the shop through Rehearse while you watch, and you approve what it wants to do."), task, make("div", { className: "demo-actions" }, go, ...ideas), log,
    make("p", { className: "fine", textContent: "Your task goes to an AI model at Cloudflare. We don't keep it. Don't type anything private." }));
  document.querySelector(".demo-in p").after(form);
  const line = (what, cls) => { const li = make("li", { className: cls || "" }, what); log.append(li); log.scrollTop = log.scrollHeight; return li; };
  const short = (s, n) => (s.length > n ? s.slice(0, n) + "…" : s);
  const rows = (said) => {  // what the database answered, as a small table
    let d; try { d = JSON.parse(said); } catch (x) { return null; }
    if (!d || !Array.isArray(d.rows) || !d.rows.length || d.rows.length > 12) return null;
    return make("table", {}, make("tr", {}, ...d.columns.map((c) => make("th", { textContent: c }))), ...d.rows.map((r) => make("tr", {}, ...r.map((v) => make("td", { textContent: v === null ? "" : String(v) })))));
  };
  const ran = (said) => {  // what a program printed: what the tests came to, or its last lines
    const all = said.split("\n").slice(1).filter((x) => x.trim() && !x.startsWith("Not kept")), sum = all.filter((x) => /^(Ran \d+ tests?\b|OK\b|FAILED\b)/.test(x)), last = sum.length ? sum : all.slice(-3);
    const box = make("pre", { className: /^.*? ended well /.test(said) ? "" : "failed" }, last.slice(0, -1).map((x) => x + "\n").join(""));
    box.append(make("b", { textContent: last[last.length - 1] || "" }));
    return box;
  };
  const words = { run_program: (a) => "runs " + a.command, read_file: (a) => "reads " + a.path, edit_file: (a) => "edits " + a.path, sql: (a) => "asks the database: " + a.sql + (a.params && a.params.length ? " with " + JSON.stringify(a.params) : ""), http_request: (a) => (a.method || "GET") + " " + a.url + (a.body ? " " + JSON.stringify(a.body) : ""), send_email: (a) => "writes to " + a.to + ": " + a.subject };
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (going || !task.value.trim()) return;
    going = go.disabled = true; log.textContent = ""; log.hidden = false;
    let used = 0;
    try {
      const messages = [{ role: "user", content: task.value.trim() }];
      for (let step = 0; ; step++) {
        const wait = line("The AI is thinking.");
        let r;
        try { r = await ai({ kind: "agent", messages, programs: true }); } finally { wait.remove(); }
        used += r.neurons;
        if (!step) {  // only now: without an answer, what was there stays
          line("The shop opens fresh.");
          await base("/demo/fresh");
          live = true;
          document.getElementById("demo-who").textContent = "This run is live. The agent and the judge are " + (r.model.includes("gemma") ? "Gemma 4, a small open model from Google" : "gpt-oss, a small open model from OpenAI") + ". It makes more mistakes than the large ones, so look at what it wants before you approve. Rules and tests that must pass come with Pro, the AI judge with Team.";
          for (const s of [known, ticked, opened, forced]) s.clear();
          sig = checkedSig = lastJson = ""; versions = {}; problems = { drift: [], units: {} }; fresh = false; note("");
          await refresh(true);
        }
        messages.push(r.message);
        if (!r.message.tool_calls.length) { line("The AI says: " + (r.message.content || "(nothing)"), "end"); const n = pending().length; if (n) { const li = line("", "end"); li.append(make("button", { type: "button", id: "live-look", textContent: "Look at what waits for you (" + n + ")", onclick: () => document.getElementById("headline").scrollIntoView({ behavior: "smooth" }) })); log.scrollTop = log.scrollHeight; } break; }
        if (step === 11) { line("Stopped: this demo gives the AI 12 steps.", "end"); break; }
        for (const c of r.message.tool_calls) {
          let a, said;
          try { a = JSON.parse(c.function.arguments || "{}"); } catch (x) { a = null; }
          const li = line(a ? "The AI " + short((words[c.function.name] || (() => c.function.name))(a), 260) : "The AI sends something unreadable");
          said = a ? (await base("/demo/call", { tool: c.function.name, arguments: a })).said : "error: the arguments were not JSON";
          li.append(rows(said) || make("span", { className: "got", textContent: "Rehearse: " + short(said.split("\n")[0], 200) }));
          if (c.function.name === "run_program" && said[0] === "`") li.append(ran(said));
          log.scrollTop = log.scrollHeight;
          messages.push({ role: "tool", tool_call_id: c.id, content: said.slice(0, 2500) });
          await refresh(true);
        }
      }
    } catch (x) { line(x.message, "end"); line(live ? "What it did so far is below, and Rehearse still works. Start over brings the recorded changes back." :
      "Rehearse itself still works: look through the recorded changes below and apply them, play the agent yourself ($5, $30 or $600), or change the shop behind its back.", "end"); }
    log.dataset.used = used; going = go.disabled = false;
  });
})();
