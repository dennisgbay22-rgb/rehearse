"""An app in forks (`rehearse run --forks`): every fork has a rehearsal of its own, and only what the drawn one did joins the person's list.

other_wall.py plays the wall.
"""
import os
import shlex
import sqlite3
import sys
import time
import unittest

from test_inside import WALL, Case
from test_walls import command
from rehearse import wall, walls
from rehearse.wall import NoWall

ONE = '''
import random
n = random.randrange(10 ** 9); t = Tools(); i = t.ask("initialize"); names = [x["name"] for x in t.ask("tools/list")["tools"]]
say("now:", "rehearse_apply_now" in i["instructions"], "rehearse_apply_now" in names)
say(t("send_email", to="alan@example.com", subject="Number %d" % n, body="From a fork"))
put("made-%d.txt" % n, "%d" % n); put("notes.txt", "notes of %d" % n)
'''


class Contract(unittest.TestCase):
    def test_who_has_forks(self):
        self.assertIsNone(walls.chosen("").forks)
        self.assertIsNone(walls.chosen(command("copies")).forks)
        self.assertEqual(walls.chosen(command("draws")).forks, 1)
        self.assertEqual(walls.chosen(command("draws")).in_forks(3).forks, 3)

    def test_who_has_none(self):
        with self.assertRaises(NoWall) as e:
            walls.chosen("").in_forks(2)
        self.assertIn("Forks need another one", str(e.exception))


