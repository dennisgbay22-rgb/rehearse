"""Build docs/demo.html: the real review page, running on recorded data in the browser (no server)."""
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
page = open(os.path.join(ROOT, "rehearse", "page.html"), encoding="utf-8").read()
data = open(os.path.join(ROOT, "docs", "demo-data.json"), encoding="utf-8").read()

STYLE = """
.demo-bar{background:#2C5A8F;color:#fff;font-size:14px}
.demo-in{max-width:960px;margin:0 auto;padding:10px 24px;display:flex;gap:8px 18px;align-items:center;justify-content:space-between;flex-wrap:wrap}
.demo-in a{color:#fff}
.demo-actions{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.demo-actions button{background:#fff;color:#2C5A8F;border:0;border-radius:5px;padding:6px 12px;font:inherit;font-weight:600;cursor:pointer}
.demo-actions button.on{background:#F7F0E1;color:#7A4F08}
@media (max-width:680px){.demo-in{padding:10px 14px}}
"""

BAR = """<div class="demo-bar" role="note"><div class="demo-in">
<span><strong>Live demo.</strong> An agent refunded a customer, wrote to her and updated the books, all through Rehearse. Nothing here is real, and nothing leaves your browser.</span>
<span class="demo-actions"><button id="demo-world" title="Someone edits notes.md and changes order 1042 while you review">Change the world</button><button id="demo-reset">Start over</button><a href="./">About Rehearse</a></span>
</div></div>
"""

SIM = """<script>
"use strict";
window.REHEARSE_DEMO = (function () {
  const D = %s;
  const S = D.staged, A = D.applied;
  const st = {done: new Set(), gone: new Set(), drift: false};
  const unitA = (id) => A.units.find((u) => u.id === id);
  const unitS = (id) => S.units.find((u) => u.id === id);
  const pending = () => S.units.filter((u) => !st.done.has(u.id) && !st.gone.has(u.id));
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  function view() {
    const units = S.units.filter((u) => !st.gone.has(u.id)).map((u) => (st.done.has(u.id) ? unitA(u.id) : u));
    const resolved = {};
    for (const [ref, val] of Object.entries(A.resolved)) {
      const info = A.refs[ref.split(".")[0]];
      if (info && st.done.has(info.unit) && unitA(info.unit).status === "applied") resolved[ref] = val;
    }
    return Object.assign({}, S, {units, resolved, requests: []});
  }
  function plan(ids) {
    const chosen = new Set(ids.filter((i) => pending().some((u) => u.id === i)));
    const held = [];
    let changed = true;
    while (changed) {
      changed = false;
      for (const i of [...chosen]) {
        for (const d of unitS(i).deps) {
          if (!st.done.has(d) && !chosen.has(d)) {
            chosen.delete(i);
            held.push({id: i, n: unitS(i).n, needs: d, needs_n: unitS(d).n});
            changed = true;
            break;
          }
        }
      }
    }
    return {order: S.units.filter((u) => chosen.has(u.id)).map((u) => u.id), held};
  }
  window.REHEARSE_DEMO_STATE = st;
  return async function (path, body) {
    body = body || {};
    if (path === "/api/changes") { await wait(40); return view(); }
    if (path === "/api/check") { await wait(450); return st.drift ? D.drift : D.check; }
    if (path === "/api/apply") {
      await wait(900);
      const p = plan(body.ids || []);
      if (st.drift) {
        const stuck = Object.keys(D.drift.units).filter((i) => p.order.includes(i) && !(body.force || []).includes(i));
        if (stuck.length) {
          const units = {};
          for (const i of stuck) units[i] = D.drift.units[i];
          return {applied: [], held: p.held, problems: {drift: [], units, outside: D.drift.outside}, stopped: null, not_applied: p.order};
        }
      }
      for (const i of p.order) st.done.add(i);
      return {applied: p.order, held: p.held, problems: null, stopped: null, not_applied: []};
    }
    if (path === "/api/discard") {
      await wait(250);
      const gone = new Set(), todo = [...(body.ids || [])];
      while (todo.length) {
        const i = todo.pop();
        if (gone.has(i)) continue;
        gone.add(i);
        for (const u of pending()) if (u.deps.includes(i) && !gone.has(u.id)) todo.push(u.id);
      }
      for (const i of gone) st.gone.add(i);
      const order = S.units.filter((u) => gone.has(u.id)).map((u) => u.id);
      return {discarded: order, also: order.filter((i) => !(body.ids || []).includes(i))};
    }
    return {ok: true};
  };
})();
document.addEventListener("DOMContentLoaded", () => {
  const world = document.getElementById("demo-world");
  world.addEventListener("click", () => {
    const st = window.REHEARSE_DEMO_STATE;
    st.drift = !st.drift;
    world.classList.toggle("on", st.drift);
    world.textContent = st.drift ? "Put the world back" : "Change the world";
    const again = document.getElementById("recheck");
    if (again) again.click();
  });
  document.getElementById("demo-reset").addEventListener("click", () => location.reload());
});
</script>
""" % data

page = re.sub(r'<link rel="icon" href="data:[^"]*">\n', "", page, count=1)  # the site has its own icons
html = page.replace("<title>Rehearse: review the changes</title>",
                    "<title>Rehearse live demo: review what an AI agent wants to do</title>\n"
                    "<meta name=\"description\" content=\"Try Rehearse in your browser: an AI agent's changes staged "
                    "as one changeset you approve.\">\n"
                    "<link rel=\"icon\" type=\"image/svg+xml\" href=\"assets/mark-on-light.svg\">\n"
                    "<link rel=\"icon\" type=\"image/png\" sizes=\"32x32\" href=\"assets/favicon-32.png\">\n"
                    "<link rel=\"apple-touch-icon\" href=\"assets/apple-touch-icon.png\">")
html = html.replace("</style>", STYLE + "</style>", 1)
html = html.replace("<body>\n", "<body>\n" + BAR, 1)
html = html.replace("<script>\n\"use strict\";\nconst KEY", SIM + "<script>\n\"use strict\";\nconst KEY", 1)
assert "REHEARSE_DEMO = (function" in html and "demo-bar" in html
open(os.path.join(ROOT, "docs", "demo.html"), "w", encoding="utf-8").write(html)
print("wrote docs/demo.html", len(html), "bytes")
