"""Let a real AI agent work in the live demo's shop, through Rehearse, and record it.

    python tools/record_agent.py serve FOLDER          keep the shop open on 127.0.0.1:8799
    python tools/record_agent.py tools                 the tools the agent has
    python tools/record_agent.py call TOOL '{"json"}'  one request of the agent
    python tools/record_agent.py message               what the judge is given

Each request and its answer are kept in FOLDER.json, and with a program what it printed. FOLDER is /home/you, as in the browser, because the
place is in what programs print.
"""
import json
import os
import sys
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]


def serve(folder):
    from live_world import World
    from rehearse import wall
    given, ran, really = [], [], wall.run

    def run(*args, **more):
        out = really(*args, **more)
        ran.append({"code": out.code, "output": out.output.decode("utf-8"), "seconds": round(out.seconds, 1)})
        return out
    wall.run = run

    def judge(message):
        given.append(message)
        return {"summary": "", "changes": []}
    w, calls = World(folder, judge), []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            q = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if q["do"] == "tools":
                out = [{k: t.get(k) for k in ("name", "description", "inputSchema")} for t in w.s.tool_specs()]
            elif q["do"] == "message":
                w.s.advise()
                w.s.advice = None
                out = given[-1]
            else:
                ran.clear()
                out = w.call(q["tool"], q["arguments"])  # before the first program, Rehearse tries its wall with one of its own
                calls.append(dict({"tool": q["tool"], "arguments": q["arguments"], "said": out}, **({"ran": ran[-1]} if q["tool"] == "run_program" and ran else {})))
                with open(folder + ".json", "w") as f:
                    json.dump(calls, f, indent=1)
            data = json.dumps(out).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    HTTPServer(("127.0.0.1", 8799), H).serve_forever()


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        serve(sys.argv[2])
    q = {"do": sys.argv[1]}
    if q["do"] == "call":
        q.update(tool=sys.argv[2], arguments=json.loads(sys.argv[3]))
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    out = json.loads(op.open("http://127.0.0.1:8799/", json.dumps(q).encode()).read())
    print(out if isinstance(out, str) else json.dumps(out, indent=1, ensure_ascii=False))
