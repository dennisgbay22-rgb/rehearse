"""A search through the project's files, for an app whose AI searches with a shell. In a rehearsal there is no shell, and a search ought to find
the changes too.
"""
import fnmatch
import os
import re

from rehearse.session import PENDING, ToolError

SPEC = {"name": "search_files", "description": (
    "Find the lines that match a regular expression in the project's files, including your staged changes. Gives the file, the number of the "
    "line and the line."), "inputSchema": {"type": "object", "required": ["pattern"], "properties": {
        "pattern": {"type": "string", "description": "A Python regular expression, such as (?i)refund"},
        "path": {"type": "string", "description": "A folder or a file to search in. The whole project if left out."},
        "names": {"type": "string", "description": "Only files whose name matches this, such as *.py"}}}}
LEAVE_OUT = (".git", ".hg", ".svn", ".rehearse", "node_modules", "__pycache__", ".venv", "venv")
MOST = 200


class Searching:
    def tool_search_files(self, pattern, path=".", names=None):
        try:
            wanted = re.compile(pattern)
        except re.error as e:
            raise ToolError("pattern isn't a regular expression: %s" % e)
        rel, found, more = self._rel(path, allow_root=True), [], False
        for name in self._names(rel):
            if names and not fnmatch.fnmatch(os.path.basename(name), names):
                continue
            if not self._staged_file(name) and self._not_readable(name):
                continue
            try:
                at, text = self._file_view(name)
            except (ToolError, OSError):
                continue
            if text is None:  # there is no such file any more, or it isn't a text
                continue
            here = ["%s:%d: %s" % (name, n, line[:300]) for n, line in enumerate(text.splitlines(), 1) if wanted.search(line)]
            if here and not self._staged_file(name):
                blob = self.store.put_blob(text)
                self._record_read({"source": "file", "path": name, "hash": blob, "blob": blob})
            if here:
                self.saw(["files:" + name], "\n".join(line.partition(": ")[2] for line in here), "files:" + name)
            found += here
            if len(found) > MOST:
                more = True
                break
        self.save()
        return "\n".join(found[:MOST] + (["... and more. Use a narrower pattern, path or names."] if more else [])) or "Nothing matches."

    def _names(self, rel):
        """Every file there, as this rehearsal has the project."""
        top, out = self.root if rel == "." else os.path.join(self.root, rel), set()
        if os.path.isfile(top):
            out.add(rel)
        for where, folders, files in os.walk(top):
            folders[:] = [d for d in folders if d not in LEAVE_OUT and not os.path.islink(os.path.join(where, d))
                          and not self._is_ours(os.path.realpath(os.path.join(where, d)))]
            out |= {os.path.relpath(os.path.join(where, n), self.root).replace(os.sep, "/") for n in files}
        for u in self.units.values():
            p = u["payload"].get("path") if u["kind"] == "file" and u["status"] in PENDING else None
            if p and (rel in (".", p) or p.startswith(rel + "/")):
                out.add(p)
        return sorted(out)