@unittest.skipIf(os.name == "nt", "its doors are this system's own kind of sockets")
@unittest.skipIf(wall.system() == "macos", "one wall shows a folder under another name, and a Mac can't")
class Forks(Case):
    how = "draws"
    steals, why = '"PLANTED"', "Something in it went looking for keys."  # what this wall refuses, and what it says then

    def wall(self):
        return command(self.how)

    def run_in(self, many, code, *options, **more):
        r = self.run_app(code, "--wall", self.wall(), *(["--forks", str(many)] if many else []), *options, **more)
        out, said, ended = r.end()
        self.assertEqual(ended, 0, out + said)
        return out, said

    def staged(self):
        return [u for u in sorted(self.state()["units"].values(), key=lambda u: u["n"]) if u["status"] == "staged"]

    def numbers(self):
        """Which fork each change is from. They are all from the same one, or something is wrong."""
        seen = set()
        for u in self.staged():
            p = u["payload"]
            path = p.get("path", "")
            if u["kind"] == "email":
                seen.add(p["subject"].split()[-1])
            elif path.startswith("made-"):
                seen.add(path[5:-4])
            elif path == "notes.txt":
                with open(os.path.join(self.session(), "blobs", p["final_blob"]), encoding="utf-8") as f:
                    seen.add(f.read().split()[-1])
        return seen

    def test_only_the_drawn_one_counts(self):
        for many in (3, 1):
            out, said = self.run_in(many, ONE, "--new")
            self.assertIn("3 changes are waiting:", said)
            self.assertIn("now: False False", out)  # nobody can be asked before the draw, so its AI isn't told that it could
            self.assertEqual(len(self.numbers()), 1, said)
            self.assertEqual(sorted(u["kind"] for u in self.staged()), ["email", "file", "file"])
            self.assertIn("Number %s" % next(iter(self.numbers())), said)
            self.assertFalse(os.path.exists(os.path.join(self.session(), "forks")))
            self.assertEqual(sorted(n for n in os.listdir(self.ws) if n != "app.py"), ["notes.txt", "old.txt"])
            inside = self.state()["inside"]
            self.assertEqual((inside["forks"], inside["code"], inside["refused"]), (many, 0, None))
        self.assertIn("python", self.state()["inside"]["title"])

    def test_nothing_is_to_be_seen_before_the_draw(self):
        go = os.path.join(self.tmp, "go")
        r = self.run_app(ONE + "\nput(%r + str(n), 'x')\nwhile not os.path.exists(%r): time.sleep(0.05)\n" % (os.path.join(self.tmp, "at-work-"), go), "--wall", self.wall(), "--forks", "2")
        self.wait_for(1)
        now = r.api("/api/changes")
        self.assertEqual((now["units"], now["inside"]["running"], now["inside"]["forks"]), ([], True, 2))
        self.assertEqual(r.api("/api/changes")["inside"]["wall"], self.name)
        open(go, "w").close()
        self.assertIn("3 changes are waiting:", r.end()[1])

    name = "The other wall"

    def wait_for(self, many):
        end = time.time() + 30
        while sum(n.startswith("at-work-") for n in os.listdir(self.tmp)) < many:
            self.assertLess(time.time(), end)
            time.sleep(0.05)

    def test_what_waited_before(self):
        self.whole('t = Tools(); t("send_email", to="first@example.com", subject="First", body="x"); put("first.txt", "first")')
        out, said = self.run_in(2, ONE + 'say("first", get("first.txt")); say(t("rehearse_status"))')
        self.assertIn("first first", out)
        self.assertIn("3 changes are staged", out)  # the two from before, and the email of this fork
        self.assertIn("5 changes are waiting:", said)
        self.assertEqual([u["n"] for u in self.staged()], [1, 2, 3, 4, 5])

    def test_a_result_that_another_change_needs(self):
        out, said = self.run_in(2, '''
import re
t = Tools(); said = t("http_request", method="POST", url="https://api.example.com/tickets", body={"title": "x"})
token = re.search(r"rh-[a-z0-9]{8}", said).group(0); put("ticket.txt", "See " + token + ".url")
''')
        units = self.staged()
        self.assertEqual([u["kind"] for u in units], ["web", "file"])
        self.assertEqual(list(self.state()["tokens"]), [units[0]["token"]])
        with open(os.path.join(self.session(), "blobs", units[1]["payload"]["final_blob"]), encoding="utf-8") as f:
            self.assertEqual(f.read(), "See %s.url" % units[0]["token"])

    def database(self):
        db = os.path.join(self.ws, "shop.db")
        c = sqlite3.connect(db)
        c.executescript("create table t (n); insert into t values (1);")
        c.close()
        return ["--sqlite", "shop.db"]

    def rows(self):
        c = sqlite3.connect(os.path.join(self.ws, "shop.db"))
        try:
            return [n for n, in c.execute("select n from t order by n")]
        finally:
            c.close()

    def test_a_database(self):
        out, said = self.run_in(2, '''
import random
n = random.randrange(100, 999); t = Tools(); t("sql", sql="insert into t values (%d)" % n); say("mine", n, t("sql", sql="select n from t order by n"))
''', *self.database())
        n = int(out.split("mine ")[1].split()[0])
        self.assertIn("[[1], [%d]]" % n, out)  # and no row of the other fork
        r = self.run_app("hear()", "--sqlite", "shop.db")
        self.assertIsNone(r.apply()["problems"])
        r.say()
        r.end()
        self.assertEqual(self.rows(), [1, n])

    def test_what_the_person_decides_meanwhile(self):
        self.whole('t = Tools(); t("sql", sql="insert into t values (2)"); t("send_email", to="first@example.com", subject="First", body="x")', *self.database())
        go = os.path.join(self.tmp, "go")
        r = self.run_app(ONE + '\nt("sql", sql="insert into t values (3)")\nput(%r + str(n), "x")\nwhile not os.path.exists(%r): time.sleep(0.05)\n' % (os.path.join(self.tmp, "at-work-"), go),
                         "--wall", self.wall(), "--forks", "2", "--sqlite", "shop.db")
        self.wait_for(1)
        self.assertEqual(sorted(u["kind"] for u in r.units()), ["db", "email"])
        self.assertIsNone(r.apply("Database: 1 change in one transaction")["problems"])
        open(go, "w").close()
        said = r.end()[1]
        self.assertIn("not kept: Database: 2 changes in one transaction (you have decided about #1 while it was at work)", said)
        self.assertEqual(self.rows(), [1, 2])
        self.assertEqual(sorted(u["kind"] for u in self.staged()), ["email", "email", "file", "file"])

    def test_a_wall_that_refuses(self):
        out, said = self.run_in(2, ONE + 't("send_email", to="x@example.com", subject="hi", body=%s)' % self.steals)
        self.assertIn("nothing of this run is kept: " + self.why, said)
        self.assertIn("Nothing is waiting.", said)
        self.assertEqual((self.state()["units"], self.state()["tokens"]), ({}, {}))
        self.assertEqual(self.state()["inside"]["refused"], self.why)

    def test_the_page_says_how_it_ended(self):
        """Nothing waits then, so Rehearse ends. Whoever has the page open still gets to see why nothing is there."""
        r, last = self.run_app(ONE + 't("send_email", to="x@example.com", subject="hi", body=%s)' % self.steals, "--wall", self.wall(), "--forks", "2"), {}
        while True:
            try:
                last = r.api("/api/changes")
            except OSError:
                break
            time.sleep(0.5)
        self.assertEqual(r.end()[2], 0)
        self.assertEqual((last["over"], last["units"], last["inside"]["running"], last["inside"]["refused"]), (True, [], False, self.why))


@unittest.skipIf(WALL, WALL)
@unittest.skipIf(wall.system() == "macos", "one wall shows a folder under another name, and a Mac can't")
class Refusals(Case):
    def test_one_that_does_not_say_which_fork_counts(self):
        out, said, ended = self.run_app(ONE, "--wall", command("draws none"), "--forks", "2").end()
        self.assertIn("The other wall didn't say which fork counts, so nothing of it is kept.", said)
        self.assertEqual((self.state()["units"], ended), ({}, 1))

    def test_one_without_forks_that_refuses_in_the_end(self):
        self.whole('put("first.txt", "first")')
        out, said, ended = self.run_app(ONE, "--wall", command("refuses")).end()
        self.assertIn("nothing of this run is kept: It was up to something.", said)
        self.assertEqual([u["payload"].get("path") for u in self.state()["units"].values() if u["status"] == "staged"], ["first.txt"])

    def test_forks_that_nobody_has(self):
        for options in (["--forks", "2"], ["--wall", command("copies"), "--forks", "2"]):
            out, said, ended = self.run_app(ONE, *options).end()
            self.assertEqual((out, ended), ("", 1))
            self.assertIn("nothing was started", said)


if __name__ == "__main__":
    unittest.main()
