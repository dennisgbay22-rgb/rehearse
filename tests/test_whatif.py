"""Branches an agent sets up before it knows a result, and trying them out with pretend results."""
import sys
import unittest

from helpers import ROOT, RehearseCase

sys.path.insert(0, ROOT)

from rehearse import whatif  # noqa: E402
from rehearse.conditions import ConditionError, evaluate, otherwise, parse  # noqa: E402
from test_github import GitHubFlow, seen  # noqa: E402

T = "rh-k3j7xq2a"
RESULT = {"total": 150, "status": "PAID", "tags": ["vip", "new"], "email": "ada@example.com", "id": "INV-7", "items": []}


def holds(condition, result=RESULT):
    def resolve(ref):
        field = ref.split(".", 1)[1] if "." in ref else "id"
        return field in result, result.get(field)
    return evaluate(condition.replace("X", T), resolve)[0]


class Conditions(unittest.TestCase):
    def test_helpers(self):
        for condition, want in (
                ("exists(X.total)", True), ("exists(X.nothing)", False), ("empty(X.items)", True), ("len(X.tags) == 2", True),
                ('lower(X.status) == "paid"', True), ('contains(X.tags, "vip") and not contains(X.tags, "old")', True),
                ('contains(X.email, "@")', True), ('ends(X.email, "@example.com")', True), ('starts(X, "INV")', True),
                ('matches(X, "INV-*")', True), ('matches(X, "inv-*")', False), ('starts(X.nothing, "N")', False),
                ('days_since("2001-01-01T00:00:00Z") > 9000 and exists(X)', True)):
            self.assertIs(holds(condition), want, condition)

    def test_only_the_helpers_run(self):
        for bad in ('open("x")', '__import__("os")', "X.total.real()", "exists()", "exists(X, 2)", "len(x=X)", "exists == X",
                    "exists(*X)", "(lambda: 1)() == X", '"".join(X)', "len(X)(1)", "exists(X).__class__"):
            with self.assertRaises(ConditionError, msg=bad):
                parse(bad.replace("X", T))
        for greedy in ('len("a" * 1000000000) > X.total', 'len("%1000000000d" % 5) > X.total', "len([1] * 1000000000) > X.total"):
            with self.assertRaises(ConditionError, msg=greedy):
                holds(greedy)

    def test_otherwise(self):
        cond = {3: "a", 4: "b"}.__getitem__
        self.assertEqual(otherwise("else #3", cond), ("not (a)", [3]))
        self.assertEqual(otherwise("Otherwise 3, #4 and X > 5", cond), ("not (a) and not (b) and (X > 5)", [3, 4]))
        self.assertEqual(otherwise("X > 5", cond), ("X > 5", []))

    def test_typed(self):
        self.assertEqual([whatif.typed(x) for x in ("50", "true", '"50"', "paid", "null", "1.5")], [50, True, "50", "paid", None, 1.5])


