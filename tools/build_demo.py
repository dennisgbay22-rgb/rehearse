"""Build docs/demo.html: the real review page, with the real Rehearse behind it, running in the visitor's browser.

Python runs there in WebAssembly (Pyodide). The page carries Rehearse's own source, the made-up shop (tools/live_world.py) and what a real AI
agent asked for in it (docs/demo-data.json, recorded with tools/record_agent.py). Programs run in a second Python (tools/demo_ai/second_python.py).
"""
import base64
import io
import json
import os
import re
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from rehearse import qr  # noqa: E402

AI = "https://rehearse-demo-ai.dennisgbay22.workers.dev/ai"  # tools/demo_ai/worker.js
PYODIDE = "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/"
HERE = "https://dennisgbay22-rgb.github.io/rehearse/demo.html"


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


def scan(address):
    """A code that a phone's camera reads, as a picture."""
    rows = qr.code(address)
    return '<svg viewBox="0 0 %d %d" shape-rendering="crispEdges" role="img" aria-label="A code for the camera of your phone"><path d="%s"/></svg>' % (
        len(rows) + 8, len(rows) + 8, "".join("M%d %dh1v1h-1z" % (x + 4, y + 4) for y, row in enumerate(rows) for x, dark in enumerate(row) if dark))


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
.demo-say{display:flex;justify-content:space-between;align-items:center;gap:20px 44px}
.demo-scan{display:none;align-items:center;gap:15px;text-align:right;line-height:1.35;white-space:nowrap}
.demo-scan svg{flex:none;width:112px;height:112px;border-radius:9px;background:#fff;color:#111C18;fill:currentColor}
.demo-scan strong{display:block;font-weight:650;color:#fff}
@media (min-width:820px) and (hover:hover){.demo-scan{display:flex}}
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
#live-log pre{margin:6px 0 3px;padding:9px 13px;border:0;border-radius:7px;background:rgba(0,0,0,.34);font:13.5px/1.55 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color:#C3CEC7;white-space:pre-wrap}
#live-log pre b{font-weight:600;color:#6FDDA0}#live-log pre.failed b{color:#FFA48F}
#demo-said{background:rgba(242,181,70,.13);border-radius:7px;padding:10px 14px;overflow-wrap:anywhere;color:#F6E3BC}
.bar{background:#FBFCFB}
@media (max-width:680px){#live textarea{min-height:6.2em}.demo-in{padding:14px 18px 22px}#live-log th,#live-log td{padding-right:12px}}
"""

BAR = """<div class="demo-bar" role="note"><div class="demo-in">
<div class="demo-top"><a href="./"><svg viewBox="0 0 64 64" aria-hidden="true">%s</svg>Rehearse</a><a href="./">About Rehearse</a></div>
<div class="demo-say"><p>This is the real Rehearse, running in your browser, with a made-up shop. Below are the changes that a real AI agent asked for earlier. Or give one a task yourself.</p>
<div class="demo-scan"><span><strong>Try it on your phone</strong>Point its camera here.</span>%s</div></div>
<div class="demo-actions demo-more"><form class="demo-actions" id="demo-form"><label for="demo-amount">Play the agent yourself: refund Alan $</label><input id="demo-amount" type="number" min="0.01" max="100000" step="0.01" value="5" required><button id="demo-ask" disabled>Ask Rehearse</button></form>
<button id="demo-world" title="Someone lowers the price of order 1042 and edits notes.md while you review" disabled>Change the shop behind its back</button><button id="demo-reset">Start over</button></div>
<p id="demo-said" role="status" hidden></p>
<p class="fine" id="demo-who">The changes below and the judge's opinion of them are by Claude, recorded on 25 December 2026. Rules and tests that must pass come with Pro, the AI judge with Team.</p>
<p class="fine">Programs really run here: in a second Python in your browser, which gets a copy of the shop and nothing else. On your own computer, the operating system builds a wall around them.</p>
</div></div>
""" % (re.search(r"<svg[^>]*>(.*)</svg>", read("docs", "assets", "mark.svg"), re.S).group(1), scan(HERE))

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
demo = Demo("/home/you", recorded)
def answer(path, body, came):
    try:
        return json.dumps(demo.ask(path, json.loads(body), json.loads(came)), default=str)
    except Exception as e:
        traceback.print_exc()
        return json.dumps({"error": "%%s: %%s" %% (type(e).__name__, e)})
`);
  page = py.globals.get("answer");
})();
ready.then(() => postMessage({ready: true}), (e) => postMessage({failed: String(e)}));
onmessage = async (m) => {
  try { await ready; } catch (e) { postMessage({id: m.data.id, error: String(e)}); return; }
  postMessage(Object.assign({id: m.data.id}, JSON.parse(page(m.data.path, JSON.stringify(m.data.body || {}), JSON.stringify(m.data.came || [])))));
};
"""

SECOND = """
import {loadPyodide} from "%(cdn)spyodide.mjs";
const ready = (async () => {
  const py = await loadPyodide({indexURL: "%(cdn)s"});
  for (const k of ["fetch", "XMLHttpRequest", "WebSocket", "WebTransport", "EventSource", "importScripts", "Worker", "BroadcastChannel", "indexedDB", "caches"])
    Object.defineProperty(self, k, {value: undefined});  // a program here has no internet
  py.runPython(%(source)s, {filename: "second_python.py"});
  return py.globals.get("run");
})();
ready.then(() => postMessage({ready: true}), (e) => postMessage({failed: String(e)}));
onmessage = async (m) => { const run = await ready; postMessage({came: JSON.parse(run(JSON.stringify(m.data)))}); };
"""

GLUE = """<script>
"use strict";
window.REHEARSE_DEMO = (function () {
  const FIRST = %first, SECOND = %second, waiting = {};
  let n = 0, failed = "", worker;
  const el = (id) => document.getElementById(id);
  const say = (text) => { el("demo-said").hidden = !text; el("demo-said").textContent = text; };
  const fail = (why) => {
    failed = why || "it did not start";
    console.error(failed);
    say("Rehearse could not start in this browser. It needs WebAssembly and cdn.jsdelivr.net, where its Python comes from. On your own computer, `rehearse demo` shows it too.");
    for (const id of Object.keys(waiting)) { waiting[id][1](new Error("the demo could not start")); delete waiting[id]; }
  };
  function post(path, body, came) {
    if (failed) return Promise.reject(new Error("the demo could not start"));
    return new Promise((yes, no) => { waiting[++n] = [yes, no]; worker.postMessage({id: n, path, body, came}); });
  }

  // Programs. Each runs in a new Python, which is started ahead and gets a copy of the shop.
  let spare = null;
  const working = {}, start = (source) => new Worker(URL.createObjectURL(new Blob([source], {type: "text/javascript"})), {type: "module"});
  function second() {
    const it = {w: start(SECOND)};
    it.ready = new Promise((yes, no) => {
      it.w.onerror = (e) => no(new Error(e.message));
      it.w.onmessage = (m) => m.data.came ? it.came(m.data.came) : m.data.failed ? no(new Error(m.data.failed)) : yes();
    });
    it.ready.catch(() => {});
    return it;
  }
  async function program(p) {
    const it = spare || second(), ended = (code, late, said) => ({key: p.key, code, late, output: btoa(said), seconds: late ? p.seconds : 0, files: {}, gone: []});
    spare = null;
    let came;
    try {
      await it.ready;
      came = await new Promise((yes) => {
        const clock = setTimeout(() => yes(ended(137, true, "")), p.seconds * 1000);
        it.came = (x) => { clearTimeout(clock); yes(x); };
        it.w.postMessage(p);
      });
    } catch (e) { console.error(e); came = ended(126, false, "A second Python could not start in this browser, so nothing ran."); }
    it.w.terminate();
    spare = second();
    return came;
  }
  async function through(path, body, r) {
    const came = [];
    while (r.program) {
      came.push(await program(r.program));
      r = await post(path, body, came);
    }
    return r.ok;
  }
  async function ask(path, body) {
    if (path.startsWith("/api/working")) {
      const id = path.split("=")[1], w = working[id];
      return Promise.race([w.done, new Promise((yes) => setTimeout(() => yes({working: id, testing: w.testing}), 500))]);
    }
    const r = await post(path, body);
    if (!r.program || path !== "/api/apply") return through(path, body, r);
    const id = String(n), w = working[id] = {testing: r.program.testing, done: through(path, body, r)};  // the page says meanwhile what it waits for
    w.done.catch(() => {});
    return {working: id, testing: w.testing};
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
    worker = start(FIRST);
    worker.onerror = (e) => fail(e.message);
    worker.onmessage = (m) => {
      const d = m.data;
      if (d.failed) return fail(d.failed);
      if (d.ready) { say(""); el("demo-ask").disabled = el("demo-world").disabled = false; spare = spare || second(); return; }
      const w = waiting[d.id];
      delete waiting[d.id];
      if (w) d.error ? w[1](new Error(d.error)) : w[0](d);
    };
  } catch (e) { document.addEventListener("DOMContentLoaded", () => fail(String(e))); }
  return ask;
})();
</script>
"""


def in_script(value):
    """A JavaScript string that can't end the script it stands in."""
    return json.dumps(value).replace("<", "\\u003c")


def build():
    html = re.sub(r'<link rel="icon" href="data:[^"]*">\n', "", read("rehearse", "page.html"), count=1)  # the site has its own icons
    html = html.replace("<title>Rehearse: review the changes</title>",
                        "<title>Rehearse live demo: review what an AI agent wants to do</title>\n"
                        "<meta name=\"description\" content=\"The real Rehearse, running in your browser: look through what an AI agent wants "
                        "to do, and approve it.\">\n"
                        "<link rel=\"icon\" type=\"image/svg+xml\" href=\"assets/mark-on-light.svg\">\n"
                        "<link rel=\"icon\" type=\"image/png\" sizes=\"32x32\" href=\"assets/favicon-32.png\">\n"
                        "<link rel=\"apple-touch-icon\" href=\"assets/apple-touch-icon.png\">")
    worker = WORKER % {"cdn": PYODIDE, "zip": package(), "data": json.dumps(json.dumps(json.loads(read("docs", "demo-data.json"))))}
    second = SECOND % {"cdn": PYODIDE, "source": json.dumps(read("tools", "demo_ai", "second_python.py"))}
    glue = GLUE.replace("%first", in_script(worker)).replace("%second", in_script(second))
    live = "<script>\n\"use strict\";\nwindow.REHEARSE_AI = %s;\n%s</script>\n" % (in_script(AI), read("tools", "demo_ai", "live.js"))
    html = html.replace("</style>", STYLE + "</style>", 1).replace("<body>\n", "<body>\n" + BAR, 1)
    html = html.replace("<script>\n\"use strict\";\n", glue + "<script>\n\"use strict\";\n", 1)
    html = html.replace("</body>", live + "</body>", 1)
    assert "REHEARSE_AI" in html and "REHEARSE_DEMO = (function" in html and "demo-bar" in html
    return html


if __name__ == "__main__":
    page = build()
    with open(os.path.join(ROOT, "docs", "demo.html"), "w", encoding="utf-8", newline="\n") as f:
        f.write(page)
    print("wrote docs/demo.html", len(page), "bytes")
