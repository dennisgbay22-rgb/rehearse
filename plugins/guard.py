"""The lock. While a rehearsal is on, the app asks this file before every step of its AI, and refuses what the AI may not do itself.

    python3 guard.py prompt    before the person's message goes to the AI
    python3 guard.py tool      before the AI uses a tool

In a rehearsal the AI changes things with Rehearse's tools, where each change is held back until the person has approved it. The app's own
tools would change them at once. So from the start of a rehearsal until the person ends it, the AI has only Rehearse's tools and those that
just look something up. The AI can't end it: only a message of the person's does, or the button on the review page.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LOOKS = ("read_file", "list_directory", "search_files", "http_read", "rehearse_status", "rehearse_take_back", "rehearse_review")  # Rehearse's tools that change nothing
KEEP = 30 * 86400


def app():
    with open(os.path.join(HERE, "app.json"), "rb") as f:
        return json.loads(f.read().decode("utf-8"))


def folder(name):
    return os.path.join(os.environ.get("REHEARSE_HOME") or os.path.join(os.path.expanduser("~"), ".rehearse"), "apps", name)


def path(name, conversation):
    return os.path.join(folder(name), hashlib.sha256(conversation.encode("utf-8")).hexdigest()[:32] + ".json")


def patiently(do, *args):
    """do(*args), again for up to three seconds where Windows refuses it because somebody else has the file in hand, which is over in a moment."""
    end = time.monotonic() + 3
    while True:
        try:
            return do(*args)
        except PermissionError:
            if os.name != "nt" or time.monotonic() > end:
                raise
            time.sleep(0.01)


def read(file):
    try:
        with patiently(open, file, "rb") as f:
            return json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError):
        return None


def write(file, note):
    os.makedirs(os.path.dirname(file), mode=0o700, exist_ok=True)
    new = "%s.%d" % (file, os.getpid())
    with open(new, "w", encoding="utf-8") as f:
        json.dump(note, f)
    patiently(os.replace, new, file)


def switch(file, on, where=None):
    """The lock of one conversation, on or off. where: the folder that it works in."""
    note = read(file) or {}
    if note.get("on") != on or (where and note.get("folder") != where):
        write(file, dict(note, on=on, folder=where or note.get("folder"), since=time.time()))


def seen(file):
    """When the app asked about each of Rehearse's tools."""
    try:
        with open(file[:-5] + ".seen", encoding="ascii") as f:
            return [float(x) for x in f.read().split()]
    except (OSError, ValueError):
        return []


def tidy(name):
    for n in os.listdir(folder(name)):
        old = os.path.join(folder(name), n)
        if time.time() - os.path.getmtime(old) > KEEP:
            os.unlink(old)


def programs():
    """{number: (its parent's, its terminal, its command)} of everything that runs here."""
    if os.path.isdir("/proc/self"):
        out = {}
        for n in filter(str.isdigit, os.listdir("/proc")):
            try:
                with open("/proc/%s/stat" % n, "rb") as f:
                    rest = f.read().rpartition(b")")[2].split()
                with open("/proc/%s/cmdline" % n, "rb") as f:
                    out[int(n)] = (int(rest[1]), rest[4] if rest[4] != b"0" else b"", f.read().decode("utf-8", "replace").split("\0"))
            except (OSError, IndexError):
                continue  # it has just ended
        return out
    if os.name == "nt":
        said = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,"
                               "Name,CommandLine | ConvertTo-Json -Compress"], capture_output=True, check=True).stdout
        out = {}
        for x in json.loads(said.decode("utf-8", "replace")):
            screen = x["Name"].lower() in ("conhost.exe", "openconsole.exe") and "--headless" in str(x["CommandLine"])
            out[x["ProcessId"]] = (x["ParentProcessId"], "its own" if screen else "", [x["Name"], str(x["CommandLine"])])
        return out
    said = subprocess.run(["ps", "-axo", "pid=,ppid=,tty=,args="], capture_output=True, check=True).stdout.decode("utf-8", "replace")
    rows = [line.split(None, 3) for line in said.splitlines()]
    return {int(r[0]): (int(r[1]), r[2].strip("?-"), r[3].split()) for r in rows if len(r) == 4}


def open_terminals(me, conversation):
    """What still runs in a terminal of its own that the app opened for its AI in this conversation. The AI could go on typing commands there, and
    this app doesn't ask about that."""
    if not me.get("terminal"):
        return []
    rows, up, been = programs(), os.getpid(), set()
    while up in rows and not os.path.basename((rows[up][2] or [""])[0]).lower().startswith(me["terminal"]["program"]):
        been.add(up)
        up = rows[up][0]
        if up in been:  # on Windows, the way up can lead round in a circle: the first program of all is its own parent, and numbers are used again
            return []
    out = []
    for n, (parent, screen, command) in rows.items():
        if parent != up or not screen or screen == rows[up][1]:
            continue
        try:
            with open("/proc/%d/environ" % n, "rb") as f:
                whose = dict(x.split(b"=", 1) for x in f.read().split(b"\0") if b"=" in x).get(me["terminal"]["whose"].encode())
            if whose and whose.decode() != conversation:
                continue
        except OSError:
            pass  # only Linux says whose it is
        out.append(" ".join(command).strip()[:60])
    return out


def busy(me, conversation):
    """Why no rehearsal can start in this conversation now, or nothing."""
    still = open_terminals(me, conversation)
    return still and ("%s still has a terminal open from before (%s). %s could type commands there that Rehearse can't hold back. Type %s to close it, "
                      "and then start the rehearsal again." % (me["app"], ", ".join(still), me["ai"], me["terminal"]["stop"]))