class Trying(RehearseCase):
    def stage(self):
        """A refund, then three branches on its amount, and a file that uses the first branch."""
        r = self.token(self.ok("http_request", method="POST", url=self.api.url + "/refunds", body={"order": 7}))
        mail = self.ok("send_email", to="ada@example.com", subject="Refund of %s.total" % r, body="Sent.", when="%s.total > 100" % r)
        self.assertIn("#2", mail)
        self.ok("send_email", to="bob@example.com", subject="Medium", body="x", when="else #2 and %s.total > 50" % r)
        self.ok("send_email", to="cy@example.com", subject="Small", body="x", when="else #2, #3")
        self.ok("write_file", path="log.txt", content="refund %s.id\n" % r)
        return r

    def would(self, assume):
        return {o["n"]: o["would"] for o in self.api_call("/api/whatif", {"assume": assume})["outcome"]}

    def test_exactly_one_branch(self):
        r = self.stage()
        self.assertEqual(self.unit(3)["detail"]["when"], "not (%s.total > 100) and (%s.total > 50)" % (r, r))
        for total, goes in ((150, 2), (100, 3), (51, 3), (50, 4), (-1, 4)):
            got = self.would({"1": {"total": total, "id": 9}})
            self.assertEqual([n for n in (2, 3, 4) if got[n] == "happen"], [goes], total)
        self.assertEqual(self.would({}), {1: "happen", 2: "depends", 3: "depends", 4: "depends", 5: "happen"})
        self.assertEqual(self.api.writes(), [])

    def test_what_would_be_sent(self):
        self.stage()
        out = {o["n"]: o for o in self.api_call("/api/whatif", {"assume": {"1": {"total": 150}}})["outcome"]}
        self.assertEqual(out[2]["sent"]["subject"], "Refund of 150")
        self.assertEqual(out[2]["why"], "#1's total is 150, so its condition holds")
        self.assertEqual(out[3]["why"], "#1's total is 150, so its condition doesn't hold")
        self.assertEqual(out[5]["unknown"], ["#1's id"])
        text = self.ok("rehearse_status", assume={"1": {"total": 60, "id": 4}})
        self.assertIn("#3 Email to bob@example.com: Medium: would happen (#1's total is 60, so its condition holds).", text)
        self.assertIn("nothing happened", text)
        self.assertIn('{"1": {"total": 50}}', self.tool("rehearse_status", assume={"9": {"a": 1}})[0])

    def test_a_failure_stops_the_rest_and_a_skip_spreads(self):
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/a", body={}, accept_status=[404]))
        x = self.token(self.ok("http_request", method="POST", url=self.api.url + "/b", body={}, when="%s._status == 404" % t))
        self.ok("write_file", path="b.txt", content="%s\n" % x)
        self.assertEqual(self.would({"1": {"_status": 404}}), {1: "happen", 2: "happen", 3: "happen"})
        self.assertEqual(self.would({"1": {"_status": 201}}), {1: "happen", 2: "skip", 3: "skip"})
        self.assertEqual(self.would({"1": {"_status": 500}}), {1: "fail", 2: "stop", 3: "stop"})

    def test_an_answer_another_tool_would_refuse(self):
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={}))
        self.ok("add_comment", number=t + ".number", text="On its way")
        out = {o["n"]: o for o in self.api_call("/api/whatif", {"assume": {"1": {"number": "seven"}}})["outcome"]}
        self.assertEqual(out[2]["would"], "fail", out)
        self.assertIn("must be integer", out[2]["why"])

    def test_which_fields_to_ask_about(self):
        r = self.stage()
        fields = self.changes()["whatif"]["u1"]
        self.assertEqual([(f["field"], f["by"], f["decides"]) for f in fields],
                         [("total", [2, 3, 4], True), ("id", [5], False)], r)

    def test_else_needs_a_branch_to_be_the_other_side_of(self):
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={})
        for when, says in (("else #1", "change #1 has no condition"), ("else #9", "there is no change #9")):
            text, err = self.tool("send_email", to="a@example.com", subject="x", body="x", when=when)
            self.assertTrue(err)
            self.assertIn(says, text)

    def test_the_real_thing_agrees(self):
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "a"}))
        self.ok("send_email", to="a@example.com", subject="big", body="x", when="%s.id > 9000" % t)
        self.ok("send_email", to="b@example.com", subject="small", body="x", when="else #2")
        self.assertEqual(self.would({"1": {"id": 500}}), {1: "happen", 2: "skip", 3: "happen"})
        self.apply()
        self.assertEqual([u["status"] for u in self.changes()["units"]], ["applied", "skipped", "applied"])


class ByComment(GitHubFlow):
    def test_what_if_on_a_pull_request(self):
        self.publish()
        said = lambda: seen(self.fake.comments[7][-1]["body"])  # noqa: E731
        self.assertEqual(self.comment_event("alice", "/rehearse what if"), 1)
        self.assertIn("Results that later changes use: #1:", said())
        self.assertEqual(self.comment_event("alice", "/rehearse what if 1.id=77 1.url=\u201chttp://x.test/a b\u201d"), 0, said())
        self.assertIn("nothing was sent", said())
        self.assertIn("#1 ", said())
        self.assertEqual(self.api.tickets, {})
        self.assertEqual(self.comment_event("alice", "/rehearse what if nonsense"), 1)
        self.assertEqual(self.comment_event("mallory", "/rehearse whatif 1.id=77"), 1)


for name in [n for n in dir(GitHubFlow) if n.startswith("test_")]:
    if name not in ByComment.__dict__:
        setattr(ByComment, name, None)  # those run in test_github
del GitHubFlow

if __name__ == "__main__":
    unittest.main()
