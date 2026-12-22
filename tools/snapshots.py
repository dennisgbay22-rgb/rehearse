"""Record the interactive demo's data from a real run of `rehearse demo` (staged, checked, drifted, applied)."""
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
base = sys.argv[1] if len(sys.argv) > 1 else "/tmp/rehearse-snap"
out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, "docs", "demo-data.json")
subprocess.run(["rm", "-rf", base])
env = dict(os.environ, PYTHONPATH=ROOT)
proc = subprocess.Popen([sys.executable, "-m", "rehearse", "demo", "--no-open", "--dir", base], env=env,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
cur = os.path.join(base, "home", "current.json")
for _ in range(200):
    if os.path.exists(cur):
        break
    time.sleep(0.1)
time.sleep(0.5)
info = json.load(open(cur))
op = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(path, body=None):
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (info["port"], path),
                                 headers={"X-Rehearse-Key": info["key"], "Content-Type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None)
    return json.loads(op.open(req, timeout=60).read())


staged = call("/api/changes")
check = call("/api/check")
notes = os.path.join(base, "workspace", "notes.md")
original = open(notes).read()
open(notes, "a").write("- Grace Hopper: order 1043 shipped today (added by a person)\n")
db = sqlite3.connect(os.path.join(base, "workspace", "shop.db"))
db.execute("UPDATE orders SET total_cents = 5000 WHERE id = 1042")
db.commit()
drift = call("/api/check")
open(notes, "w").write(original)
db.execute("UPDATE orders SET total_cents = 4000 WHERE id = 1042")
db.commit()
db.close()
report = call("/api/apply", {"ids": [u["id"] for u in staged["units"]]})
applied = call("/api/changes")
proc.terminate()
port = re.search(r"127\.0\.0\.1:(\d+)/tickets", json.dumps(staged)).group(1)
data = json.dumps({"staged": staged, "check": check, "drift": drift, "applied": applied, "report": report})
data = data.replace("http://127.0.0.1:%s" % port, "https://helpdesk.example.com")
data = data.replace(os.path.join(base, "workspace"), "~/shop")
data = data.replace(base, "~")
open(out, "w").write(data)
print("wrote", out, len(data), "bytes;", "applied:", report["applied"])
