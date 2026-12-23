"""A small MCP server over stdio for the tests: an issue tracker with read and write tools.

Every call is appended to the file named by FAKE_UPSTREAM_LOG, and issues persist in FAKE_UPSTREAM_STATE, so tests
can count exactly how many times something really happened.
"""
import json
import os
import sys
import time

LOG = os.environ.get("FAKE_UPSTREAM_LOG")
STATE = os.environ.get("FAKE_UPSTREAM_STATE")


def load():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, TypeError):
        return {"issues": {}, "comments": []}


def save(st):
    if STATE:
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(st, f)


def log(name, args):
    if LOG:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"tool": name, "args": args}) + "\n")


TOOLS = [
    {"name": "create_issue", "description": "Create an issue.",
     "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}, "body": {"type": "string"}},
                     "required": ["title"]},
     "outputSchema": {"type": "object", "properties": {"id": {"type": "integer"}, "number": {"type": "integer"},
                                                       "html_url": {"type": "string"}}}},
    {"name": "get_issue", "description": "Read an issue.",
     "inputSchema": {"type": "object", "properties": {"number": {"type": "integer"}}, "required": ["number"]}},
    {"name": "issues", "description": "List issues.", "annotations": {"readOnlyHint": True},
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "add_comment", "description": "Comment on an issue.",
     "inputSchema": {"type": "object", "properties": {"number": {"type": "integer"}, "text": {"type": "string"}},
                     "required": ["number", "text"]}},
    {"name": "broken_action", "description": "Always fails.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_crash", "description": "Exits the server without answering.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_environment", "description": "What this server was started with, as some real ones show it.",
     "inputSchema": {"type": "object", "properties": {}}},
]


def text(obj):
    return [{"type": "text", "text": json.dumps(obj)}]


def call(name, args):
    log(name, args)
    st = load()
    if name == "create_issue":
        n = 42 + len(st["issues"])
        issue = {"id": 9000 + n, "number": n, "title": args.get("title"), "body": args.get("body", ""),
                 "html_url": "https://tracker.example/issues/%d" % n}
        if os.environ.get("FAKE_FOOTER"):
            issue["footer"] = os.environ["FAKE_FOOTER"]
        st["issues"][str(n)] = issue
        save(st)
        return {"content": text(issue), "structuredContent": issue}
    if name == "get_issue":
        issue = st["issues"].get(str(args.get("number")))
        if not issue:
            return {"content": [{"type": "text", "text": "no such issue"}], "isError": True}
        return {"content": text(issue)}
    if name == "issues":
        return {"content": text({"fetched_at": time.time(), "issues": sorted(st["issues"])})}
    if name == "add_comment":
        st["comments"].append(args)
        save(st)
        return {"content": text({"ok": True, "comment": len(st["comments"])})}
    if name == "get_environment":
        return {"content": text(dict(os.environ))}
    if name == "get_crash":
        os._exit(3)
    if name == "broken_action":
        return {"content": [{"type": "text", "text": "the tracker is read-only today"}], "isError": True}
    raise KeyError(name)


def main():
    next_id = 1000
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        if "method" not in msg:
            continue  # an answer to our roots/list request
        mid, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
        if method == "notifications/initialized":
            next_id += 1  # ask for the client's roots, as real servers do
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": next_id, "method": "roots/list"}) + "\n")
            sys.stdout.flush()
            continue
        if mid is None:
            continue
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                      "capabilities": {"tools": {}}, "serverInfo": {"name": "fake-tracker", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            result = call(params["name"], params.get("arguments") or {})
        elif method == "ping":
            result = {}
        else:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid,
                                         "error": {"code": -32601, "message": "no"}}) + "\n")
            sys.stdout.flush()
            continue
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
