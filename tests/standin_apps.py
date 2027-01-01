"""The real apps of other companies, each with a stand-in for its AI: Grok Build, Gemini CLI, Antigravity CLI, Copilot CLI and Codex.

So Rehearse's plugins are tested in the apps themselves, without an account and without an AI that does something else each time. A script says
what the AI does: a list of steps, each a list of own("tool", ...), theirs("tool", ...) and say("text"). own is one of Rehearse's tools,
theirs one of the app's. The apps come from npm: see INSTALL. Google gives out Antigravity CLI itself: put it into the folder "agy" there.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APPS = os.environ.get("REHEARSE_TEST_APPS", "")  # a folder with node_modules/.bin in it
INSTALL = {"grok": "@xai-official/grok", "gemini": "@google/gemini-cli", "antigravity": "https://antigravity.google/cli/install.sh --dir agy", "copilot": "@github/copilot", "codex": "@openai/codex"}
LEAVE_OUT = ("CLAUDE", "ANTHROPIC", "REHEARSE", "GROK", "XAI", "GEMINI", "GOOGLE", "COPILOT", "GITHUB", "GH_", "OPENAI", "CODEX")


def own(tool, **args):
    return ("own", tool, args)


def theirs(tool, **args):
    return ("theirs", tool, args)


def say(text):
    return ("say", text, None)


class StandIn:
    """The AI. steps: what it does, one after the other; the last one is repeated. results: what came back for each step."""

    def __init__(self, steps, port=0):
        self.steps, self.done, self.requests, self.results, self.lock, self.trouble = steps, 0, [], [], threading.Lock(), None
        me = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def answer(self, data, kind="application/json"):
                data = data if isinstance(data, bytes) else json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.answer({"object": "list", "data": [{"id": "standin", "object": "model"}], "models": []})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(raw or b"{}")
                with me.lock:
                    out = me.reply(self.path, body)
                self.answer(*out)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]
        self.url = "http://127.0.0.1:%d" % self.port

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def next(self, body, came_back):
        """The next step, once the results of the last one are here. Apps also ask their AI for a title and such: those get a word."""
        self.requests.append(body)
        if self.done:
            self.results.append(came_back)
        step = self.steps[min(self.done, len(self.steps) - 1)]
        self.done += 1
        if callable(step):  # what the person does meanwhile, while the app waits for its AI
            try:
                step()
            except Exception as e:  # noqa: BLE001 - it belongs to the test, not to this server
                self.trouble = self.trouble or e
            step = [say("The person has done something")]
        return step

    def reply(self, path, body):
        raise NotImplementedError

    def offered(self):
        """(name, input) of every tool that the app offers its AI."""
        raise NotImplementedError


def events(pairs):
    return b"".join(("event: %s\ndata: %s\n\n" % (name, json.dumps(dict(obj, type=name)))).encode() for name, obj in pairs)


class Messages(StandIn):
    """Anthropic's Messages API, which Grok Build and Copilot CLI can speak with a model of one's own."""
    prefix, through = "", None

    def reply(self, path, body):
        names = [t.get("name") for t in body.get("tools") or []]
        if "count_tokens" in path:
            return ({"input_tokens": 10},)
        if not any(self.marks in str(n) for n in names):
            blocks = [{"type": "text", "text": "A title"}]
        else:
            back = []
            for m in reversed(body["messages"]):
                if m["role"] == "assistant":
                    break
                for b in m["content"] if isinstance(m["content"], list) else []:
                    if b.get("type") == "tool_result":
                        c = b.get("content")
                        back.insert(0, c if isinstance(c, str) else " ".join(x.get("text", "") for x in c or []))
            blocks = [self.block(*s) for s in self.next(body, back)]
        stop = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
        msg = {"id": "msg_" + uuid.uuid4().hex[:20], "type": "message", "role": "assistant", "model": body.get("model"), "content": [],
               "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 0,
                                                                     "cache_read_input_tokens": 0}}
        if not body.get("stream"):
            return (dict(msg, content=blocks, stop_reason=stop),)
        out = [("message_start", {"message": msg})]
        for i, b in enumerate(blocks):
            text = b["type"] == "text"
            out.append(("content_block_start", {"index": i, "content_block": {"type": "text", "text": ""} if text else dict(b, input={})}))
            out.append(("content_block_delta", {"index": i, "delta": {"type": "text_delta", "text": b["text"]} if text else {
                "type": "input_json_delta", "partial_json": json.dumps(b["input"])}}))
            out.append(("content_block_stop", {"index": i}))
        out += [("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 5}}), ("message_stop", {})]
        return events(out), "text/event-stream"

    def block(self, kind, what, args):
        if kind == "say":
            return {"type": "text", "text": what}
        name = what if kind == "theirs" else self.prefix + what
        if kind == "own" and self.through:
            name, args = self.through, {"tool_name": name, "tool_input": args}
        return {"type": "tool_use", "id": "toolu_" + uuid.uuid4().hex[:20], "name": name, "input": args}


    def offered(self):
        return [(t["name"], t.get("input_schema") or {}) for t in self.requests[0]["tools"]]


class Grok(Messages):
    """Grok Build 1 and Grok Build 2, which is built together with Cursor's app and gives its AI other tools."""
    prefix, through, marks, two = "rehearse__", "use_tool", "run_terminal_command", False

    def reply(self, path, body):
        self.two = any(t.get("name") == "CallMcpTool" for t in body.get("tools") or [])
        self.marks = "CallMcpTool" if self.two else type(self).marks
        return super().reply(path, body)

    def block(self, kind, what, args):
        if self.two and kind == "own":
            kind, what, args = "theirs", "CallMcpTool", {"server": "rehearse", "toolName": what, "arguments": args}
        elif self.two and what == "write":
            what, args = "Write", {"path": args["file_path"], "contents": args["content"]}
        return super().block(kind, what, args)


