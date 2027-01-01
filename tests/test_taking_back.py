"""An agent takes back a step of its own, and the version of the rules on every receipt."""
import json
import os
import sys
import unittest

from helpers import ROOT, RehearseCase

sys.path.insert(0, ROOT)

from rehearse import rules  # noqa: E402
import test_github  # noqa: E402


class TakingBack(RehearseCase):
    def mail(self, to="alna@example.com", text="Your refund is on its way."):
        return self.ok("send_email", to=to, subject="Your refund", body=text)

    def test_an_email_to_a_wrong_address(self):
        self.mail()
        self.mail("alan@example.com")
        said = self.ok("rehearse_take_back", changes=[1], why="the address\nwas misspelt")
        self.assertIn("Taken back: #1. It won't happen, and the user sees your reason.", said)
        now = self.changes()
        self.assertEqual([u["n"] for u in now["units"]], [2])
        self.assertEqual(now["taken_back"], [{"n": 1, "title": "Email to alna@example.com: Your refund", "why": "the address was misspelt"}])
        self.assertEqual(self.apply()["applied"], ["u2"])
        self.assertEqual([m["to"] for m in self.smtp.messages], [["alan@example.com"]])
        with open(os.path.join(self.home, "sessions", now["session"], "receipt.txt"), encoding="utf-8") as f:
            self.assertRegex(f.read(), r"#1 +discarded Email to alna@example.com: Your refund  \(the agent took it back: the address was misspelt\)")

    def test_what_others_use_goes_only_with_them(self):
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "x"}))
        self.mail(text="Follow it: %s.url" % t)
        text, err = self.tool("rehearse_take_back", changes=[1], why="not needed")
        self.assertTrue(err)
        self.assertIn("#2 uses the result of what you want to take back. Take it back as well, or write it without it first.", text)
        self.assertEqual(len(self.changes()["units"]), 2)
        self.assertIn("Taken back: #1, #2. They won't happen", self.ok("rehearse_take_back", changes=[1, 2], why="not needed"))
        text, err = self.tool("send_email", to="ada@example.com", subject="x", body="%s.url" % t)
        self.assertTrue(err)
        self.assertIn("refers to change #1, which you took back", text)

    def test_a_file_and_the_database_are_as_they_were(self):
        self.ok("edit_file", path="notes.txt", old_text="line one", new_text="line 1")
        self.ok("sql", sql="UPDATE orders SET status = 'refunded' WHERE id = 1")
        self.assertIn("The database is as it really is again", self.ok("rehearse_take_back", changes=[1, 2], why="wrong order"))
        self.assertIn("line one", self.ok("read_file", path="notes.txt"))
        self.assertIn('"open"', self.ok("sql", sql="SELECT status FROM orders WHERE id = 1"))
        self.assertEqual(self.changes()["units"], [])
        self.ok("sql", sql="UPDATE orders SET status = 'refunded' WHERE id = 2")  # and it can go on from there
        self.assertEqual(self.apply()["applied"], ["u3"])
        self.assertEqual(self.real_rows("SELECT status FROM orders ORDER BY id"), [("open",), ("refunded",)])

    def test_what_it_can_t_take_back(self):
        self.mail()
        self.assertEqual(self.apply()["applied"], ["u1"])
        for changes, why, said in (([1], "x", "Change #1 can't be taken back: it has happened."), ([7], "x", "is a list of the numbers of changes"), ([], "x", "is a list of"),
                                   ("1", "x", "is a list of"), ([True], "x", "is a list of"), ([1], "  ", "say in `why` what was wrong")):
            text, err = self.tool("rehearse_take_back", changes=changes, why=why)
            self.assertTrue(err)
            self.assertIn(said, text)
        self.mail("ada@example.com")
        self.assertTrue(self.api_call("/api/apply", {"ids": ["u2"], "accept": [], "force": [], "wait": True})["later"])
        text, err = self.tool("rehearse_take_back", changes=[2], why="a typo")
        self.assertTrue(err)
        self.assertIn("The user has approved change #2 already, so only they can stop it now", text)
        self.ok("send_email", to="bob@example.com", subject="x", body="y")
        self.ok("rehearse_take_back", changes=[3], why="a typo")
        self.assertIn("Change #3 can't be taken back: it is gone already.", self.tool("rehearse_take_back", changes=[3], why="a typo")[0])


