"""The pretend service of the trial, on this computer only. It says what reaches it."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer


class Service(BaseHTTPRequestHandler):
    made = 0

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        Service.made += 1
        print("SEEN %s %s" % (self.path, json.dumps(body, sort_keys=True)), flush=True)
        data = json.dumps({"id": "re_%d" % Service.made, "amount": body.get("amount")}).encode()
        self.send_response(201)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_DELETE = do_POST


HTTPServer(("127.0.0.1", 8799), Service).serve_forever()
