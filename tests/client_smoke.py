"""Use an installed Rehearse the way a client's agent app does, with nothing from this source folder.

Run after `pipx install git+https://github.com/dennisgbay22-rgb/rehearse` (or any install that puts `rehearse` on
PATH). It runs `rehearse setup claude-code` in a project folder whose name has spaces and accents, starts Rehearse
with exactly the command that setup wrote, talks to it over MCP as an agent app would, and approves the changes
through the review page. Exit status 0 means a client could use it; anything else prints what went wrong.
"""
import json
import os
import queue
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

STEP = [0]


def say(text):
    STEP[0] += 1
    print("%2d. %s" % (STEP[0], text), flush=True)


class Agent:
    """The agent app's side of the MCP conversation, over the server's stdin and stdout."""

    def __init__(self, cmd, cwd, env):
        self.proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE)
        self.lines, self.next_id = [], 0
        self.errors = []
        threading.Thread(target=self._read_errors, daemon=True).start()

    def _read_errors(self):
        for raw in self.proc.stderr:
            self.errors.append(raw.decode("utf-8", "replace").rstrip())

    def send(self, method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notify:
            self.next_id += 1
            msg["id"] = self.next_id
        self.proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        self.proc.stdin.flush()
        if notify:
            return None
        deadline = time.time() + 120
        while time.time() < deadline:
            raw = self.proc.stdout.readline()
            if not raw:
                raise RuntimeError("Rehearse closed the connection. Its messages:\n" + "\n".join(self.errors[-30:]))
            reply = json.loads(raw.decode("utf-8"))
            if reply.get("id") == msg["id"]:
                if "error" in reply:
                    raise RuntimeError("%s failed: %s" % (method, reply["error"]))
                return reply["result"]
        raise RuntimeError("no answer to %s within 120 s" % method)

    def call(self, name, **args):
        res = self.send("tools/call", {"name": name, "arguments": args})
        text = "".join(c.get("text", "") for c in res.get("content", []))
        if res.get("isError"):
            raise RuntimeError("%s said: %s" % (name, text))
        return text

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            self.proc.kill()


def review(info, path, body=None):
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (info["port"], path),
                                 data=json.dumps(body).encode("utf-8") if body is not None else None,
                                 headers={"X-Rehearse-Key": info["key"], "Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=120) as r:
        data = r.read()
    return data if path.startswith("/?") else json.loads(data.decode("utf-8"))


def stop_tree(proc):
    """Stop a process and the Rehearse it started, as closing the terminal would."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


def try_the_demo(exe, base, env):
    """`rehearse demo`, the README's first step after installing: its review page works and approving does it."""
    where = os.path.join(base, "the demo")
    extra = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    proc = subprocess.Popen([exe, "demo", "--dir", where, "--no-open"], env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, **extra)
    lines = queue.Queue()
    threading.Thread(target=lambda: [lines.put(r.decode("utf-8", "replace").rstrip()) for r in proc.stdout],
                     daemon=True).start()
    seen, deadline = [], time.time() + 240
    try:
        while time.time() < deadline:
            try:
                line = lines.get(timeout=1)
            except queue.Empty:
                if proc.poll() is not None:
                    break
                continue
            seen.append(line)
            if line.strip().startswith("http://127.0.0.1:"):
                break
        else:
            print("the demo didn't show its review page within 4 minutes:\n" + "\n".join(seen[-40:]))
            return False
        if not any(x.strip().startswith("http://127.0.0.1:") for x in seen):
            print("the demo stopped before showing its review page:\n" + "\n".join(seen[-40:]))
            return False
        say("rehearse demo ran its made-up support task and showed its review page")
        with open(os.path.join(where, "home", "current.json"), encoding="utf-8") as f:
            info = json.load(f)
        if b"Rehearse" not in review(info, "/?key=" + info["key"]):
            print("the demo's review page didn't load")
            return False
        there = review(info, "/api/changes")
        units, runs = there["units"], there["runs"]
        if os.environ.get("REHEARSE_TEST_WALL") and sys.platform != "win32" and [r["code"] for r in runs] != [1, 0]:
            print("the demo didn't repair and test its program:\n" + "\n".join(seen[-40:]))
            return False
        if runs:
            say("the demo's agent ran the tests in the rehearsal: %s" % ", then ".join("passed" if r["code"] == 0 else "failed" for r in runs))
        report = review(info, "/api/apply", {"ids": [u["id"] for u in units], "accept": [], "force": []})
        if report.get("problems") or report.get("stopped") or len(report["applied"]) < 3:
            print("approving the demo's changes didn't go through:", json.dumps(report, indent=1))
            return False
        outbox = os.path.join(where, "outbox")
        mails = [n for n in os.listdir(outbox)] if os.path.isdir(outbox) else []
        if not mails:
            print("the demo's email wasn't sent after approval")
            return False
        say("approved the demo's %d changes; they happened for real (the email is in its outbox)"
            % len(report["applied"]))
        return True
    finally:
        stop_tree(proc)


def main():
    for stream in (sys.stdout, sys.stderr):  # a Windows log can't show every folder name: escape, don't crash
        stream.reconfigure(errors="backslashreplace")
    exe = shutil.which("rehearse")
    if not exe:
        print("`rehearse` is not on PATH: the install didn't put it where a client's shell would find it.")
        return 1
    say("found the installed command: %s" % exe)
    version = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=60)
    if version.returncode != 0 or "rehearse" not in version.stdout:
        print("`rehearse --version` failed:", version.stdout, version.stderr)
        return 1
    say("rehearse --version: %s" % version.stdout.strip().splitlines()[0])

    base = tempfile.mkdtemp(prefix="rehearse-client-")
    project = os.path.join(base, "My Project ü 名前")
    os.makedirs(project)
    with open(os.path.join(project, "notes.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.write("Order 1 is waiting for a refund.\n")
    db = sqlite3.connect(os.path.join(project, "shop.db"))
    db.executescript("CREATE TABLE orders (id INTEGER PRIMARY KEY, status TEXT);"
                     "INSERT INTO orders VALUES (1, 'open'), (2, 'open');")
    db.commit()
    db.close()
    env = dict(os.environ, REHEARSE_HOME=os.path.join(base, "rehearse home"))
    say("made a project folder: %s" % project)

    setup = subprocess.run([exe, "setup", "claude-code", "--sqlite", "shop.db"], cwd=project, env=env,
                           capture_output=True, text=True, timeout=120)
    if setup.returncode != 0:
        print("`rehearse setup claude-code` failed:\n", setup.stdout, setup.stderr)
        return 1
    with open(os.path.join(project, ".mcp.json"), encoding="utf-8") as f:
        entry = json.load(f)["mcpServers"]["rehearse"]
    command = shutil.which(entry["command"]) or entry["command"]
    say("rehearse setup claude-code wrote: %s %s" % (entry["command"], " ".join(entry["args"])))

    agent = Agent([command] + entry["args"], project, env)
    try:
        init = agent.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                         "clientInfo": {"name": "client-smoke", "version": "1"}})
        agent.send("notifications/initialized", notify=True)
        say("started it as an agent app would; it answers as %s" % init.get("serverInfo", {}).get("name"))
        tools = {t["name"] for t in agent.send("tools/list")["tools"]}
        missing = {"read_file", "write_file", "sql", "http_request", "send_email"} - tools
        if missing:
            print("tools missing:", sorted(missing))
            return 1
        say("it offers %d tools, including files, SQL, web requests and email" % len(tools))

        if "refund" not in agent.call("read_file", path="notes.txt"):
            print("reading a real file gave the wrong text")
            return 1
        agent.call("write_file", path="reply ü.txt", content="Refund done for order 1.\n")
        agent.call("sql", sql="UPDATE orders SET status = 'refunded' WHERE id = 1")
        if os.path.exists(os.path.join(project, "reply ü.txt")):
            print("a change happened for real before anyone approved it")
            return 1
        say("the agent read a file, wrote one and changed the database; nothing is real yet")

        with open(os.path.join(env["REHEARSE_HOME"], "current.json"), encoding="utf-8") as f:
            info = json.load(f)
        if b"Rehearse" not in review(info, "/?key=" + info["key"]):
            print("the review page didn't load")
            return 1
        units = review(info, "/api/changes")["units"]
        say("the review page loads and lists %d changes" % len(units))
        report = review(info, "/api/apply", {"ids": [u["id"] for u in units], "accept": [], "force": []})
        if report.get("problems") or report.get("stopped") or len(report["applied"]) != 2:
            print("applying didn't go through:", json.dumps(report, indent=1))
            return 1
        with open(os.path.join(project, "reply ü.txt"), encoding="utf-8") as f:
            ok_file = f.read() == "Refund done for order 1.\n"
        db = sqlite3.connect(os.path.join(project, "shop.db"))
        ok_db = db.execute("SELECT status FROM orders WHERE id = 1").fetchone() == ("refunded",)
        db.close()
        if not (ok_file and ok_db):
            print("after approval the file or the database isn't what the agent asked for")
            return 1
        say("approved: the file and the database changed for real, exactly as the agent asked")
        if not try_the_demo(exe, base, env):
            return 1
    finally:
        agent.close()
        shutil.rmtree(base, ignore_errors=True)
    print("OK: a client can install Rehearse, try the demo and use it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
