"""Build docs/demo.html: the real review page, with the real Rehearse behind it, running in the visitor's browser.

Python runs there in WebAssembly (Pyodide). The page carries Rehearse's own source, the made-up shop (tools/live_world.py) and what a real AI
agent asked for in it (docs/demo-data.json, recorded with tools/record_agent.py).
"""
import base64
import io
import json
import os
import re
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYODIDE = "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/"


def read(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
        return f.read()


def package():
    """Rehearse's source and the shop, the same bytes for the same files."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        files = [("rehearse/" + n, read("rehearse", n)) for n in sorted(os.listdir(os.path.join(ROOT, "rehearse"))) if n.endswith(".py")]
        for name, text in files + [("live_world.py", read("tools", "live_world.py"))]:
            z.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), text, zipfile.ZIP_DEFLATED)
    return base64.b64encode(out.getvalue()).decode("ascii")


STYLE = """
.demo-bar{background:#2C5A8F;color:#fff;font-size:14px}
.demo-in{max-width:960px;margin:0 auto;padding:12px 24px;display:grid;gap:10px}
.demo-in p{margin:0;max-width:88ch}.demo-in .fine{font-size:12.5px;opacity:.88}
.demo-in a{color:#fff}
.demo-actions{display:flex;gap:8px 10px;align-items:center;flex-wrap:wrap}
.demo-actions button{background:#fff;color:#2C5A8F;border:0;border-radius:5px;padding:6px 12px;font:inherit;font-weight:600;cursor:pointer}
.demo-actions button:disabled{opacity:.55;cursor:default}
.demo-actions input{width:5.5em;font:inherit;padding:5px 7px;border:0;border-radius:5px}
.demo-in :focus-visible{outline-color:#fff}
#demo-said{background:rgba(255,255,255,.14);border-radius:5px;padding:7px 10px;overflow-wrap:anywhere}
@media (max-width:680px){.demo-in{padding:12px 14px}}
"""

BAR = """<div class="demo-bar" role="note"><div class="demo-in">
<p><strong>Live demo.</strong> This is the real Rehearse, running in your browser. A real AI agent worked through two support cases in a made-up shop, and these are the changes it asked for. A rule already let a $6 refund through: see Done. The AI judge's answer is real too, and it is wrong about one change. Can you see which?</p>
<form class="demo-actions" id="demo-form"><label for="demo-amount">Play the agent yourself: refund Alan $</label><input id="demo-amount" type="number" min="0.01" max="100000" step="0.01" value="5" required><button id="demo-ask" disabled>Ask Rehearse</button></form>
<p id="demo-said" role="status" hidden></p>
<div class="demo-actions"><button id="demo-world" title="Someone lowers the price of order 1042 and edits notes.md while you review" disabled>Change the shop behind its back</button><button id="demo-reset">Start over</button><a href="./">About Rehearse</a></div>
<p class="fine">The agent and the judge are Claude, recorded on 24 December 2026. What you do here stays in your browser. Rules come with Pro, the AI judge with Team.</p>
</div></div>
"""

WORKER = """
import {loadPyodide} from "%(cdn)spyodide.mjs";
let page;
const ready = (async () => {
  const py = await loadPyodide({indexURL: "%(cdn)s"});
  const bytes = Uint8Array.from(atob("%(zip)s"), (c) => c.charCodeAt(0));
  py.unpackArchive(bytes, "zip", {extractDir: "/demo"});
  py.globals.set("recorded", %(data)s);
  await py.runPythonAsync(`
import json, sys, traceback
sys.path.insert(0, "/demo")
recorded = json.loads(recorded)
from live_world import World
world = World("/world", lambda message: recorded["judge"])
world.again(recorded["calls"])
def answer(path, body):
    try:
        return json.dumps({"ok": world.page(path, json.loads(body))}, default=str)
    except Exception as e:
        traceback.print_exc()
        return json.dumps({"error": "%%s: %%s" %% (type(e).__name__, e)})
`);
  page = py.globals.get("answer");
})();
ready.then(() => postMessage({ready: true}), (e) => postMessage({failed: String(e)}));
onmessage = async (m) => {
  try { await ready; } catch (e) { postMessage({id: m.data.id, error: String(e)}); return; }
  const a = JSON.parse(page(m.data.path, JSON.stringify(m.data.body || {})));
  postMessage({id: m.data.id, ok: a.ok, error: a.error});
};
"""

GLUE = """<script>
"use strict";
window.REHEARSE_DEMO = (function () {
  const waiting = {};
  let n = 0, failed = "", worker;
  const el = (id) => document.getElementById(id);
  const say = (text) => { el("demo-said").hidden = !text; el("demo-said").textContent = text; };
  const fail = (why) => {
    failed = why || "it did not start";
    console.error(failed);
    say("Rehearse could not start in this browser. It needs WebAssembly and cdn.jsdelivr.net, where its Python comes from. On your own computer, `rehearse demo` shows it too.");
    for (const id of Object.keys(waiting)) { waiting[id][1](new Error("the demo could not start")); delete waiting[id]; }
  };
  function ask(path, body) {
    if (failed) return Promise.reject(new Error("the demo could not start"));
    return new Promise((yes, no) => { waiting[++n] = [yes, no]; worker.postMessage({id: n, path, body}); });
  }
  document.addEventListener("DOMContentLoaded", () => {
    say("Starting Rehearse in your browser. The first time this fetches about 6 MB.");
    el("demo-ask").disabled = el("demo-world").disabled = true;
    el("demo-reset").addEventListener("click", () => location.reload());
    el("demo-world").addEventListener("click", async () => {
      el("demo-world").disabled = true;
      await ask("/demo/world");
      say("Meanwhile a colleague edited notes.md and lowered the price of order 1042 to $35.00. Rehearse only finds out by checking.");
      const again = el("recheck");
      if (again) again.click();
    });
    el("demo-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      el("demo-ask").disabled = true;
      try { say("Rehearse told the agent: " + (await ask("/demo/refund", {amount: Math.round(Number(el("demo-amount").value) * 100)})).said.split("\\n")[0]); }
      catch (x) { say(x.message); }
      el("demo-ask").disabled = false;
      refresh(true);
    });
  });
  try {
    worker = new Worker(URL.createObjectURL(new Blob([%s], {type: "text/javascript"})), {type: "module"});
    worker.onerror = (e) => fail(e.message);
    worker.onmessage = (m) => {
      const d = m.data;
      if (d.failed) return fail(d.failed);
      if (d.ready) { say(""); el("demo-ask").disabled = el("demo-world").disabled = false; return; }
      const w = waiting[d.id];
      delete waiting[d.id];
      if (w) d.error ? w[1](new Error(d.error)) : w[0](d.ok);
    };
  } catch (e) { document.addEventListener("DOMContentLoaded", () => fail(String(e))); }
  return ask;
})();
</script>
"""


def in_script(value):
    """A JavaScript string that can't end the script it stands in."""
    return json.dumps(value).replace("<", "\\u003c")


html = re.sub(r'<link rel="icon" href="data:[^"]*">\n', "", read("rehearse", "page.html"), count=1)  # the site has its own icons
html = html.replace("<title>Rehearse: review the changes</title>",
                    "<title>Rehearse live demo: review what an AI agent wants to do</title>\n"
                    "<meta name=\"description\" content=\"The real Rehearse, running in your browser: look through what an AI agent wants "
                    "to do, and approve it.\">\n"
                    "<link rel=\"icon\" type=\"image/svg+xml\" href=\"assets/mark-on-light.svg\">\n"
                    "<link rel=\"icon\" type=\"image/png\" sizes=\"32x32\" href=\"assets/favicon-32.png\">\n"
                    "<link rel=\"apple-touch-icon\" href=\"assets/apple-touch-icon.png\">")
worker = WORKER % {"cdn": PYODIDE, "zip": package(), "data": json.dumps(json.dumps(json.loads(read("docs", "demo-data.json"))))}
glue = GLUE.replace("%s", in_script(worker))
html = html.replace("</style>", STYLE + "</style>", 1).replace("<body>\n", "<body>\n" + BAR, 1)
html = html.replace("<script>\n\"use strict\";\nconst KEY", glue + "<script>\n\"use strict\";\nconst KEY", 1)
assert "REHEARSE_DEMO = (function" in html and "demo-bar" in html
with open(os.path.join(ROOT, "docs", "demo.html"), "w", encoding="utf-8") as f:
    f.write(html)
print("wrote docs/demo.html", len(html), "bytes")
