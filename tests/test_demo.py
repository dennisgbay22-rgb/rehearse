"""The live demo on the website (docs/demo.html): it is made from these sources, and programs in it run in a second Python."""
import base64
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import zipfile

from helpers import ROOT

TOOLS = os.path.join(ROOT, "tools")
ZIP = re.compile(r'atob\(\\"([A-Za-z0-9+/=]+)\\"\)')


def fresh(code, given=None, **env):
    """Run it in a Python of its own, because the demo puts stand-ins in place of parts of Rehearse."""
    r = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], input=json.dumps(given), capture_output=True, text=True, encoding="utf-8", timeout=120,
                       env=dict(os.environ, PYTHONPATH=os.pathsep.join([ROOT, TOOLS, os.path.join(TOOLS, "demo_ai")]), PYTHONIOENCODING="utf-8", **env))
    if r.returncode:
        raise AssertionError(r.stderr[-3000:])
    return json.loads(r.stdout)


class ThePage(unittest.TestCase):
    def test_it_is_made_from_these_sources(self):
        """Whoever changes Rehearse or the demo runs tools/build_demo.py. (Compressed bytes differ from one zlib to the next, so what is inside is compared.)"""
        with open(os.path.join(ROOT, "docs", "demo.html"), encoding="utf-8") as f:
            there = f.read()
        made = fresh("import build_demo, json; print(json.dumps(build_demo.build()))")
        self.assertEqual(ZIP.sub("ZIP", there), ZIP.sub("ZIP", made), "run python tools/build_demo.py")

        def inside(html):
            with zipfile.ZipFile(io.BytesIO(base64.b64decode(ZIP.search(html).group(1)))) as z:
                return {n: z.read(n).decode("utf-8") for n in z.namelist()}
        self.assertEqual(inside(there), inside(made), "run python tools/build_demo.py")


