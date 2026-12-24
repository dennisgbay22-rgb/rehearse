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
AI = "https://rehearse-demo-ai.dennisgbay22.workers.dev/ai"  # tools/demo_ai/worker.js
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
@font-face{font-family:Schibsted;src:url(assets/fonts/schibsted-grotesk.woff2) format("woff2");font-weight:400 900;font-display:swap}
@font-face{font-family:LoraText;src:url(assets/fonts/lora.woff2) format("woff2");font-weight:400 700;font-display:swap}
.demo-bar{background:#111C18 radial-gradient(90% 130% at 22% -30%,#26392F 0,rgba(38,57,47,0) 70%);color:#EDF1EC;font:16px/1.5 Schibsted,var(--sans)}
.demo-in{max-width:960px;margin:0 auto;padding:18px 24px 26px;display:grid;gap:18px}
.demo-top{display:flex;justify-content:space-between;align-items:center;gap:16px}
.demo-top a:first-child{display:flex;align-items:center;gap:10px;font:600 21px/1 LoraText,Georgia,serif;text-decoration:none}
.demo-top svg{width:26px;height:26px;display:block}
.demo-in p{margin:0;max-width:74ch;color:#C3CEC7}.demo-in .fine{font-size:13.5px;color:#9DABA3}
.demo-in a{color:#fff;text-underline-offset:3px}
.demo-actions{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.demo-actions button,#live-log button{background:rgba(255,255,255,.1);color:#fff;border:0;border-radius:7px;padding:9px 15px;font:inherit;font-size:15px;font-weight:550;cursor:pointer}
.demo-actions button:hover{background:rgba(255,255,255,.17)}
.demo-actions button:disabled{opacity:.5;cursor:default}
.demo-actions input{width:5.5em;font:inherit;padding:8px 10px;border:0;border-radius:7px;background:#FBFCFB;color:#14201C}
.demo-more{border-top:1px solid rgba(255,255,255,.14);padding-top:16px}
.demo-in :focus-visible{outline-color:#F2B546}
#live{display:grid;gap:14px}
#live label{color:#C3CEC7}
#live label strong{display:block;font-size:clamp(29px,5vw,44px);font-weight:600;line-height:1.05;letter-spacing:-.032em;color:#fff;margin-bottom:8px;text-wrap:balance}
#live textarea{font:inherit;font-size:18px;padding:14px 16px;border:0;border-radius:9px;width:100%;resize:vertical;background:#FBFCFB;color:#14201C}
#live button[type=submit],#live-log button{background:#31AE6F;color:#0C1410;font-weight:650}
#live button[type=submit]:hover:not(:disabled),#live-log button:hover{background:#48C586}
#live .idea{background:none;color:#F3D9A4;border:1.5px dashed #B98326;font-weight:450;padding:7.5px 13px}
#live .idea:hover{background:rgba(242,181,70,.12)}
#live-log button{margin:8px 0 2px}
#live-log{margin:0;padding:14px 18px 16px 40px;background:rgba(0,0,0,.3);border-radius:9px;max-height:430px;overflow:auto;overflow-wrap:anywhere}
#live-log li{margin:7px 0}
#live-log li::marker{color:#F2B546}
#live-log .got{display:block;color:#9DABA3;font-size:14.5px}
#live-log table{border-collapse:collapse;margin:5px 0 3px;font-size:14.5px;color:#C3CEC7}
#live-log th{font-weight:450;color:#8B9992}
#live-log th,#live-log td{text-align:left;padding:2px 20px 2px 0;vertical-align:top}
#live-log .end{list-style:none;margin-left:-22px;font-weight:550}
#demo-said{background:rgba(242,181,70,.13);border-radius:7px;padding:10px 14px;overflow-wrap:anywhere;color:#F6E3BC}
.bar{background:#FBFCFB}
@media (max-width:680px){.demo-in{padding:14px 18px 22px}#live-log th,#live-log td{padding-right:12px}}
"""

BAR = """<div class="demo-bar" role="note"><div class="demo-in">
<div class="demo-top"><a href="./"><svg viewBox="0 0 64 64" aria-hidden="true">%s</svg>Rehearse</a><a href="./">About Rehearse</a></div>
<p>This is the real Rehearse, running in your browser, with a made-up shop. Below are the changes that a real AI agent asked for earlier. Or give one a task yourself.</p>
<div class="demo-actions demo-more"><form class="demo-actions" id="demo-form"><label for="demo-amount">Play the agent yourself: refund Alan $</label><input id="demo-amount" type="number" min="0.01" max="100000" step="0.01" value="5" required><button id="demo-ask" disabled>Ask Rehearse</button></form>
<button id="demo-world" title="Someone lowers the price of order 1042 and edits notes.md while you review" disabled>Change the shop behind its back</button><button id="demo-reset">Start over</button></div>
<p id="demo-said" role="status" hidden></p>
<p class="fine" id="demo-who">The changes below and the judge's opinion of them are by Claude, recorded on 24 December 2026. Rules come with Pro, the AI judge with Team.</p>
</div></div>
""" % re.search(r"<svg[^>]*>(.*)</svg>", read("docs", "assets", "mark.svg"), re.S).group(1)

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
from live_world import Demo
demo = Demo("/demo-shops", recorded)
def answer(path, body):
    try:
        return json.dumps({"ok": demo.page(path, json.loads(body))}, default=str)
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
live = "<script>\n\"use strict\";\nwindow.REHEARSE_AI = %s;\n%s</script>\n" % (in_script(AI), read("tools", "demo_ai", "live.js"))
html = html.replace("</style>", STYLE + "</style>", 1).replace("<body>\n", "<body>\n" + BAR, 1)
html = html.replace("<script>\n\"use strict\";\nconst KEY", glue + "<script>\n\"use strict\";\nconst KEY", 1)
html = html.replace("</body>", live + "</body>", 1)
assert "REHEARSE_AI" in html and "REHEARSE_DEMO = (function" in html and "demo-bar" in html
with open(os.path.join(ROOT, "docs", "demo.html"), "w", encoding="utf-8") as f:
    f.write(html)
print("wrote docs/demo.html", len(html), "bytes")
