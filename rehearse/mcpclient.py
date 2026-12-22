"""A small MCP client over stdio: Rehearse uses it to reach the server it stands in front of (and the tests use it to
drive Rehearse itself). JSON-RPC 2.0, one message per line."""
from __future__ import annotations

import json
import os
import pathlib
import queue
import shutil
import subprocess
import threading

from . import __version__


class UpstreamError(Exception):
    pass


class MCPClient:
    def __init__(self, cmd, env=None, roots=None, stderr=None):
        exe = shutil.which(cmd[0]) or cmd[0]
        self.cmd = list(cmd)
        self.roots = roots or []
        self.proc = subprocess.Popen([exe] + list(cmd[1:]), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=stderr, env=env if env is not None else os.environ.copy())
        self._write_lock = threading.Lock()
        self._id_lock = threading.Lock()
        self._next = 0
        self._waiters = {}
        self.tools = []
        self.server = {}
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    # wire

    def _send(self, obj):
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        with self._write_lock:
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError) as e:
                raise UpstreamError("the server is not running (%s)" % type(e).__name__)

    def _read(self):
        for raw in self.proc.stdout:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            for m in (msg if isinstance(msg, list) else [msg]):
                if not isinstance(m, dict):
                    continue
                if "method" in m:
                    if "id" in m:
                        self._answer(m)
                    continue
                q = self._waiters.pop(m.get("id"), None)
                if q is not None:
                    q.put(m)
        for q in list(self._waiters.values()):
            q.put({"error": {"code": -32000, "message": "the server exited"}})

    def _answer(self, m):
        """Requests the server sends us: roots are the workspace; nothing else is offered."""
        method = m.get("method")
        if method == "roots/list":
            result = {"roots": [{"uri": pathlib.Path(r).as_uri(), "name": os.path.basename(r) or r}
                                for r in self.roots]}
            self._send({"jsonrpc": "2.0", "id": m["id"], "result": result})
        elif method == "ping":
            self._send({"jsonrpc": "2.0", "id": m["id"], "result": {}})
        else:
            self._send({"jsonrpc": "2.0", "id": m["id"],
                        "error": {"code": -32601, "message": "%s is not supported through rehearse" % method}})

    def request(self, method, params=None, timeout=120):
        with self._id_lock:
            self._next += 1
            rid = self._next
        q = queue.Queue()
        self._waiters[rid] = q
        msg = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)
        try:
            reply = q.get(timeout=timeout)
        except queue.Empty:
            self._waiters.pop(rid, None)
            raise UpstreamError("%s: no answer after %d s" % (method, timeout))
        if "error" in reply:
            raise UpstreamError("%s: %s" % (method, reply["error"].get("message", reply["error"])))
        return reply.get("result", {})

    def notify(self, method, params=None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)

    # MCP

    def start(self, protocol_version="2025-06-18", timeout=120):
        caps = {"roots": {"listChanged": False}} if self.roots else {}
        self.server = self.request("initialize", {"protocolVersion": protocol_version, "capabilities": caps,
                                                  "clientInfo": {"name": "rehearse", "version": __version__}},
                                   timeout=timeout)
        self.notify("notifications/initialized")
        self.tools = self.list_tools()
        return self.server

    def list_tools(self):
        tools, cursor = [], None
        while True:
            res = self.request("tools/list", {"cursor": cursor} if cursor else {})
            tools.extend(res.get("tools", []))
            cursor = res.get("nextCursor")
            if not cursor:
                return tools

    def call(self, name, arguments, timeout=120):
        return self.request("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)


def result_text(result) -> str:
    """The text of an MCP tool result."""
    parts = []
    for c in (result or {}).get("content", []) or []:
        if c.get("type") == "text":
            parts.append(c.get("text", ""))
        elif c.get("type") == "resource" and isinstance(c.get("resource"), dict):
            parts.append(c["resource"].get("text", ""))
    return "\n".join(parts)


def result_value(result):
    """The structured value of a tool result: structuredContent, else its text parsed as JSON, else the text."""
    if isinstance(result, dict) and isinstance(result.get("structuredContent"), (dict, list)):
        return result["structuredContent"]
    text = result_text(result)
    try:
        return json.loads(text)
    except ValueError:
        return text