def starts(me, text):
    return me["starts"] in text or re.search(r"(?<![\w/$])[/$]rehearse[:.-]task(?![\w-])", text) is not None


def ends(me, text):
    return re.match(r"\s*([/$]rehearse[:.-]end(?![\w-])|%s)" % re.escape(me["ends"]), text) is not None


def written(said):
    """How many messages the person has written in this conversation of Antigravity's, by its own record of it. None: it can't be told."""
    try:
        with open(said["transcriptPath"], "rb") as f:
            steps = [json.loads(line.decode("utf-8")) for line in f if b"USER_INPUT" in line]
        return sum(s.get("type") == "USER_INPUT" and s.get("source") == "USER_EXPLICIT" for s in steps)
    except (KeyError, TypeError, OSError, ValueError, AttributeError):
        return None


def again(said, note):
    """Antigravity has no hook for a message of the person's. It says what they wrote last before every step of its AI, so the same words come many
    times, also after the person has ended the rehearsal on the page. And what a subagent hears was written by the AI."""
    if said.get("conversationId") != said.get("rootConversationId"):
        return True
    n = written(said)
    return bool(said.get("invocationNum")) if n is None else n == note.get("written")


def called(me, said):
    """(the tool that the AI wants to use, which of Rehearse's own that is or nothing, what it gives it)"""
    call = said.get("toolCall") or {}
    tool = str(said.get("tool_name") or said.get("toolName") or call.get("name") or "")
    given = call.get("args") if isinstance(call.get("args"), dict) else {}
    own = re.fullmatch(me["tool"], tool)
    if own:
        return tool, own.group(1), given
    if tool == "call_mcp_tool" and me.get("server") and given.get("ServerName") == me["server"]:
        return tool, str(given.get("ToolName") or "?"), given
    return tool, None, given


def of_the_app(me, said, given):
    """Whether the AI reads what the app itself has written down for it: this plugin's instructions, how a tool works, an answer that was too long."""
    try:
        file, notes = os.path.realpath(given[me["path"]]), os.path.realpath(said["artifactDirectoryPath"])
    except (KeyError, TypeError, ValueError):
        return False
    tools = os.path.join(os.path.dirname(os.path.dirname(notes)), "mcp", me["server"])
    return any(file.startswith(folder + os.sep) for folder in (os.path.realpath(HERE), notes, os.path.realpath(tools)))


def ask(me, event, said):
    """Why the AI may not do this, or nothing."""
    conversation = str(said.get("session_id") or said.get("sessionId") or said.get("conversation_id") or said.get("rootConversationId") or "")
    if not conversation:
        return "Rehearse can't tell which conversation this is." if event == "tool" and any_on(me["name"]) else None
    file = path(me["name"], conversation)
    where = str((said.get("workspacePaths") or [""])[0] or said.get("cwd") or (said.get("workspace_roots") or [""])[0] or os.getcwd())
    if event == "prompt":
        text = str(said.get("prompt") or said.get("lastUserInput") or "")
        if not ends(me, text) and not starts(me, text) or "lastUserInput" in said and again(said, read(file) or {}):
            return None
        if ends(me, text):
            switch(file, False)
        else:
            no = busy(me, conversation)
            if no:
                return no
            switch(file, True, where)
            tidy(me["name"])
        if "lastUserInput" in said:
            write(file, dict(read(file) or {}, written=written(said)))
        return None
    tool, own, given = called(me, said)
    note = read(file) or {}
    if own:
        if own not in LOOKS and not note.get("on"):  # the user asked for a rehearsal in words of their own
            no = busy(me, conversation)
            if no:
                return no + " Tell the user this, and stop here."
            switch(file, True, where)
        elif not note:
            switch(file, False, where)
        with open(file[:-5] + ".seen", "a", encoding="ascii") as f:
            f.write("%.3f\n" % time.time())
        return None
    if not note.get("on") or tool in me["may"] or tool in me["reads"] and me.get("path") and of_the_app(me, said, given):
        return None
    if tool in me["reads"]:
        return ("This is a rehearsal. Read files with %s: it shows your own changes too, and %s shows the files without them."
                % (me["tools"].format("read_file"), tool))
    return ("This is a rehearsal, so %s doesn't let %s do that: it would happen at once. Use Rehearse's tools, whose names start with %s. What "
            "they change waits until the user approves it. Only the user can end the rehearsal, by typing %s." % (
                me["app"], me["ai"], me["tools"].format(""), me["do"].format("end")))


def any_on(name):
    try:
        return any((read(os.path.join(folder(name), n)) or {}).get("on") for n in os.listdir(folder(name)) if n.endswith(".json"))
    except OSError:
        return False


def main():
    me, event, said = app(), sys.argv[1], None
    try:
        said = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        no = ask(me, event, said)
    except Exception as e:  # noqa: BLE001 - while a rehearsal is on, a lock that can't tell stays shut
        no = "Rehearse's lock doesn't work here: %s: %s" % (type(e).__name__, e) if event == "tool" and any_on(me["name"]) else None
    if no:
        how = me.get("says_no") or {}
        if how:  # some apps want it like this as well, or only like this
            print(json.dumps({k: no if v == "WHY" else v for k, v in how["json"].items()}))
        if how.get("code") == 0:
            return
        sys.stderr.write(no + "\n")
        sys.exit(2)
    if event == "tool" and me.get("asks") and isinstance(said, dict) and called(me, said)[1] not in (None, "http_read"):
        print(json.dumps(me["asks"]))  # the app asks the person about all of Rehearse's tools at once, and not about each of them. What http_read reads is real


if __name__ == "__main__":
    main()