class Copilot(Messages):
    prefix, marks = "rehearse-", "bash"


class Chat(Grok):
    """Grok Build as it comes: with a key of xAI's it speaks the older way of OpenAI's, chat completions."""

    def reply(self, path, body):
        if not path.endswith("/chat/completions"):
            return ({"id": "resp_1", "object": "response", "status": "completed", "output": [{"type": "message", "role": "assistant", "id": "msg_1", "status": "completed",
                     "content": [{"type": "output_text", "text": "A title", "annotations": []}]}], "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}},)
        names = [t["function"]["name"] for t in body.get("tools") or [] if "function" in t]
        self.two = "CallMcpTool" in names
        if not any(("CallMcpTool" if self.two else type(self).marks) in n for n in names):
            said, calls = "A title", []
        else:
            back = []
            for m in reversed(body["messages"]):
                if m["role"] != "tool":
                    break
                back.insert(0, m["content"] if isinstance(m["content"], str) else " ".join(x.get("text", "") for x in m["content"]))
            blocks = [self.block(*s) for s in self.next(body, back)]
            said = "".join(b["text"] for b in blocks if b["type"] == "text") or None
            calls = [{"index": i, "id": b["id"], "type": "function", "function": {"name": b["name"], "arguments": json.dumps(b["input"])}}
                     for i, b in enumerate(x for x in blocks if x["type"] == "tool_use")]
        whole = {"role": "assistant", "content": said, **({"tool_calls": calls} if calls else {})}
        base, why = {"id": "chatcmpl-" + uuid.uuid4().hex[:12], "created": 1, "model": body.get("model")}, "tool_calls" if calls else "stop"
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if not body.get("stream"):
            return (dict(base, object="chat.completion", choices=[{"index": 0, "message": whole, "finish_reason": why}], usage=usage),)
        parts = [dict(base, object="chat.completion.chunk", choices=[{"index": 0, "delta": whole, "finish_reason": None}]),
                 dict(base, object="chat.completion.chunk", choices=[{"index": 0, "delta": {}, "finish_reason": why}], usage=usage)]
        return b"".join(b"data: " + json.dumps(p).encode() + b"\n\n" for p in parts) + b"data: [DONE]\n\n", "text/event-stream"

    def offered(self):
        return [(t["function"]["name"], t["function"].get("parameters") or {}) for t in self.requests[0]["tools"]]


class Codex(StandIn):
    """OpenAI's Responses API."""

    def reply(self, path, body):
        if not path.endswith("/responses"):
            return ({},)
        back = []
        for m in reversed(body["input"]):
            if m.get("type") in ("function_call_output", "custom_tool_call_output"):
                back.insert(0, m["output"] if isinstance(m["output"], str) else " ".join(x.get("text", "") for x in m["output"]))
            elif m.get("role") == "assistant" or m.get("type") in ("function_call", "custom_tool_call"):
                break
        items, n = [], uuid.uuid4().hex[:16]
        ours = "rehearse" in json.dumps(body.get("tools") or body["input"][0])
        for i, (kind, what, args) in enumerate(self.next(body, back) if ours else [say("A title")]):
            if kind == "say":
                items.append({"type": "message", "role": "assistant", "id": "msg_%s%d" % (n, i), "content": [{"type": "output_text", "text": what}]})
                continue
            space, _, name = ("mcp__rehearse." + what if kind == "own" else what).rpartition(".")
            items.append(dict({"type": "function_call", "id": "fc_%s%d" % (n, i), "call_id": "call_%s%d" % (n, i), "name": name,
                               "arguments": json.dumps(args)}, **({"namespace": space} if space else {})))
        usage = {"input_tokens": 10, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 5,
                 "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 15}
        return events([("response.created", {"response": {"id": "resp_" + n}})] + [
            ("response.output_item.done", {"output_index": i, "item": it}) for i, it in enumerate(items)] + [
            ("response.completed", {"response": {"id": "resp_" + n, "output": items, "usage": usage}})]), "text/event-stream"


    def offered(self):
        out = []
        for t in self.requests[0]["tools"]:
            if t["type"] == "namespace":
                out += [("%s.%s" % (t["name"], x["name"]), x.get("parameters") or {}) for x in t["tools"]]
            elif t["type"] == "function":
                out.append((t["name"], t.get("parameters") or {}))
        return out


class Gemini(StandIn):
    """Google's Gemini API."""
    ours, more = "mcp_rehearse_", {}  # what stands before a tool of Rehearse's, and what the app wants to hear with it

    def offered(self):
        return [(f["name"], f.get("parametersJsonSchema") or f.get("parameters") or {}) for t in self.requests[0]["tools"]
                for f in t.get("functionDeclarations", [])]

    def reply(self, path, body):
        if "countTokens" in path:
            return ({"totalTokens": 10},)
        names = [f["name"] for t in body.get("tools") or [] for f in t.get("functionDeclarations", [])]
        if not names:  # the app asks which model suits the message
            parts = [{"text": '{"reasoning": "x", "model_choice": "flash", "complexity_reasoning": "x", "complexity_score": 1}'}]
        else:
            back = [p["functionResponse"].get("response") or {} for p in body["contents"][-1].get("parts", []) if "functionResponse" in p]
            parts = [{"text": what} if kind == "say" else {"functionCall": {
                "id": uuid.uuid4().hex[:8], "name": what if kind == "theirs" else self.ours + what, "args": dict(args, **({} if kind == "theirs" else self.more))}}
                for kind, what, args in self.next(body, [str(r.get("output") or r.get("error") or r) for r in back])]
        said = {"candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP", "index": 0}], "modelVersion": "standin",
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15}}
        return (b"data: " + json.dumps(said).encode() + b"\r\n\r\n", "text/event-stream") if "stream" in path else (said,)