class TheSecondPython(unittest.TestCase):
    """A browser has no shell. What stands there instead does what a shell would, or says that it can't."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rehearse-demo-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def go(self, command, files=None, folder="."):
        asked = {"key": "k", "command": command, "folder": folder, "at": os.path.join(self.tmp, "shop"),
                 "files": {n: base64.b64encode(t.encode("utf-8")).decode("ascii") for n, t in (files or {"a.py": "print('hello')\n", "in/b.txt": "b\n"}).items()}}
        shutil.rmtree(asked["at"], ignore_errors=True)
        came = fresh("import json, sys, second_python; print(second_python.run(sys.stdin.read()))", asked)
        self.output = base64.b64decode(came["output"]).decode("utf-8")
        self.files = {n.replace(os.sep, "/"): base64.b64decode(d).decode("utf-8", "replace") for n, d in came["files"].items() if "__pycache__" not in n}
        return came

    def test_programs(self):
        self.assertEqual((self.go("python3 a.py")["code"], self.output), (0, "hello\n"))
        self.assertEqual((self.go("python3 -c 'import a; raise SystemExit(3)'")["code"], self.output), (3, "hello\n"))
        self.assertEqual(self.go("python3 -c 'print(1/0)'")["code"], 1)
        self.assertTrue(self.output.startswith("Traceback (most recent call last):\n") and self.output.endswith("ZeroDivisionError: division by zero\n"), self.output)
        self.assertNotIn("second_python", self.output)
        self.assertEqual(self.go("python3 -m nothing_like_it")["code"], 1)
        self.assertEqual(self.output, "python3: No module named nothing_like_it\n")
        self.assertEqual(self.go("python3 gone.py")["code"], 2)
        came = self.go("python3 -c \"import os; open('new.txt', 'w').write('x'); os.unlink('in/b.txt')\"")
        self.assertEqual((came["code"], self.files, [n.replace(os.sep, "/") for n in came["gone"]]), (0, {"new.txt": "x"}, ["in/b.txt"]))

    def test_what_stands_between_commands(self):
        self.assertEqual((self.go("python3 a.py && python3 -c 'raise SystemExit(1)' || echo no; echo end")["code"], self.output), (0, "hello\nno\nend\n"))
        self.assertEqual((self.go("cd in && ls && cat b.txt 2>&1")["code"], self.output), (0, "b.txt\nb\n"))
        self.assertEqual((self.go("ls", folder="in")["code"], self.output), (0, "b.txt\n"))
        self.assertEqual((self.go("echo a\necho b")["code"], self.output), (0, "a\nb\n"))
        for command, code in (("npm test", 127), ("python3 a.py | tail -3", 2), ("python3 a.py > out.txt", 2), ("(ls)", 2)):
            with self.subTest(command):
                self.assertEqual(self.go(command)["code"], code)
                self.assertIn("This demo's computer is your browser.", self.output)
        self.assertEqual(self.go("echo 'not closed")["code"], 2)


class TheWholeWay(unittest.TestCase):
    """What the page does: ask Rehearse, let the program run elsewhere, and ask again."""

    SCRIPT = """
        import json, os, subprocess, sys, tempfile
        sys.platform = "emscripten"  # only now: Python's own parts have to go on as they are on this computer
        import live_world
        given = json.loads(sys.stdin.read())
        base = os.path.join(tempfile.mkdtemp(prefix="rehearse-demo-"), "you")
        demo = live_world.Demo(base, given["recorded"])
        ran = []
        def ask(path, body=None):
            came = []
            while True:
                r = demo.ask(path, body or {}, came)
                if "ok" in r:
                    return r["ok"]
                ran.append(dict({k: r["program"][k] for k in ("command", "folder", "testing")}, files=sorted(r["program"]["files"])))
                p = subprocess.run([sys.executable, "-c", "import sys, second_python; print(second_python.run(sys.stdin.read()))"], input=json.dumps(
                    dict(r["program"], at=tempfile.mkdtemp())), capture_output=True, text=True)
                came.append(json.loads(p.stdout))
        out = {}
        exec(given["do"])
        out["ran"] = ran
        print(json.dumps(out, default=str))
    """

    def do(self, what):
        with open(os.path.join(ROOT, "docs", "demo-data.json"), encoding="utf-8") as f:
            return fresh(self.SCRIPT, {"recorded": json.load(f), "do": textwrap.dedent(what)})

    def test_what_the_recorded_agent_did_is_there_at_once(self):
        out = self.do("""
            c = ask("/api/changes")
            out.update(waiting=[u["title"] for u in c["units"] if u["status"] == "staged"], runs=c["runs"], printed=ask("/api/run?n=1")["output"])
        """)
        self.assertEqual((len(out["waiting"]), out["waiting"][0]), (7, "Edit invoice.py"))
        self.assertEqual([(r["command"], r["code"], r["now"]) for r in out["runs"]], [("python3 -m unittest", 1, False), ("python3 -m unittest", 0, False), ("python3 -m unittest", 0, True)])
        self.assertIn("FAILED (failures=2)", out["printed"])
        self.assertEqual(out["ran"], [])  # its programs ran when it was recorded

    def test_without_the_repair_the_tests_say_no(self):
        out = self.do("""
            c = ask("/api/changes"); ids = [u["id"] for u in c["units"] if u["status"] == "staged"]; n = c["runs"][-1]["n"]
            out["no"] = ask("/api/apply", {"ids": ids[1:], "tests": [n]})
            out["still"] = [u["status"] for u in ask("/api/changes")["units"]].count("staged")
            out["yes"] = ask("/api/apply", {"ids": ids, "tests": [n]})
            out["invoice"] = open(demo.world.ws + "/invoice.py").read()
        """)
        self.assertEqual((out["no"]["applied"], out["still"]), ([], 7))
        self.assertIn("python3 -m unittest failed on exactly these changes (exit code 1)", out["no"]["problems"]["rules"])
        self.assertEqual((len(out["yes"]["applied"]), out["yes"]["not_applied"]), (7, []), out["yes"])
        self.assertIn("for x in lines) + SHIPPING", out["invoice"])
        self.assertEqual([(r["command"], r["testing"]["changes"]) for r in out["ran"]], [("python3 -m unittest", 6), ("python3 -m unittest", 7)])

    def test_a_live_agent_repairs_the_program(self):
        out = self.do("""
            call = lambda tool, **a: ask("/demo/call", {"tool": tool, "arguments": a})["said"]
            ask("/demo/fresh")
            out["said"] = [call("run_program", command="python3 -m unittest"),
                           call("edit_file", path="invoice.py", old_text='+ SHIPPING for x in lines)', new_text='for x in lines) + SHIPPING'),
                           call("run_program", command="python3 -m unittest"), call("run_program", command="npm test"),
                           call("run_program", command="python3 -c \\"open('made.txt', 'w').write('by a program')\\"")]
            c = ask("/api/changes"); out["waiting"] = [u["title"] for u in c["units"]]
        """)
        said = [x.split("\n")[0] for x in out["said"]]
        self.assertRegex(said[0], r"^`python3 -m unittest` failed \(exit code 1\) after ")
        self.assertRegex(said[2], r"^`python3 -m unittest` ended well \(exit code 0\) after ")
        self.assertIn("npm: not found", out["said"][3])
        self.assertIn("staged like changes of your own: #2 made.txt", out["said"][4])
        self.assertEqual(out["waiting"], ["Edit invoice.py", "Create made.txt"])
        self.assertIn("invoice.py", out["ran"][0]["files"])


if __name__ == "__main__":
    unittest.main()
