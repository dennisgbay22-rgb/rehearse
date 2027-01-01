"""Makes the review page for a phone out of Rehearse's own: python3 tools/phone_pages.py [check]

A phone gets its page from the website and only data from the computer (rehearse/phone.py). So the website holds the page of every version that can
be paired, docs/phone/VERSION.html, and a page that has been released never changes. This writes the one of the present version.
"""
import base64
import hashlib
import json
import os
import re
import sys

from claude_plugin import PACKAGE, ROOT, version

OUT = os.path.join(ROOT, "docs", "phone")
WAY = """
// the page around this one (docs/assets/phone.js) passes each question on to the computer
window.REHEARSE_PHONE = true;
window.REHEARSE_DEMO = (() => {
  let n = 0;
  const asked = {};
  addEventListener("message", (e) => {
    const q = e.source === parent && e.data && asked[e.data.id];
    if (!q) return;
    delete asked[e.data.id];
    let j = {error: "HTTP " + e.data.status};
    try { j = JSON.parse(e.data.text); } catch (x) { /* it stays an error */ }
    e.data.status === 200 ? q.yes(j) : q.no(new Error(j.error || "HTTP " + e.data.status));
  });
  // it also asks for the finger: a page in a frame like this one may not
  window.REHEARSE_DEVICE = (what, o) => new Promise((yes, no) => { asked[++n] = {yes, no}; parent.postMessage({id: n, device: what, about: o}, "*"); });
  return (path, body) => new Promise((yes, no) => { asked[++n] = {yes, no}; parent.postMessage({id: n, path, body}, "*"); });
})();
"""


def made():
    with open(os.path.join(PACKAGE, "page.html"), encoding="utf-8") as f:
        page = f.read()
    assert page.count("<script>") == 1 and page.count("<style>") == 1
    page = page.replace("<script>", "<script>" + WAY + "</script>\n<script>", 1)
    marks = " ".join("'sha256-%s'" % base64.b64encode(hashlib.sha256(s.encode("utf-8")).digest()).decode("ascii") for s in re.findall(r"<script>(.*?)</script>", page, re.S))
    rule = "default-src 'none'; script-src %s; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'" % marks
    return page.replace("<title>", '<meta http-equiv="Content-Security-Policy" content="%s">\n<meta name="robots" content="noindex">\n<title>' % rule, 1)


def main(check=False):
    path, page = os.path.join(OUT, version() + ".html"), made()
    names = sorted({n[:-5] for n in os.listdir(OUT) if n.endswith(".html")} | {version()}, key=lambda v: [int(x) for x in v.split(".")])
    for at, text in ((path, page), (os.path.join(OUT, "versions.json"), json.dumps(names) + "\n")):
        try:
            with open(at, encoding="utf-8") as f:
                same = f.read() == text
        except OSError:
            same = False
        if not same and check:
            raise SystemExit("%s isn't up to date. Run: python3 tools/phone_pages.py" % os.path.relpath(at, ROOT))
        if not same:
            with open(at, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            print("wrote", os.path.relpath(at, ROOT))


if __name__ == "__main__":
    main(sys.argv[1:] == ["check"])