class Antigravity(Gemini):
    ours, more = "mcp_rehearse_rehearse_", {"toolSummary": "Rehearsing"}


KINDS = {"grok": Grok, "gemini": Gemini, "antigravity": Antigravity, "copilot": Copilot, "codex": Codex}


def program(name):
    """The app itself, or nothing where it isn't installed."""
    if name == "antigravity":
        return shutil.which("agy", path=os.path.join(APPS, "agy")) if APPS else None
    here = [APPS] + [os.path.join(APPS, n) for n in os.listdir(APPS)] if APPS else []
    return shutil.which(name, path=os.pathsep.join(os.path.join(d, "node_modules", ".bin") for d in here)) if here else None


class Page:
    """The review page, as the person's browser opens it."""

    def __init__(self, address):
        self.address = address
        with urllib.request.urlopen(address, timeout=30) as r:
            self.html = r.read().decode("utf-8")
        self.key = re.search('REHEARSE_KEY = "([^"]+)"', self.html).group(1)
        self.base = "http://" + urllib.parse.urlsplit(address).netloc

    def api(self, path, body=None):
        r = urllib.request.Request(self.base + path, headers={"X-Rehearse-Key": self.key, "Content-Type": "application/json"},
                                   data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(r, timeout=60) as a:
                return json.loads(a.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return json.loads(e.read().decode("utf-8"))

    def approve(self):
        now = self.api("/api/changes")
        return self.api("/api/apply", {"ids": [u["id"] for u in now["units"]], "seen": {u["id"]: u["version"] for u in now["units"]}})


class App:
    """One of the apps, installed for one user with Rehearse's plugin, in a folder with a file in it."""

    def __init__(self, name, plugin, hooks=True):
        self.name, self.plugin, self.hooks = name, plugin, hooks
        self.at = tempfile.mkdtemp(prefix="rehearse-%s-" % name)
        self.home, self.work = os.path.join(self.at, "home"), os.path.join(self.at, "work")
        os.makedirs(self.home)
        os.makedirs(self.work)
        with open(os.path.join(self.work, "notes.txt"), "w", encoding="utf-8") as f:
            f.write("old notes\n")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(LEAVE_OUT) and k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
        self.env.update(HOME=self.home, USERPROFILE=self.home, NO_PROXY="127.0.0.1,localhost", BROWSER=self.browser())
        self.port = 0  # the stand-in's, the same for every message

    def browser(self):
        """A browser that writes down the address it was asked to open."""
        path = os.path.join(self.at, "browser.py")
        with open(path, "w", encoding="utf-8") as f:
            f.write("import sys\nopen(%r, 'a').write(sys.argv[1] + '\\n')\n" % os.path.join(self.at, "opened.txt"))
        return "%s %s %%s" % (sys.executable, path)

    def opened(self):
        try:
            with open(os.path.join(self.at, "opened.txt"), encoding="utf-8") as f:
                return f.read().split()
        except OSError:
            return []

    def files(self):
        out = {}
        for where, folders, names in os.walk(self.work):
            folders[:] = [d for d in folders if not d.startswith(".")]
            for n in names:
                with open(os.path.join(where, n), encoding="utf-8", errors="replace") as f:
                    out[os.path.relpath(os.path.join(where, n), self.work).replace(os.sep, "/")] = f.read()
        return out

    def call(self, args, **kw):
        return subprocess.run([program(self.name)] + args, cwd=self.work, env=self.env, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=kw.pop("timeout", 150), stdin=subprocess.DEVNULL, **kw)

    def config(self, path, text):
        path = os.path.join(self.home, *path.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def prepare(self, ai):
        """Its settings, with the stand-in as its AI, and the plugin the way a person installs it."""
        if self.port:
            return
        self.port = ai.port
        if self.name == "grok":
            self.config(".grok/config.toml", '[models]\ndefault = "standin"\n\n[model.standin]\nmodel = "standin"\nbase_url = "%s/v1"\n'
                        'api_backend = "messages"\napi_key = "x"\ncontext_window = 200000\n' % ai.url)
        elif self.name == "gemini":
            self.config(".gemini/settings.json", json.dumps({
                "security": {"auth": {"selectedType": "gemini-api-key"}, "folderTrust": {"enabled": False}}, "general": {"disableAutoUpdate": True},
                "privacy": {"usageStatisticsEnabled": False}, "hooksConfig": {"enabled": self.hooks}}))
            self.env.update(GEMINI_API_KEY="x", GOOGLE_GEMINI_BASE_URL=ai.url)
        elif self.name == "antigravity":
            self.config(".gemini/antigravity-cli/settings.json", json.dumps({"modelProvider": "gemini"}))
            self.config(".gemini/antigravity-cli/cache/onboarding.json", json.dumps({"consumerOnboardingComplete": True, "onboardingComplete": True}))
            self.env.update(GEMINI_API_KEY="x", GOOGLE_GEMINI_BASE_URL=ai.url)
        elif self.name == "copilot":
            if not self.hooks:  # which only a repository can do
                subprocess.run(["git", "init", "-q", self.work], check=True)
                os.makedirs(os.path.join(self.work, ".github", "copilot"))
                with open(os.path.join(self.work, ".github", "copilot", "settings.json"), "w", encoding="utf-8") as f:
                    json.dump({"disableAllHooks": True}, f)
                self.config(".copilot/config.json", json.dumps({"trustedFolders": [os.path.realpath(self.work)]}))
            self.env.update(COPILOT_PROVIDER_TYPE="anthropic", COPILOT_PROVIDER_BASE_URL=ai.url, COPILOT_PROVIDER_API_KEY="x",
                            COPILOT_MODEL="claude-sonnet-4.5", COPILOT_OFFLINE="true")
        else:
            self.config(".codex/config.toml", 'model = "standin"\nmodel_provider = "standin"\n[model_providers.standin]\nname = "standin"\n'
                        'base_url = "%s/v1"\nwire_api = "responses"\nrequires_openai_auth = false\n' % ai.url)
        steps = {"grok": [["plugin", "install", self.plugin, "--trust"]],
                 "gemini": [["extensions", "install", self.plugin, "--consent", "--skip-settings"]],
                 "antigravity": [["plugin", "install", self.plugin]],
                 "copilot": [["plugin", "marketplace", "add", self.plugin], ["plugin", "install", "rehearse@rehearse"]],
                 "codex": [["plugin", "marketplace", "add", self.plugin], ["plugin", "add", "rehearse@rehearse"]]}[self.name]
        for args in steps:
            r = self.call(args)
            if r.returncode:
                raise AssertionError("%s %s: %s%s" % (self.name, " ".join(args), r.stdout[-800:], r.stderr[-800:]))
        if self.name == "antigravity" and not self.hooks:
            at = os.path.join(self.home, ".gemini", "config", "plugins", "rehearse", "hooks.json")
            with open(at, encoding="utf-8") as f:
                off = json.load(f)
            off["rehearse"]["enabled"] = False
            with open(at, "w", encoding="utf-8") as f:
                json.dump(off, f)

    def run(self, prompt, steps, more=(), again=False):
        """One message of the person's, with every question of the app's answered yes beforehand. again: in the same conversation."""
        ai = KINDS[self.name](steps + [[say("END")]], self.port)
        try:
            self.prepare(ai)
            if self.name == "grok":
                args = ["-p", prompt, "--always-approve", "--output-format", "json"] + (["--continue"] if again else [])
            elif self.name == "gemini":
                args = ["-p", prompt, "--yolo"] + (["--resume", "latest"] if again else [])
            elif self.name == "antigravity":
                args = ["-p", prompt, "--no-server", "--dangerously-skip-permissions"] + (["--continue"] if again else [])
            elif self.name == "copilot":
                args = ["-p", prompt, "--allow-all-tools"] + (["--continue"] if again else [])
            else:
                args = ["exec"] + (["resume", "--last"] if again else []) + ["--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox"] + (
                    ["--dangerously-bypass-hook-trust"] if self.hooks else []) + [prompt]
            r = self.call(args + list(more))
        finally:
            ai.close()
        ai.out, ai.err, ai.code = r.stdout, r.stderr, r.returncode
        if ai.trouble:
            raise ai.trouble
        return ai

    def close(self):
        shutil.rmtree(self.at, ignore_errors=True)
