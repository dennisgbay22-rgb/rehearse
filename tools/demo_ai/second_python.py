"""Runs one command of the live demo: in a visitor's browser, in a Python of its own that has a copy of the shop and nothing else.

A browser has no shell. What stands here instead knows Python, a few of the simplest commands, and `&&`, `||` and `;` between them.
"""
import base64
import io
import json
import os
import re
import runpy
import shlex
import sys
import time
import traceback

ONLY = "This demo's computer is your browser. It can run Python, and hardly anything else."


def python(args):
    """What `python3 ARGS` does here, and its exit code."""
    args, was = list(args), (sys.argv, list(sys.path), set(sys.modules))
    while args and re.fullmatch("-[BEIOPbdqsuv]+", args[0]):
        args.pop(0)
    if args and re.match("-[mc].", args[0]):
        args[:1] = [args[0][:2], args[0][2:]]
    if not args or args[0] in ("-V", "--version"):
        print("Python %s" % sys.version.split()[0])
        return 0
    try:
        if args[0] in ("-m", "-c") and len(args) < 2:
            print("Argument expected for the %s option" % args[0])
            return 2
        if args[0] == "-m":
            sys.argv = args[1:]
            sys.path.insert(0, os.getcwd())
            runpy.run_module(args[1], run_name="__main__", alter_sys=True)
        elif args[0] == "-c":
            sys.argv = ["-c"] + args[2:]
            sys.path.insert(0, "")
            exec(compile(args[1], "<string>", "exec"), {"__name__": "__main__"})
        elif not os.path.exists(args[0]):
            print("python3: can't open file '%s': [Errno 2] No such file or directory" % os.path.join(os.getcwd(), args[0]))
            return 2
        else:
            sys.argv = args
            sys.path.insert(0, os.path.dirname(os.path.abspath(args[0])))
            runpy.run_path(args[0], run_name="__main__")
    except SystemExit as e:
        if e.code is None or isinstance(e.code, int):
            return int(e.code or 0) & 255
        print(e.code)
        return 1
    except BaseException as e:  # noqa: BLE001 - whatever ends a program, it is shown as Python shows it
        steps = traceback.extract_tb(e.__traceback__)
        mine = [s for s in steps if s.filename != __file__ and "runpy" not in s.filename]
        if args[0] == "-c":  # the lines of a program that is in no file
            said = args[1].split("\n")
            mine = [traceback.FrameSummary("<string>", s.lineno, s.name, line=said[s.lineno - 1]) if s.filename == "<string>" else s for s in mine]
        if args[0] == "-m" and isinstance(e, ImportError) and not mine:
            print("python3: %s" % e)
            return 1
        print("Traceback (most recent call last):\n" + "".join(traceback.format_list(mine) + traceback.format_exception_only(type(e), e)), end="")
        return 1
    finally:
        sys.argv, sys.path[:] = was[0], was[1]
        for name in set(sys.modules) - was[2]:  # the next command starts afresh
            del sys.modules[name]
    return 0


def simple(words):
    """One command without anything around it."""
    env = {}
    while words and re.fullmatch(r"[A-Za-z_]\w*=.*", words[0], re.S):
        name, _, env[name] = words.pop(0).partition("=")
    os.environ.update(env)
    sys.path[:0] = [p for p in env.get("PYTHONPATH", "").split(":") if p]
    if not words:
        return 0
    name, args = os.path.basename(words[0]), words[1:]
    if re.fullmatch(r"python(3(\.\d+)?)?", name):
        return python(args)
    try:
        if name == "cd":
            os.chdir(args[0] if args else os.environ["HOME"])
        elif name == "pwd":
            print(os.getcwd())
        elif name == "echo":
            print(" ".join(args))
        elif name == "ls":
            for at in [a for a in args if not a.startswith("-")] or ["."]:
                print("\n".join(sorted(x for x in os.listdir(at) if not x.startswith("."))) if os.path.isdir(at) else at)
        elif name == "cat":
            for at in args:
                with open(at, encoding="utf-8", errors="replace") as f:
                    print(f.read(), end="")
        elif name not in ("true", ":"):
            print("sh: %s: not found. %s" % (name, ONLY))
            return 127
    except OSError as e:
        print("%s: %s: %s" % (name, e.filename, e.strerror))
        return 1
    return 0


def shell(command):
    words = shlex.shlex(command, posix=True, punctuation_chars=";&|<>()\n")
    words.whitespace, words.whitespace_split, words.commenters = " \t\r", True, ""
    try:
        words = list(words)
    except ValueError as e:
        print("sh: %s" % e)
        return 2
    code, now, joined = 0, [], ";"
    for w in words + [";"]:
        if w == "1" and now[-2:] == ["2", ">&"]:  # what goes wrong is printed with the rest anyway
            del now[-2:]
        elif w == ">&" and now[-1:] == ["2"]:
            now.append(w)
        elif w.strip("\n") in ("&&", "||", ";", "") and not (w and not re.fullmatch(r"[;&|\n]+", w)):
            if now and (joined == ";" or (joined == "&&") == (code == 0)):
                code = simple(now)
            now, joined = [], w.strip("\n") or ";"
        elif re.fullmatch(r"[;&|<>()\n]+", w):
            print("sh: %s doesn't work here. %s" % (w.strip() or w, ONLY))
            return 2
        else:
            now.append(w)
    return code


def there(at):
    out = {}
    for top, _, names in os.walk(at):
        for name in names:
            p = os.path.join(top, name)
            if os.path.isfile(p) and not os.path.islink(p):
                with open(p, "rb") as f:
                    out[os.path.relpath(p, at)] = f.read()
    return out


def run(asked):
    """asked, and what comes back, as JSON: see SecondPython in tools/live_world.py."""
    asked = json.loads(asked)
    at, before = asked["at"], {name: base64.b64decode(data) for name, data in asked["files"].items()}
    for name, data in before.items():
        os.makedirs(os.path.dirname(os.path.join(at, name)), exist_ok=True)
        with open(os.path.join(at, name), "wb") as f:
            f.write(data)
    os.environ.update(HOME=os.path.dirname(at), NO_COLOR="1")
    sys.dont_write_bytecode = True  # as behind the wall: two versions within a second can't be told apart by it
    said, usual, began = io.BytesIO(), (sys.stdin, sys.stdout, sys.stderr), time.monotonic()
    out = io.TextIOWrapper(said, "utf-8", "backslashreplace", newline="\n", write_through=True)
    sys.stdin, sys.stdout, sys.stderr = io.StringIO(), out, out
    try:
        os.chdir(os.path.join(at, asked["folder"]))
        code = shell(asked["command"])
    finally:
        seconds = time.monotonic() - began
        sys.stdin, sys.stdout, sys.stderr = usual
    after = there(at)
    return json.dumps({"key": asked["key"], "code": code, "output": base64.b64encode(said.getvalue()).decode("ascii"), "seconds": seconds, "late": False,
                       "files": {n: base64.b64encode(d).decode("ascii") for n, d in after.items() if before.get(n) != d}, "gone": sorted(set(before) - set(after))})
