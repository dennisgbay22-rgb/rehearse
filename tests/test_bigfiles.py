"""Pictures, archives and big files: staged, checked, applied and undone byte for byte."""
import base64
import hashlib
import os
import struct
import subprocess
import sys
import unittest
import zlib

from helpers import ROOT, RehearseCase

sys.path.insert(0, ROOT)

from rehearse import bigfiles, github  # noqa: E402
from rehearse.core import Store  # noqa: E402
from test_github import GitHubFlow, Session, git  # noqa: E402


def png(width, height, colour=b"\x20\x90\x50"):
    def part(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + part(b"IDAT", zlib.compress((b"\0" + colour * width) * height)) + part(b"IEND", b""))


class WhatAFileIs(unittest.TestCase):
    def test_descriptions(self):
        jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\0" * 10 + b"\xff\xc0\x00\x11\x08\x01\xe0\x02\x80" + b"\0" * 20
        for head, size, name, says in (
                (png(640, 480), 35000, "a.png", "PNG picture, 640 × 480, 34.2 KB"), (jpeg, 2048, "a.jpg", "JPEG picture, 640 × 480, 2 KB"),
                (b"GIF89a\x05\x00\x07\x00", 900, "a.gif", "GIF picture, 5 × 7, 900 bytes"), (b"%PDF-1.7\n", 3 * bigfiles.MB, "a.pdf", "PDF file, 3 MB"),
                (b"PK\x03\x04\0\0", 10, "a.docx", "Word file, 10 bytes"), (b"PK\x03\x04\0\0", 10, "a.zip", "ZIP file, 10 bytes"),
                (b"BMI,weight\n1,2\n", 6 * bigfiles.MB, "a.csv", "text file, 6 MB"), (b"\0\1\2", 1, "a.bin", "binary file, 1 byte"),
                ("naïve ".encode() * 9 + b"\xc3", 100, "a.txt", "text file, 100 bytes"), (b"\xff\xd8\xff", 3, "a.jpg", "JPEG picture, 3 bytes"),
                (b"\x89PNG\r\n\x1a\n", 8, "a.png", "binary file, 8 bytes")):
            self.assertEqual(bigfiles.describe(head, size, name), says)

    def test_a_damaged_store_is_noticed(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(os.path.join(tmp, "s"))
            h = store.put_bytes(b"\0good")
            self.assertEqual(h, hashlib.sha256(b"\0good").hexdigest())
            self.assertEqual(store.put_bytes(b"\0good"), h)
            with open(store.path(h), "wb") as f:
                f.write(b"\0evil")
            to = os.path.join(tmp, "out")
            with self.assertRaises(OSError):
                store.take(h, to, 0o644)
            self.assertFalse(os.path.exists(to))
            self.assertEqual(sorted(os.listdir(os.path.join(tmp, "s", "blobs"))), [h])  # nothing half-written is left


class Staging(RehearseCase):
    def put(self, name, data):
        path = os.path.join(self.ws, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def real(self, name):
        try:
            with open(os.path.join(self.ws, name), "rb") as f:
                return f.read()
        except FileNotFoundError:
            return None

    def undo(self, *ns):
        ids = {u["n"]: u["id"] for u in self.changes()["units"]}
        return self.api_call("/api/undo", {"ids": [ids[n] for n in ns]})

    def test_looking_at_files(self):
        self.put("logo.png", png(12, 8))
        self.put("tool.bin", b"\0\1\2" * 100)
        self.put("long.csv", b"".join(b"row %07d,%s\n" % (i, b"x" * 40) for i in range(120000)))
        res = self.client.call("read_file", {"path": "logo.png"})
        self.assertEqual(res["content"][0]["text"].split(",")[:2], ["logo.png: PNG picture", " 12 × 8"])
        self.assertEqual((res["content"][1]["mimeType"], base64.b64decode(res["content"][1]["data"])), ("image/png", png(12, 8)))
        self.assertIn("can't be shown as text", self.ok("read_file", path="tool.bin"))
        text = self.ok("read_file", path="long.csv", first_line=70000, lines=2)
        self.assertIn("120000 lines; these are 70000 to 70001. For more, give first_line=70002.", text)
        self.assertIn("row 0069999,", text)
        self.assertNotIn("row 0070001,", text)
        self.assertIn("[notes.txt: text file, 18 bytes, 2 lines; these are 2 to 2.]\nline two", self.ok("read_file", path="notes.txt", first_line=2, lines=5))
        self.assertIn("has only 2 lines", self.ok("read_file", path="notes.txt", first_line=9))

    def test_a_picture_replaced_and_put_back(self):
        old, new = png(12, 8), png(30, 20, b"\xc0\x30\x30")
        self.put("logo.png", old)
        self.assertIn("PNG picture, 30 × 20", self.ok("write_file", path="logo.png", content=base64.b64encode(new).decode(), encoding="base64"))
        self.assertEqual(self.real("logo.png"), old)
        u = self.unit(1)
        self.assertEqual((u["title"], u["detail"]["was"].split(",")[1], u["detail"]["now"].split(",")[1]), ("Replace logo.png", " 12 × 8", " 30 × 20"))
        for side, want in (("before", old), ("after", new)):
            got = self.api_call("/api/picture?id=%s&side=%s" % (u["id"], side))
            self.assertEqual(base64.b64decode(got["data"]), want)
        self.assertEqual(len(self.apply()["applied"]), 1)
        self.assertEqual(self.real("logo.png"), new)
        self.assertEqual(base64.b64decode(self.api_call("/api/picture?id=%s&side=before" % u["id"])["data"]), old)
        self.assertEqual(self.undo(1)["stopped"], None)
        self.assertEqual(self.real("logo.png"), old)

    def test_moving_never_loses_a_file(self):
        data = png(12, 8)
        os.chmod(self.put("a/old.png", data), 0o640)
        self.assertIn("changes #1 and #2", self.ok("move_file", source="a/old.png", path="b/new.png"))
        self.assertEqual([u["title"] for u in self.changes()["units"]], ["Create b/new.png, a copy of a/old.png", "Delete a/old.png, moved to b/new.png"])
        report = self.apply([2])  # ticking only the deletion holds it back
        self.assertEqual((report["applied"], [h["n"] for h in report["held"]]), ([], [2]))
        self.assertEqual(self.real("a/old.png"), data)
        self.assertEqual(len(self.apply()["applied"]), 2)
        self.assertEqual((self.real("a/old.png"), self.real("b/new.png")), (None, data))
        if os.name != "nt":
            self.assertEqual(os.stat(os.path.join(self.ws, "b/new.png")).st_mode & 0o777, 0o640)
        self.assertIn("undo #2 first", self.unit(1)["undo"]["why"])
        self.assertEqual(self.undo(1)["undone"], [])
        self.assertEqual(len(self.undo(1, 2)["undone"]), 2)
        self.assertEqual((self.real("a/old.png"), self.real("b/new.png")), (data, None))

    def test_moving_twice_and_swapping(self):
        a, b = png(4, 4), png(5, 5)
        self.put("a.png", a)
        self.put("b.png", b)
        self.ok("move_file", source="a.png", path="middle.png")
        self.ok("move_file", source="middle.png", path="end.png")
        units = {u["title"]: u for u in self.changes()["units"]}
        self.assertEqual(sorted(units), ["Create end.png, a copy of a.png", "Delete a.png, moved to end.png"])
        self.assertEqual(units["Delete a.png, moved to end.png"]["deps"], [units["Create end.png, a copy of a.png"]["id"]])
        self.ok("move_file", source="end.png", path="a.png")  # and back: nothing is left to do
        self.assertEqual(self.changes()["units"], [])
        for source, path in (("a.png", "hold.png"), ("b.png", "a.png"), ("hold.png", "b.png")):
            self.ok("move_file", source=source, path=path)
        units = self.changes()["units"]
        self.assertEqual([(u["title"], u["deps"]) for u in units], [("Replace a.png", []), ("Replace b.png", [])])
        self.assertEqual(len(self.apply()["applied"]), 2)
        self.assertEqual((self.real("a.png"), self.real("b.png"), self.real("hold.png")), (b, a, None))

    def test_moving_a_text_keeps_its_placeholders(self):
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={}))
        self.ok("write_file", path="draft.txt", content="see %s.url\n" % t)
        self.ok("move_file", source="draft.txt", path="final.txt")
        self.assertEqual([u["title"] for u in self.changes()["units"]][1:], ["Create final.txt, a copy of draft.txt"])
        self.apply()
        self.assertEqual((self.real("draft.txt"), self.real("final.txt")), (None, b"see http://example.test/t/500\n"))

    def test_text_and_picture_in_the_same_place(self):
        self.put("x", png(4, 4))
        self.ok("write_file", path="x", content="now a text\n")
        self.assertEqual(self.unit(1)["detail"]["was"].split(",")[0], "PNG picture")
        self.assertIn("+now a text", self.unit(1)["detail"]["diff"])
        self.apply()
        self.assertEqual(self.real("x"), b"now a text\n")
        self.undo(1)
        self.assertEqual(self.real("x"), png(4, 4))
        self.ok("copy_file", source="x", path="notes.txt")
        self.apply()
        self.assertEqual(self.real("notes.txt"), png(4, 4))
        self.undo(2)
        self.assertEqual(self.real("notes.txt"), b"line one\nline two\n")

    def test_what_is_already_the_same_is_not_staged(self):
        self.put("a.png", png(4, 4))
        self.put("b.png", png(4, 4))
        self.assertIn("same content", self.ok("copy_file", source="a.png", path="b.png"))
        self.assertIn("already has exactly", self.ok("write_file", path="a.png", content=base64.b64encode(png(4, 4)).decode(), encoding="base64"))
        self.assertEqual(self.changes()["units"], [])

    def test_a_big_text_is_edited_in_place(self):
        rows = [b"row %07d,%s\n" % (i, b"x" * 40) for i in range(130000)]
        self.put("big.csv", b"".join(rows))
        self.ok("edit_file", path="big.csv", old_text="row 0070000,x", new_text="row 0070000,changed x")
        self.ok("edit_file", path="big.csv", old_text="row 0000003,", new_text="row three,")
        d = self.unit(1)["detail"]
        self.assertEqual((d["diff"].count("@@ line"), "@@ line 70001 @@\n-row 0070000,x" in d["diff"], "+row three," in d["diff"]), (2, True, True))
        for old, says in (("row 00", "appears"), ("nothing like it", "was not found")):
            text, err = self.tool("edit_file", path="big.csv", old_text=old, new_text="y")
            self.assertTrue(err and says in text, text)
        self.assertEqual(self.real("big.csv"), b"".join(rows))
        self.apply()
        rows[70000] = rows[70000].replace(b"0070000,", b"0070000,changed ")
        rows[3] = rows[3].replace(b"0000003", b"three")
        self.assertEqual(self.real("big.csv"), b"".join(rows))

    def test_a_change_by_someone_else_is_noticed(self):
        self.put("data.bin", b"\0" * 7 * bigfiles.MB)
        self.put("source.bin", b"\1" * 6 * bigfiles.MB)
        self.ok("copy_file", source="source.bin", path="data.bin")
        self.put("data.bin", b"\0" * 7 * bigfiles.MB + b"!")
        self.put("source.bin", b"\1" * 6 * bigfiles.MB + b"!")
        report = self.apply()
        self.assertEqual(report["applied"], [])
        self.assertIn("data.bin has been changed by someone else", report["problems"]["units"]["u1"]["message"])
        self.assertIn("source.bin has changed since the agent read it", report["problems"]["drift"][0]["message"])
        forced = self.api_call("/api/apply", {"ids": ["u1"], "accept": [d["key"] for d in report["problems"]["drift"]], "force": ["u1"]})
        self.assertEqual(forced["applied"], ["u1"], forced)
        self.assertEqual(self.real("data.bin"), b"\1" * 6 * bigfiles.MB)  # as it was when it was staged
        self.undo(1)
        self.assertEqual(self.real("data.bin"), b"\0" * 7 * bigfiles.MB + b"!")  # what the other person had made of it

    def test_bringing_in_a_file_the_agent_made(self):
        drop = os.path.join(self.info["dir"], "drop")
        made = os.path.join(drop, "chart.png")
        with open(made, "wb") as f:
            f.write(png(9, 9))
        self.ok("copy_file", source=made, path="charts/one.png")
        self.apply()
        self.assertEqual(self.real("charts/one.png"), png(9, 9))
        secret = os.path.join(self.tmp, "secret.txt")
        with open(secret, "w", encoding="utf-8") as f:
            f.write("private")
        tries = [secret, os.path.join(drop, "..", "state.json"), os.path.join(self.info["dir"], "state.json")]
        if os.name != "nt":
            os.symlink(secret, os.path.join(drop, "link.txt"))
            tries.append(os.path.join(drop, "link.txt"))
        for bad in tries:
            text, err = self.tool("copy_file", source=bad, path="stolen.txt")
            self.assertTrue(err, bad)
        self.assertIsNone(self.real("stolen.txt"))

    def test_mistakes_are_explained(self):
        self.put("a.png", png(4, 4))
        os.makedirs(os.path.join(self.ws, "folder"))
        for name, args, says in (("copy_file", {"source": "nope.png", "path": "b.png"}, "no such file"), ("copy_file", {"source": "a.png", "path": "a.png"}, "same file"),
                                 ("move_file", {"source": "folder", "path": "b"}, "is a directory"), ("copy_file", {"source": "a.png", "path": "folder"}, "is a directory"),
                                 ("write_file", {"path": "b.png", "content": "not base64!", "encoding": "base64"}, "isn't base64"),
                                 ("write_file", {"path": "b.png", "content": "x", "encoding": "latin-1"}, "encoding is base64"),
                                 ("edit_file", {"path": "a.png", "old_text": "PNG", "new_text": "x"}, "is not a text file"), ("copy_file", {"source": "a.png", "path": "../b.png"}, "outside the workspace")):
            text, err = self.tool(name, **args)
            self.assertTrue(err and says in text, (name, args, text))
        self.assertEqual(self.changes()["units"], [])


