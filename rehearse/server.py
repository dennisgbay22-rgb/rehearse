"""Rehearse as an MCP server over stdio: JSON-RPC 2.0, one message per line."""
from __future__ import annotations

import json
import sys
import threading
import traceback


def serve(session, stdin=None, stdout=None):
    inp = stdin or sys.stdin.buffer
    out = stdout or sys.stdout.buffer
    lock = threading.Lock()

    def send(obj):
        data = (json.dumps(obj, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        with lock:
            out.write(data)
            out.flush()

    def handle(msg):
        if not isinstance(msg, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
        method = msg.get("method")
        if method is None:
            return None  # a response to a request we never sent
        notification = "id" not in msg
        mid = msg.get("id")
        params = msg.get("params") or {}
        try:
            if method == "initialize":
                result = session.initialize(params)
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": session.tool_specs()}
            elif method == "tools/call":
                result = session.call(params.get("name"), params.get("arguments") or {})
            elif method == "resources/list":
                result = {"resources": []}
            elif method == "resources/templates/list":
                result = {"resourceTemplates": []}
            elif method == "prompts/list":
                result = {"prompts": []}
            elif notification:
                return None
            else:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found: %s" % method}}
        except Exception as e:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
            if notification:
                return None
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": "%s: %s" % (type(e).__name__, e)}}
        if notification:
            return None
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    while True:
        line = inp.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line.decode("utf-8"))
        except ValueError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        if isinstance(msg, list):
            replies = [r for r in (handle(m) for m in msg) if r]
            if replies:
                send(replies)
        else:
            reply = handle(msg)
            if reply:
                send(reply)
