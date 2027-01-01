"""Another wall in the place of Rehearse's own: what it is asked for, what it may answer, and that what programs change waits all the same.

The wall here is other_wall.py, which plays a wall's part on every system. So these tests run on Windows too, where Rehearse has no wall of its own.
"""
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest

from helpers import ROOT, RehearseCase
from rehearse import walls
from rehearse.wall import NoWall

sys.path.insert(0, ROOT)
OTHER = os.path.join(ROOT, "tests", "other_wall.py")
PYTHON = sys.executable


def command(how):
    """What a person writes to name the other wall."""
    words = [PYTHON, OTHER, how]
    return " ".join('"%s"' % w for w in words) if os.name == "nt" else " ".join(shlex.quote(w) for w in words)


def py(code):
    """A program for both kinds of shell."""
    return subprocess.list2cmdline([PYTHON, "-c", code]) if os.name == "nt" else "%s -c %s" % (shlex.quote(PYTHON), shlex.quote(code))


class WhoItIs(unittest.TestCase):
    def problem(self, how):
        return walls.chosen(command(how)).problem()

    def test_our_own_unless_another_one_is_named(self):
        self.assertIsInstance(walls.chosen(None), walls.Own)
        self.assertIsInstance(walls.chosen("  "), walls.Own)
        self.assertIsNone(walls.chosen("").name)
        self.assertEqual(walls.chosen("some-wall --strict").command, ["some-wall", "--strict"])

    def test_it_says_who_it_is(self):
        w = walls.chosen(command("copies"))
        self.assertEqual((w.problem(), w.name, w.same_place, w.there()), (None, "The other wall", False, True))

    def test_one_that_cannot_be_used(self):
        self.assertIn("isn't installed here", walls.chosen("no-such-wall --x").problem())
        self.assertIn("isn't a wall that Rehearse can use", self.problem("silent"))
        self.assertIn("It said: hello", self.problem("silent"))
        self.assertIn("speaks version 2 of the contract", self.problem("new"))
        self.assertEqual(self.problem("old kernel"), "it needs a newer kernel.")
        with self.assertRaises(NoWall):
            walls.chosen(command("old kernel")).do({})

    def test_it_gets_no_key(self):
        os.environ.update(REHEARSE_LICENSE_KEY="RH-1", STRIPE_KEY_FOR_THIS_TEST="sk_1")
        try:
            env = walls.environment(["STRIPE_KEY_FOR_THIS_TEST"])
            job = walls.chosen(command("copies")).job(["x"], "a", "b", "c")["environment"]
        finally:
            del os.environ["REHEARSE_LICENSE_KEY"], os.environ["STRIPE_KEY_FOR_THIS_TEST"]
        self.assertFalse({"REHEARSE_LICENSE_KEY", "STRIPE_KEY_FOR_THIS_TEST"} & (set(env) | set(job)))
        self.assertIn("PATH", {k.upper() for k in job})


class Another(RehearseCase):
    """Rehearse with another wall, as an agent uses it."""

    how = "copies"

    def more_env(self):
        return {"REHEARSE_WALL": command(self.how)}

    def real(self, path):
        try:
            with open(os.path.join(self.ws, path), encoding="utf-8") as f:
                return f.read()
        except OSError:
            return None

    def runs(self):
        return self.changes()["runs"]


