"""Files that aren't small texts: pictures, PDFs, archives, and anything large.

Their content never travels through the agent or the review page as text. It is copied aside when it is staged, compared
by its fingerprint (SHA-256), put in place byte for byte at approval, and read in pieces, so a file of any size takes
little memory. What it replaces is kept too, so that it can be put back.
"""
from __future__ import annotations

import base64
import binascii
import os
import stat
import struct

from .core import MB, PENDING, TEXT, ToolError, bases_in, file_hash, text_in

SHOWN = 4 * MB          # pictures up to this size are shown to the agent and on the review page
PICTURES = {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif", "WebP": "image/webp"}
STARTS = ((b"%PDF-", "PDF"), (b"PK\x03\x04", "ZIP"), (b"\x1f\x8b", "gzip"), (b"SQLite format 3\0", "SQLite database"),
          (b"ID3", "MP3"), (b"OggS", "Ogg"), (b"fLaC", "FLAC"), (b"\x7fELF", "Linux program"), (b"MZ", "Windows program"),
          (b"BM", "BMP"), (b"\0\0\x01\0", "icon"), (b"wOF2", "font"), (b"wOFF", "font"), (b"7z\xbc\xaf\x27\x1c", "7-Zip"))
INSIDE_ZIP = {".docx": "Word", ".xlsx": "Excel", ".pptx": "PowerPoint", ".jar": "Java", ".apk": "Android", ".odt": "OpenDocument",
              ".epub": "EPUB", ".whl": "Python"}


def nice(size):
    for unit, step in (("GB", 1024 * MB), ("MB", MB), ("KB", 1024)):
        if size >= step:
            return ("%.1f %s" % (size / step, unit)).replace(".0 ", " ")
    return "%d byte%s" % (size, "" if size == 1 else "s")


def picture(head):
    """(kind, width, height) of a picture, from its first bytes, or None."""
    try:
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            return ("PNG",) + struct.unpack(">II", head[16:24])
        if head[:6] in (b"GIF87a", b"GIF89a"):
            return ("GIF",) + struct.unpack("<HH", head[6:10])
        if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            if head[12:16] == b"VP8X":
                return "WebP", 1 + int.from_bytes(head[24:27], "little"), 1 + int.from_bytes(head[27:30], "little")
            if head[12:16] == b"VP8L":
                bits = int.from_bytes(head[21:25], "little")
                return "WebP", 1 + (bits & 0x3FFF), 1 + (bits >> 14 & 0x3FFF)
            return ("WebP",) + tuple(x & 0x3FFF for x in struct.unpack("<HH", head[26:30]))
        if head[:3] == b"\xff\xd8\xff":
            at = 2
            while at + 9 < len(head):
                if head[at] != 0xFF:
                    return "JPEG", 0, 0
                marker = head[at + 1]
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    height, width = struct.unpack(">HH", head[at + 5:at + 9])
                    return "JPEG", width, height
                at += 2 + struct.unpack(">H", head[at + 2:at + 4])[0] if marker != 0xFF else 1
            return "JPEG", 0, 0
    except (struct.error, IndexError):
        pass
    return None


def describe(head, size, name):
    """What a file is, for a person: "PNG picture, 640 × 480, 34 KB"."""
    seen = picture(head)
    if seen:
        return "%s picture, %s%s" % (seen[0], "%d × %d, " % seen[1:] if seen[1] else "", nice(size))
    try:
        head.decode("utf-8")
        text = b"\0" not in head
    except UnicodeDecodeError as e:  # a character cut in two at the very end is fine
        text = len(head) < size and e.start > len(head) - 4 and b"\0" not in head
    if text and not head.startswith(b"%PDF-"):
        return "text file, %s" % nice(size)
    kind = next((k for start, k in STARTS if head.startswith(start)), None)
    if kind == "ZIP":
        kind = INSIDE_ZIP.get(os.path.splitext(name)[1].lower(), "ZIP")
    if kind is None and head[4:8] == b"ftyp":
        kind = "video"
    return "%s file, %s" % (kind or "binary", nice(size))


def about(path, name):
    """What the file at path is, for a person."""
    with open(path, "rb") as f:
        return describe(f.read(256 * 1024), os.path.getsize(path), name)


def as_picture(path):
    """(MIME type, base64) of a picture that can be shown, or None."""
    if os.path.getsize(path) > SHOWN:
        return None
    with open(path, "rb") as f:
        data = f.read()
    seen = picture(data[:64])
    return (PICTURES[seen[0]], base64.b64encode(data).decode("ascii")) if seen else None


def from_base64(content):
    try:
        return base64.b64decode("".join(content.split()), validate=True)
    except (binascii.Error, ValueError):
        return None


class BigFiles:
    max_file = 100 * MB

    @property
    def drop(self):
        """Where an agent with its own tools can leave files it made, for copy_file to bring in."""
        return os.path.join(self.dir, "drop")

    def _too_big(self, size, name):
        if size > self.max_file:
            raise ToolError("%s is %s, and the limit is %s (the user can raise it with --max-file)" % (
                name, nice(size), nice(self.max_file)))

    # reading

    def _read_big(self, rel, path, first_line, lines):
        """What read_file answers for a file that isn't a small text."""
        what = about(path, rel)
        shown = as_picture(path)
        if shown:
            return {"content": [{"type": "text", "text": "%s: %s" % (rel, what)},
                                {"type": "image", "mimeType": shown[0], "data": shown[1]}]}
        if what.startswith("text"):
            with open(path, "rb") as f:
                return part_of(f, rel, what, first_line, lines)
        return ("%s: %s. Its content can't be shown as text. You can copy, move or delete it, or replace it with "
                "write_file and encoding=\"base64\"." % (rel, what))

    # staging

    def _set_raw(self, u, blob, copied_from=None, mode=None, hunks=()):
        """Give a change a content that isn't handled as text."""
        p = u["payload"]
        p.pop("by", None)
        p.update({"raw": True, "now": about(self.store.path(blob), p["path"]), "from": copied_from, "mode": mode,
                  "hunks": list(hunks), "final_blob": blob})
        return self._settled(u)

    def _write_bytes(self, rel, data):
        self._too_big(len(data), rel)
        u = self._file_unit(rel)
        try:
            text = data.decode("utf-8") if len(data) <= TEXT else None
        except UnicodeDecodeError:
            text = None
        return u, self._set_final(u, text) if text is not None else self._set_raw(u, self.store.put_bytes(data))

    def _copy(self, source, rel):
        """Stage a copy of a file, as it is or as this rehearsal has made it. Returns (the change, whether it changes
        anything, the source's name)."""
        given = self._a_path(source) if isinstance(source, str) else ""
        real, drop = os.path.realpath(given), os.path.realpath(self.drop)
        if os.path.isabs(given) and real.startswith(drop + os.sep):  # something the agent made with its own tools
            name, path, staged = os.path.basename(real), real, None
        else:
            name = self._rel(source)
            self._readable(name)
            staged, path = self._staged_file(name), os.path.join(self.root, name)
            if name == rel:
                raise ToolError("that is the same file")
        if staged:
            path = self.store.path(staged["payload"]["final_blob"]) if staged["payload"]["final_blob"] else ""
        if os.path.isdir(path):
            raise ToolError("%s is a directory; do this for each of its files" % name)
        if not os.path.isfile(path):
            raise ToolError("%s: no such file" % name)
        self._too_big(os.path.getsize(path), name)
        mode = staged["payload"].get("mode") if staged else stat.S_IMODE(os.stat(path).st_mode)
        if not staged and not real.startswith(drop + os.sep):  # what is copied rests on what the source holds now
            self._record_read({"source": "file", "path": name, "hash": file_hash(path), "blob": None})
        text = text_in(path) if not (staged and staged["payload"].get("raw")) else None
        self.saw(["files:" + name], text or "", "files:" + name)
        origin = staged["payload"].get("from") if staged and staged["payload"]["base"] is None else None
        origin = origin or name  # a copy of a new copy is a copy of the first one
        u = self._file_unit(rel)
        if text is None:
            return u, self._set_raw(u, self.store.put_file(path), origin, mode), name
        changes = self._set_final(u, text)
        u["payload"].update({"from": origin, "mode": mode})
        self.save()
        return u, changes, name

    def tool_copy_file(self, source, path):
        rel = self._rel(path)
        u, changes, name = self._copy(source, rel)
        if not changes:
            return "%s already has the same content as %s, so nothing is staged for it." % (rel, name)
        return "Copied %s to %s (%s). Staged as change #%d." % (name, rel, u["payload"].get("now") or "text", u["n"])

    def tool_move_file(self, source, path):
        rel, name = self._rel(path), self._rel(source)
        u, changes, _ = self._copy(name, rel)
        for x in self.units.values():  # what was moved here before has now gone on
            if x["kind"] == "file" and x["status"] in PENDING and x["payload"].get("to") == name:
                x["payload"]["to"] = rel
        gone = self._file_unit(name)
        gone["payload"]["to"] = rel
        gone["after"] = [u["id"]] if changes else []  # the old file goes only once the new one is there
        if self._set_final(gone, None):
            return "Moved %s to %s. Staged as changes #%d and #%d." % (name, rel, u["n"], gone["n"]) if changes else (
                "%s already has the same content, so moving it only deletes %s. Staged as change #%d." % (rel, name, gone["n"]))
        return "Moved %s to %s. Staged as change #%d." % (name, rel, u["n"])

    def _edit_big(self, rel, path, old, new):
        """Replace one place in a large text, showing only that place."""
        if bases_in(new) & set(self.state["tokens"]):
            raise ToolError("placeholders can't go into a file this large (%s)" % rel)
        self._too_big(os.path.getsize(path), rel)
        with open(path, "rb") as f:
            data = f.read()
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise ToolError("%s is not a text file, so it can't be edited; replace it instead" % rel)
        find, put = old.encode("utf-8"), new.encode("utf-8")
        count = data.count(find)
        if count != 1:
            raise ToolError("old_text %s in %s%s" % ("appears %d times" % count if count else "was not found", rel,
                                                    "; include more of the surrounding text" if count else ""))
        at = data.index(find)
        start, stop = data.rfind(b"\n", 0, at) + 1, data.find(b"\n", at + len(find))
        stop = len(data) if stop < 0 else stop
        u = self._file_unit(rel)
        hunk = "@@ line %d @@\n" % (data.count(b"\n", 0, at) + 1)
        for sign, text in (("-", data[start:stop]), ("+", data[start:at] + put + data[at + len(find):stop])):
            hunk += "".join("%s%s\n" % (sign, x[:2000]) for x in text.decode("utf-8").split("\n")[:200])
        blob = self.store.put_bytes(data[:at] + put + data[at + len(find):])
        p = u["payload"]
        return u, self._set_raw(u, blob, p.get("from"), p.get("mode"), (p.get("hunks") or [])[-49:] + [hunk])

    # showing

    def file_picture(self, uid, side):
        """A picture before or after a change, for the review page: {"type", "data"}, or None if there is none to show."""
        with self.lock:
            u = self.units.get(uid)
            p = u["payload"] if u is not None and u["kind"] == "file" else None
            if p is None:
                return None
            blob = p.get("final_blob") if side == "after" else p.get("old_blob")
            path = self.store.path(blob) if blob else os.path.join(self.root, p["path"]) if side == "before" else None
            if not path or not os.path.isfile(path) or not blob and file_hash(path) != p["base"]:
                return None
            shown = as_picture(path)
            return {"type": shown[0], "data": shown[1]} if shown else None


def part_of(lines_in, rel, what, first, count):
    """Some lines of a long text, and how to ask for others."""
    first, count = max(1, first or 1), max(1, min(count or 200, 5000))
    out, total, room = [], 0, 200000
    for line in lines_in:
        total += 1
        if first <= total < first + count and room > 0:
            text = line.decode("utf-8", "replace") if isinstance(line, bytes) else line
            out.append(text[:room])
            room -= len(text)
    end = first + len(out) - 1
    if not out:
        return "%s has only %d lines (%s)" % (rel, total, what)
    more = "" if end >= total else " For more, give first_line=%d." % (end + 1)
    return "[%s: %s, %d lines; these are %d to %d.%s]\n%s" % (rel, what, total, first, end, more, "".join(out))
