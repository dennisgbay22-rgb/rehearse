"""Puts the Claude Code plugin together: python3 tools/claude_plugin.py FOLDER

The plugin is what stands in claude-plugin/, and the parts of Rehearse that a rehearsal on a computer needs, letter for letter as they are
in rehearse/. The GitHub part, the terminal command and the demo stay out. People who install the plugin get this folder and nothing else.
"""
import ast
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGE, OWN = os.path.join(ROOT, "rehearse"), os.path.join(ROOT, "claude-plugin")
STARTS_WITH = ("session", "server", "ready")
STAYS_OUT = ("github", "cli", "demo", "owners", "__main__")


def reads(module):
    """The other parts of Rehearse that a part of it imports."""
    with open(os.path.join(PACKAGE, module + ".py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 1:
            out |= {node.module.split(".")[0]} if node.module else {
                a.name for a in node.names if os.path.exists(os.path.join(PACKAGE, a.name + ".py"))}
    return out


def parts():
    found, todo = set(), list(STARTS_WITH)
    while todo:
        module = todo.pop()
        if module not in found and module not in STAYS_OUT:
            found.add(module)
            todo += reads(module)
    return sorted(found)


def version():
    with open(os.path.join(PACKAGE, "__init__.py"), encoding="utf-8") as f:
        return next(line.split('"')[1] for line in f if line.startswith("__version__"))


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


SECURITY = """# Security policy

This plugin stands between an AI and real systems, so a flaw in it could let something happen that nobody approved. Please report one privately first, not in a public issue.

## Supported versions

The newest one, which is always the one in this repository.

## Reporting a vulnerability

- **On GitHub (preferred):** [report it in Rehearse's main repository](https://github.com/dennisgbay22-rgb/rehearse/security/advisories/new). Every plugin is put together there.
- **By email:** write to Dennis Norman Brown at [dennisgbay22@gmail.com](mailto:dennisgbay22@gmail.com), with "rehearse security" in the subject.

Include the plugin's version, the app and its version, and the shortest way to show the problem. You will get a reply, and credit in the changelog if you want it. Please give a fix the chance to ship before you publish the details.

## What counts

Above all: a change that becomes real without a yes, a secret that the AI gets to see, and a program that gets past its wall. [Rehearse's security policy](https://github.com/dennisgbay22-rgb/rehearse/blob/main/SECURITY.md) has the whole list, and the limits that are known.
"""


def licences(out):
    """All three, in every plugin: the public one, the one for trying it at work, and the one that comes with a paid plan. And where to report a flaw."""
    shutil.copyfile(os.path.join(ROOT, "LICENCE.md"), os.path.join(out, "LICENSE.md"))
    for name in ("COMMERCIAL.md", "TRIAL.md"):
        with open(os.path.join(ROOT, name), encoding="utf-8") as f:
            text = f.read()
        for here, there in (("](LICENCE.md)", "](LICENSE.md)"), ("](README.md#pricing)", "](https://dennisgbay22-rgb.github.io/rehearse/#pricing)")):
            if here not in text:
                raise SystemExit("%s has no %s any more" % (name, here))
            text = text.replace(here, there)
        write(os.path.join(out, name), text)
    write(os.path.join(out, "SECURITY.md"), SECURITY)


def build(out):
    out = os.path.abspath(out)
    kept = [n for n in (os.listdir(out) if os.path.isdir(out) else []) if n != ".git"]
    if kept and not os.path.exists(os.path.join(out, ".claude-plugin", "plugin.json")):
        raise SystemExit("%s has something else in it" % out)
    for name in kept:  # a plugin that was put together before
        path = os.path.join(out, name)
        shutil.rmtree(path) if os.path.isdir(path) and not os.path.islink(path) else os.unlink(path)
    shutil.copytree(OWN, out, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
    os.makedirs(os.path.join(out, "rehearse"))
    for name in ["__init__.py", "page.html"] + [m + ".py" for m in parts()]:
        shutil.copyfile(os.path.join(PACKAGE, name), os.path.join(out, "rehearse", name))
    licences(out)
    manifest = os.path.join(out, ".claude-plugin", "plugin.json")
    with open(manifest, encoding="utf-8") as f:
        plugin = json.load(f)
    plugin["version"] = version()
    write(manifest, json.dumps(plugin, indent=2, ensure_ascii=False) + "\n")
    write(os.path.join(out, ".claude-plugin", "marketplace.json"), json.dumps({
        "name": "rehearse", "owner": {k: plugin["author"][k] for k in ("name", "email")}, "description": plugin["description"],
        "plugins": [{"name": "rehearse", "source": "./", "description": plugin["description"]}]}, indent=2, ensure_ascii=False) + "\n")
    write(os.path.join(out, "tools.json"), tools(out))
    return out


def tools(out):
    """What the plugin says about its tools before anything has started: the same as the rehearsal itself says without any settings."""
    said = subprocess.run([sys.executable, "-B", "-c", (
        "import json, types, rehearsal\n"
        "plain = types.SimpleNamespace(db_backend=None, sqlite=None, http=True, email=True, secrets={}, apply_now_enabled=True, drop='', programs=True, websites={})\n"
        "print(json.dumps(rehearsal.described(rehearsal.specs(plain)), indent=1, ensure_ascii=False))")],
        cwd=out, capture_output=True, check=False, env=dict(os.environ, PYTHONPATH=out, PYTHONIOENCODING="utf-8", REHEARSE_PLUGINS="none"))
    if said.returncode:
        raise SystemExit(said.stderr.decode("utf-8", "replace"))
    return said.stdout.decode("utf-8").replace("\r\n", "\n")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    folder = build(sys.argv[1])
    count = size = 0
    for where, folders, files in os.walk(folder):
        folders[:] = [d for d in folders if d != ".git"]
        count, size = count + len(files), size + sum(os.path.getsize(os.path.join(where, n)) for n in files)
    print("Rehearse %s for Claude Code is in %s: %d files, %d KB" % (version(), folder, count, size // 1024))