class Copies(Another):
    def test_what_a_program_changes_waits(self):
        text = self.ok("run_program", command=py("open('made.txt','w').write('new\\n'); print('done', open('notes.txt').read()[:8])"))
        self.assertIn("ended well (exit code 0)", text)
        self.assertIn("done line one", text)
        self.assertIn("It changed a file, staged like changes of your own: #1 made.txt", text)
        self.assertIsNone(self.real("made.txt"))
        self.assertEqual([(r["wall"], r["said"], r["refused"]) for r in self.runs()], [("The other wall", [], None)])
        self.ok("edit_file", path="notes.txt", old_text="line one", new_text="LINE ONE")  # and the next one sees all of it
        text = self.ok("run_program", command=py("import os; print(open('notes.txt').read()[:8], os.path.exists('made.txt')); os.unlink('made.txt')"))
        self.assertIn("LINE ONE True", text)
        self.apply()
        self.assertEqual((self.real("notes.txt"), self.real("made.txt")), ("LINE ONE\nline two\n", None))

    def test_how_it_ended(self):
        self.assertIn("failed (exit code 7)", self.ok("run_program", command=py("import sys; sys.exit(7)")))
        text = self.ok("run_program", command=py("import time; print('begun', flush=True); time.sleep(60)"), seconds=3)
        self.assertIn("was ended after", text)
        self.assertIn("because its time was up", text)
        self.assertIn("begun", text)

    def test_it_is_remembered_for_later(self):
        self.ok("write_file", path="a.txt", content="a\n")
        del self.env["REHEARSE_WALL"]
        with open(os.path.join(self.info["dir"], "state.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["wall"], command("copies"))

    def test_the_way_to_a_website_leads_through_its_door(self):
        self.stop()
        self.start(["--website", "registry.example.com"])
        code = "import os,urllib.request as u\ntry: u.urlopen('https://elsewhere.example.org/')\nexcept Exception as e: print(os.environ['HTTPS_PROXY'], e)"
        text = self.ok("run_program", command=py("exec(%r)" % code))
        self.assertIn("http://127.0.0.1:", text)
        self.assertIn("403", text)
        self.assertIn("It wanted to reach elsewhere.example.org, which it may not", text)


class Forks(Another):
    """A wall that runs the program twice, compares, and draws one."""

    how = "forks"

    def test_one_of_them_counts_and_waits(self):
        text = self.ok("run_program", command=py("open('made.txt','w').write('the same in both\\n')"))
        self.assertIn("staged like changes of your own: #1 made.txt", text)
        self.assertNotIn("fork", text)  # what the wall is doing isn't the agent's business
        self.assertEqual(self.runs()[0]["said"], ["It ran in two forks, and nothing was flagged. One of them was drawn."])
        self.assertIsNone(self.real("made.txt"))
        self.apply()
        self.assertEqual(self.real("made.txt"), "the same in both\n")

    def test_nothing_is_kept_of_what_it_flags(self):
        text = self.ok("run_program", command=py("import os; open('made.txt','w').write(str(os.getpid())); open('notes.txt','w').write('x')"))
        self.assertIn("Nothing that it changed is kept.", text)
        self.assertNotIn("differently", text)  # only the person hears why
        self.assertNotIn("staged like changes", text)
        self.assertEqual((self.changes()["units"], self.runs()[0]["refused"]), ([], "The two forks came out differently, so one of them was up to something."))
        text = self.ok("run_program", command=py("import os; print(sorted(os.listdir('.')), open('notes.txt').read()[:8])"))
        self.assertIn("['notes.txt', 'shop.db'] line one", text)  # the next program finds nothing of it


class WithTests(Another):
    """Tests that have to pass before anything happens run behind the other wall too."""

    how = "forks"

    def start(self, extra=()):
        super().start(["--tests", py("import os; open('left.txt','w').write(str(os.getpid()) if os.path.exists('odd.txt') else 'x'); assert not os.path.exists('bad.txt')")])

    def test_they_decide(self):
        self.ok("write_file", path="a.txt", content="a\n")
        self.assertIsNone(self.apply()["problems"])
        self.assertEqual((self.real("a.txt"), self.real("left.txt")), ("a\n", None))
        self.ok("write_file", path="bad.txt", content="b\n")
        self.assertIn("failed on exactly these changes", self.apply()["problems"]["rules"])
        self.api_call("/api/discard", {"ids": [u["id"] for u in self.changes()["units"] if u["status"] == "staged"]})
        self.ok("write_file", path="odd.txt", content="c\n")
        self.assertIn("The other wall didn't let", self.apply()["problems"]["rules"])
        self.assertEqual((self.real("bad.txt"), self.real("odd.txt")), (None, None))


class NoAnswer(Another):
    how = "no answer"

    def test_nothing_is_kept_without_its_answer(self):
        text, err = self.tool("run_program", command=py("open('made.txt','w').write('x')"))
        self.assertTrue(err)
        self.assertIn("ended without saying how the program went, so nothing of it is kept. It printed: something went wrong", text)
        self.assertEqual((self.changes()["units"], self.runs()), ([], []))


class CannotNow(Another):
    how = "can't"

    def test_it_says_why(self):
        text, err = self.tool("run_program", command=py("print(1)"))
        self.assertTrue(err and "The other wall didn't run it: this computer is too busy" in text, text)


class NotHere(Another):
    how = "old kernel"

    def test_nothing_runs_and_everything_else_goes_on(self):
        text, err = self.tool("run_program", command=py("print(1)"))
        self.assertTrue(err)
        self.assertIn("Nothing was run. it needs a newer kernel. Tell the user", text)
        self.ok("write_file", path="a.txt", content="a\n")


class Stopped(unittest.TestCase):
    def test_it_ends_with_everything_it_holds(self):
        """Whoever stops a program stops the wall with it, and nothing of that run may be kept."""
        w, stop = walls.chosen(command("slow")), threading.Event()
        threading.Timer(1.5, stop.set).start()
        at = tempfile.mkdtemp(prefix="rehearse-test-")
        try:
            ran = w.run("anything", at, at, at, seconds=300, stop=stop)
        finally:
            os.rmdir(at)
        self.assertTrue(ran.stopped and ran.refused_why, vars(ran))
        self.assertLess(ran.seconds, 20)


if __name__ == "__main__":
    unittest.main()