class ALowLimit(RehearseCase):
    def start(self, extra=()):
        super().start(["--max-file", "0.5"] + list(extra))

    def test_the_limit(self):
        with open(os.path.join(self.ws, "a.bin"), "wb") as f:
            f.write(b"\0" * 600000)
        text, err = self.tool("copy_file", source="a.bin", path="b.bin")
        self.assertTrue(err)
        self.assertIn("a.bin is 585.9 KB, and the limit is 512 KB (the user can raise it with --max-file)", text)


class ByPullRequest(GitHubFlow):
    def test_a_picture_through_a_pull_request(self):
        ws = os.path.join(self.tmp, "agent-run")
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, ws)
        s = Session(home=os.path.join(self.tmp, "home"), workspace=ws, start_review=False, watch_outside=False, log=lambda m: None)
        data = png(33, 22)
        s.call("write_file", {"path": "img/logo.png", "content": base64.b64encode(data).decode(), "encoding": "base64"})
        s.call("copy_file", {"source": "shop.db", "path": "backup.db"})
        ctx = github.Context(self.env(ws, "pull_request", {"pull_request": {"number": 7}}))
        self.assertEqual(github.publish(ctx), 0)
        body = self.fake.changeset_comment()["body"]
        self.assertIn("Now: PNG picture, 33 × 22", body)
        self.assertIn("Creates `backup.db`, a copy of `shop.db`", body)
        self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0, self.fake.comments[7][-1]["body"])
        raw = lambda p: subprocess.run(["git", "show", "feature:" + p], cwd=self.remote, capture_output=True).stdout  # noqa: E731
        self.assertEqual(raw("img/logo.png"), data)
        self.assertEqual(raw("backup.db"), raw("shop.db"))
        self.assertEqual(self.comment_event("alice", "/rehearse undo 1"), 0, self.fake.comments[7][-1]["body"])
        self.assertEqual(raw("img/logo.png"), b"")

    def test_too_big_for_github(self):
        ws = os.path.join(self.tmp, "agent-run")
        git(self.tmp, "clone", "-q", "-b", "feature", self.remote, ws)
        s = Session(home=os.path.join(self.tmp, "home"), workspace=ws, start_review=False, watch_outside=False, log=lambda m: None)
        s.call("copy_file", {"source": "shop.db", "path": "backup.db"})
        ctx = github.Context(self.env(ws, "pull_request", {"pull_request": {"number": 7}}))
        from unittest import mock
        with mock.patch.object(github, "GITHUB_MAX", 100):
            with self.assertRaises(github.Refusal):
                github.publish(ctx)
        self.assertEqual(self.fake.comments.get(7, []), [])


for name in [n for n in dir(GitHubFlow) if n.startswith("test_")]:
    if name not in ByPullRequest.__dict__:
        setattr(ByPullRequest, name, None)  # those run in test_github
del GitHubFlow

if __name__ == "__main__":
    unittest.main()