class WhichRules(RehearseCase):
    """The same settings always have the same version, and every receipt names it."""
    RULES = {"rules": [{"name": "No deleting", "on": "web", "do": "block", "when": "method == 'DELETE'"}]}

    def write(self, found):
        os.makedirs(self.home, exist_ok=True)
        with open(os.path.join(self.home, "rules.json"), "w", encoding="utf-8") as f:
            json.dump(found, f)

    def receipt(self):
        with open(os.path.join(self.home, "sessions", self.changes()["session"], "receipt.txt"), encoding="utf-8") as f:
            return f.read()

    def test_a_version_is_for_what_is_set_and_not_for_how_it_is_written(self):
        one = {"rules": [{"name": "x", "on": "web", "do": "ask", "$why": "a note"}], "wait": "10m", "_note": "ours"}
        self.assertEqual(rules.version_of(one), rules.version_of({"wait": "10m", "rules": [{"do": "ask", "on": "web", "name": "x"}]}))
        self.assertNotEqual(rules.version_of(one), rules.version_of(dict(one, wait="11m")))
        self.assertRegex(rules.version_of(one), r"^[a-z2-7]{4}-[a-z2-7]{4}-[a-z2-7]{4}$")
        self.assertIsNone(rules.version_of(None, {}))

    def test_it_is_on_the_receipt_and_on_the_page(self):
        self.ok("write_file", path="a.txt", content="a")
        self.apply()
        self.assertNotIn("rules", self.receipt())  # there were none
        self.write(self.RULES)
        first = rules.version_of(self.RULES)
        self.ok("write_file", path="b.txt", content="b")
        self.assertIsNone(self.unit(2)["rules_version"])
        self.apply([2])
        self.assertIn("Create b.txt", [x for x in self.receipt().splitlines() if x.endswith("[rules %s]" % first)][0])
        self.assertEqual((self.unit(1)["rules_version"], self.unit(2)["rules_version"]), (None, first))
        self.write(dict(self.RULES, wait="10m"))
        self.ok("write_file", path="c.txt", content="c")
        self.apply([3])
        self.assertIn("[rules %s]" % rules.version_of(dict(self.RULES, wait="10m")), self.receipt())
        self.assertEqual(self.unit(2)["rules_version"], first)  # what was in force then

    def test_a_file_can_be_checked_before_it_is_in_force(self):
        import subprocess
        at = os.path.join(self.tmp, "policy.json")

        def checked(found):
            with open(at, "w", encoding="utf-8") as f:
                f.write(found if isinstance(found, str) else json.dumps(found))
            r = subprocess.run([sys.executable, "-m", "rehearse", "rules", at], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
            return r.returncode, r.stdout.decode("utf-8", "replace")
        code, said = checked(dict(self.RULES, grants=[]))
        self.assertEqual(code, 0, said)
        self.assertIn("No deleting", said)
        self.assertIn("They are version %s," % rules.version_of(dict(self.RULES, grants=[])), said)
        for wrong in ("{", {"rules": [{"name": "x", "on": "web", "do": "allow"}]}, {"rulez": []}, []):
            self.assertEqual(checked(wrong)[0], 1, wrong)
        self.assertFalse(os.path.exists(os.path.join(self.home, "rules.json")))


class OnPullRequests(test_github.GitHubFlow):
    def test_both_are_in_the_comment(self):
        policy = {"rules": [{"name": "No deleting", "on": "web", "do": "block", "when": "method == 'DELETE'"}]}
        self.fake.files[("main", ".github/rehearse.json")] = json.dumps(policy)
        ws, s = self.work()
        s.call("send_email", {"to": "x@example.com", "subject": "A mistake #7", "body": "x"})
        s.call("rehearse_take_back", {"changes": [7], "why": "nobody asked for it, see @alice"})
        ctx = test_github.github.Context(self.env(ws, "pull_request", {"pull_request": {"number": 7}}, REHEARSE_SESSION=s.dir))
        self.assertEqual(test_github.github.publish(ctx), 0)
        body = self.fake.changeset_comment()["body"]
        self.assertIn("The agent took back:", body)
        self.assertIn("A mistake", body)
        self.assertEqual(self.comment_event("alice", "/rehearse apply 6"), 0)
        version = rules.version_of(policy)
        self.assertIn("The rules in `.github/rehearse.json` were version %s." % version, self.fake.changeset_comment()["body"])
        self.assertIn("[rules %s]" % version, self.branch_file(".rehearse/%s/receipt.txt" % s.state["session"]))


for name in [n for n in dir(test_github.GitHubFlow) if n.startswith("test_")]:
    setattr(OnPullRequests, name, None)  # those run in test_github

if __name__ == "__main__":
    unittest.main()
