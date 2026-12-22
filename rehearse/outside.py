"""Noticing changes that did not go through Rehearse.

Rehearse only sees what goes through it. An agent that also has its own file or shell tools can change things
directly, and so can a person or another program. So when a session starts, Rehearse notes the size and modification
time of every file in the workspace, and at review it looks again. Whatever changed and wasn't done by Rehearse is
shown, so a bypass is never silent.
"""
from __future__ import annotations

import os

SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache",
             ".ruff_cache", ".tox", ".nox", "dist", "build", ".next", ".nuxt", ".turbo", "target", ".idea", ".vscode",
             ".gradle", ".cache", ".terraform"}
MAX_FILES = 50000


def scan(root, skip=(), limit=MAX_FILES):
    """{relative path: [size, mtime_ns]} for the files under root, and whether the scan stopped at the limit."""
    skip = {os.path.normcase(os.path.realpath(p)) for p in skip}
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        keep = []
        for d in dirnames:
            full = os.path.join(dirpath, d)
            if d in SKIP_DIRS or d.startswith(".rehearse") or os.path.normcase(os.path.realpath(full)) in skip:
                continue
            keep.append(d)
        dirnames[:] = sorted(keep)
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            out[os.path.relpath(full, root).replace(os.sep, "/")] = [st.st_size, st.st_mtime_ns]
            if len(out) >= limit:
                return out, True
    return out, False


def compare(before, after, ignore=()):
    """Paths added, deleted or modified between two scans, except those in ignore."""
    ignore = set(ignore)
    found = []
    for path in sorted(set(before) | set(after)):
        if path in ignore:
            continue
        if path not in before:
            found.append({"path": path, "change": "added"})
        elif path not in after:
            found.append({"path": path, "change": "deleted"})
        elif before[path] != after[path]:
            found.append({"path": path, "change": "modified"})
    return found
