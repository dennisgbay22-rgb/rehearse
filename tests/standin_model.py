"""A stand-in for the AI: it answers Claude Code's requests with what a script says, and keeps every request.

So the real Claude Code can be tested without an account and without an AI that does something else each time. The script can also ask
for what Claude Code must refuse.
"""
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class StandIn:
    def __init__(self, script):
        self.script, self.requests, self.lock = script, [], threading.Lock()
        me = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _json(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_HEAD(self):
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                self._json(404, {"type": "error", "error": {"type": "not_found_error", "message": "not here"}})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = {}
                if not self.path.startswith("/v1/messages") or "count_tokens" in self.path:
                    return self._json(200, {"input_tokens": 10} if "count_tokens" in self.path else {})
                with me.lock:
                    me.requests.append(body)
                    blocks = me.script(body, len(me.requests))
                usage = {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
                stop = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
                msg = {"id": "msg_" + uuid.uuid4().hex[:20], "type": "message", "role": "assistant", "model": body.get("model"),
                       "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}
                if not body.get("stream"):
                    return self._json(200, dict(msg, content=blocks, stop_reason=stop))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()

                def ev(name, obj):
                    self.wfile.write(("event: %s\ndata: %s\n\n" % (name, json.dumps(dict(obj, type=name)))).encode())
                ev("message_start", {"message": msg})
                for i, b in enumerate(blocks):
                    if b["type"] == "text":
                        ev("content_block_start", {"index": i, "content_block": {"type": "text", "text": ""}})
                        ev("content_block_delta", {"index": i, "delta": {"type": "text_delta", "text": b["text"]}})
                    else:
                        ev("content_block_start", {"index": i, "content_block": dict(b, input={})})
                        ev("content_block_delta", {"index": i, "delta": {"type": "input_json_delta", "partial_json": json.dumps(b["input"])}})
                    ev("content_block_stop", {"index": i})
                ev("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 5}})
                ev("message_stop", {})
                self.wfile.flush()
                self.close_connection = True

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def text(t):
    return {"type": "text", "text": t}


def use(name, **args):
    return {"type": "tool_use", "id": "toolu_" + uuid.uuid4().hex[:20], "name": name, "input": args}


def results(body):
    """The tool results since the model last spoke, as text."""
    out = []
    for m in reversed(body["messages"]):
        if m["role"] == "assistant":
            break
        for b in m["content"] if isinstance(m["content"], list) else []:
            if b.get("type") == "tool_result":
                c = b.get("content")
                out.insert(0, c if isinstance(c, str) else " ".join(x.get("text", "") for x in c or []))
    return out


def names(body):
    return [t.get("name") for t in body.get("tools") or []]
