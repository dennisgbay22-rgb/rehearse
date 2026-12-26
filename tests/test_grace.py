"""Time to change your mind: what can't be taken back waits after the approval, and a person can still stop it."""
import json
import os
import signal
import subprocess
import sys
import time
import unittest

from helpers import RehearseCase, ROOT
from rehearse import events, grace, rules
from rehearse.session import Session


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


class Waiting(RehearseCase):
    plan, wait = "team", "3s"

    def start(self, extra=()):
        super().start((["--wait", self.wait] if self.wait else []) + list(extra))

    def three_changes(self):
        self.ok("write_file", path="a.txt", content="x\n")
        self.ok("send_email", to="alan@example.com", subject="Your refund", body="It's on its way.")
        self.ok("sql", sql="UPDATE orders SET status = 'refunded' WHERE id = 1")

    def in_file(self, name):
        try:
            with open(os.path.join(self.ws, name), encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            return None

    def receipt(self):
        with open(os.path.join(self.home, "sessions", self.changes()["session"], "receipt.txt"), encoding="utf-8") as f:
            return f.read()

    def until(self, true, seconds=12):
        end = time.time() + seconds
        while time.time() < end:
            if true():
                return True
            time.sleep(0.1)
        return False

    def statuses(self):
        return {u["n"]: u["status"] for u in self.changes()["units"]}


class ThePromise(Waiting):
    def test_what_can_be_undone_happens_at_once_and_the_rest_waits(self):
        self.three_changes()
        before = time.time()
        r = self.apply()
        self.assertEqual((r["problems"], r["applied"], r["later"]["ids"], r["not_applied"]), (None, ["u1"], ["u2", "u3"], []))
        self.assertEqual((self.in_file("a.txt"), self.smtp.messages, self.real_rows("SELECT status FROM orders WHERE id = 1")), ("x\n", [], [("open",)]))
        d = self.changes()
        self.assertEqual([(g["ids"], g["fixed"], g["now"]) for g in d["graces"]], [(["u2", "u3"], False, False)])
        self.assertAlmostEqual(d["graces"][0]["until"], before + 3, delta=1)
        self.assertTrue(self.until(lambda: self.statuses() == {1: "applied", 2: "applied", 3: "applied"}))
        self.assertGreaterEqual(time.time() - before, 2.9)
        self.assertEqual(([m["to"] for m in self.smtp.messages], self.real_rows("SELECT status FROM orders WHERE id = 1")), ([["alan@example.com"]], [("refunded",)]))
        d = self.changes()
        self.assertEqual((d["graces"], d["graced"]["why"], d["graced"]["changes"], d["graced"]["report"]["problems"]), ([], "done", [2, 3], None))
        said = self.receipt()
        self.assertRegex(said, r"#2   approved  Email to alan@example.com: Your refund  \(waits until \d\d:\d\d, in case somebody changes their mind\)")
        self.assertRegex(said, r"#2   applied   Email to alan")
        time.sleep(1)
        self.assertEqual(len(self.smtp.messages), 1)

    def test_a_person_can_stop_it(self):
        self.three_changes()
        self.apply()
        self.assertEqual(self.api_call("/api/stop", {}), {"stopped": ["u2", "u3"]})
        self.assertEqual((self.changes()["graces"], self.statuses()), ([], {1: "applied", 2: "staged", 3: "staged"}))
        time.sleep(3.6)
        self.assertEqual((self.smtp.messages, self.real_rows("SELECT status FROM orders WHERE id = 1")), ([], [("open",)]))
        self.assertIn("changed their mind", self.receipt())
        self.assertEqual(self.api_call("/api/stop", {}), {"stopped": []})  # there is nothing left to stop
        self.assertEqual(self.apply([2])["later"]["ids"], ["u2"])  # approved again after all
        self.assertTrue(self.until(lambda: self.smtp.messages))
        self.assertEqual(self.statuses(), {1: "applied", 2: "applied", 3: "staged"})

    def test_or_only_one_of_them_with_whatever_uses_it(self):
        ref = self.token(self.ok("http_request", method="POST", url=self.api.url + "/unheard", body={"x": 1}))
        self.ok("send_email", to="a@example.com", subject="It's " + ref + ".id", body="x")
        self.ok("write_file", path="note.txt", content="see " + ref + ".id\n")  # a file can be put back, but this one needs the result
        self.ok("send_email", to="b@example.com", subject="Another", body="x")
        self.assertEqual(self.apply()["later"]["ids"], ["u1", "u2", "u3", "u4"])
        self.assertEqual(self.api_call("/api/stop", {"ids": ["u1"]}), {"stopped": ["u1", "u2", "u3"]})
        self.assertTrue(self.until(lambda: self.smtp.messages))
        self.assertEqual(([m["to"] for m in self.smtp.messages], self.api.writes(), self.in_file("note.txt")), ([["b@example.com"]], [], None))
        self.assertEqual(self.statuses(), {1: "staged", 2: "staged", 3: "staged", 4: "applied"})

    def test_what_rehearse_knows_how_to_undo_does_not_wait(self):
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "a"}, undo="DELETE /tickets/{id}")
        self.ok("http_request", method="POST", url=self.api.url + "/payouts", body={"amount": 5})
        r = self.apply()
        self.assertEqual((r["applied"], r["later"]["ids"]), (["u1"], ["u2"]))

    def test_nobody_has_to_wait(self):
        self.three_changes()
        self.apply()
        r = self.api_call("/api/hurry", {})
        while r.get("working"):
            r = self.api_call("/api/working?id=" + r["working"])
        self.assertEqual((r["applied"], r["problems"], len(self.smtp.messages)), (["u2", "u3"], None, 1))
        self.assertIn("didn't want to wait any longer", self.receipt())

    def test_unticking_the_box_is_enough_when_it_is_only_a_setting(self):
        self.three_changes()
        self.assertEqual(self.changes()["wait"], {"seconds": 3, "on": True, "fixed": False, "offer": None})
        r = self.api_call("/api/apply", {"ids": ["u1", "u2", "u3"], "wait": False})
        self.assertEqual((r["applied"], r.get("later"), len(self.smtp.messages)), (["u1", "u2", "u3"], None, 1))


class WhatCanComeBetween(Waiting):
    def test_everything_is_checked_once_more_when_the_time_is_up(self):
        write(os.path.join(self.ws, "price.txt"), "30\n")
        self.ok("read_file", path="price.txt")
        self.ok("send_email", to="alan@example.com", subject="Your refund", body="30 it is")
        self.assertEqual(self.apply()["later"]["ids"], ["u1"])
        write(os.path.join(self.ws, "price.txt"), "25\n")
        self.assertTrue(self.until(lambda: self.changes()["graced"]))
        d = self.changes()
        self.assertEqual((self.smtp.messages, d["graces"], d["graced"]["why"], len(d["graced"]["report"]["problems"]["drift"])), ([], [], "done", 1))
        self.assertEqual(self.statuses(), {1: "staged"})
        keys = [x["key"] for x in d["graced"]["report"]["problems"]["drift"]]
        self.assertEqual(self.apply(accept=keys)["later"]["ids"], ["u1"])  # what the person has accepted stays accepted
        self.assertTrue(self.until(lambda: self.smtp.messages))

    def test_an_approval_is_for_what_the_person_saw(self):
        self.ok("sql", sql="UPDATE orders SET status = 'refunded' WHERE id = 1")
        self.ok("send_email", to="alan@example.com", subject="x", body="x")
        self.assertEqual(self.apply()["later"]["ids"], ["u1", "u2"])
        self.ok("sql", sql="DELETE FROM orders")  # it would go in the same transaction
        d = self.changes()
        self.assertEqual(([g["ids"] for g in d["graces"]], d["graced"]["why"], d["graced"]["changes"]), ([["u2"]], "edited", [1]))
        self.assertTrue(self.until(lambda: self.smtp.messages))
        self.assertEqual((self.statuses(), len(self.real_rows("SELECT id FROM orders"))), ({1: "staged", 2: "applied"}, 2))

    def test_what_is_discarded_does_not_happen(self):
        self.three_changes()
        self.apply()
        self.api_call("/api/discard", {"ids": ["u2"]})
        self.assertEqual([g["ids"] for g in self.changes()["graces"]], [["u3"]])
        self.assertTrue(self.until(lambda: self.statuses() == {1: "applied", 3: "applied"}))
        self.assertEqual(self.smtp.messages, [])

    def test_it_is_not_approved_twice(self):
        self.three_changes()
        self.apply()
        r = self.apply()
        self.assertEqual((r["applied"], r.get("later"), len(self.changes()["graces"])), ([], None, 1))
        self.ok("send_email", to="b@example.com", subject="Later", body="x")
        self.assertEqual(self.apply()["later"]["ids"], ["u4"])  # a second approval, with its own time
        self.assertEqual([g["ids"] for g in self.changes()["graces"]], [["u2", "u3"], ["u4"]])
        self.assertTrue(self.until(lambda: len(self.smtp.messages) == 2))

    def test_when_it_stops_half_way_nothing_is_left_ticking(self):
        self.ok("http_request", method="POST", url=self.api.url + "/fail", body={}, undo="DELETE /fail")
        self.ok("send_email", to="a@example.com", subject="x", body="x")
        r = self.apply()
        self.assertEqual((r["stopped"]["n"], r["not_applied"], r.get("later"), self.changes()["graces"]), (1, ["u2"], None, []))


class WhatTheAgentHears(Waiting):
    wait = "30s"

    def test_it_knows_that_there_is_nothing_to_do(self):
        self.three_changes()
        self.apply()
        said = self.ok("rehearse_status")
        self.assertRegex(said, r"The user has approved #2, #3\. They can't be taken back, so they wait until \d\d:\d\d")
        self.ok("write_file", path="b.txt", content="x")
        self.assertRegex(self.ok("rehearse_status"), r"(?s)1 change is staged.*The user has approved #2, #3")

    def test_a_real_result_that_it_waits_for_comes_later(self):
        import threading
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"x": 1})
        heard = []
        asking = threading.Thread(target=lambda: heard.append(self.ok("rehearse_apply_now", changes=[1], reason="I need the number")))
        asking.start()
        self.assertTrue(self.until(lambda: self.changes()["requests"]))
        self.assertEqual(self.api_call("/api/apply", {"ids": ["u1"], "request": "r1"})["later"]["ids"], ["u1"])
        self.api_call("/api/hurry", {})
        asking.join(20)
        self.assertIn("Real result", heard[0])


class TheRulesAskForIt(Waiting):
    wait = None

    def more_env(self):
        write(os.path.join(self.home, "rules.json"), json.dumps({"wait": "3s", "rules": [
            {"name": "Us", "on": "email", "do": "allow", "most": "9/day", "when": "within(domains, ['us.example'])"}]}))
        return {}

    def test_nobody_gets_around_it(self):
        self.three_changes()
        self.assertEqual(self.changes()["wait"], {"seconds": 3, "on": True, "fixed": True, "offer": None})
        r = self.api_call("/api/apply", {"ids": ["u1", "u2", "u3"], "wait": False})
        self.assertEqual(r["later"]["ids"], ["u2", "u3"])
        self.assertTrue(self.changes()["graces"][0]["fixed"])
        r = self.api_call("/api/hurry", {})
        while r.get("working"):
            r = self.api_call("/api/working?id=" + r["working"])
        self.assertEqual((r["applied"], self.smtp.messages), ([], []))
        self.assertTrue(self.until(lambda: self.smtp.messages))

    def test_what_a_rule_allows_waits_for_nobody(self):
        self.assertIn("so it has happened", self.ok("send_email", to="ada@us.example", subject="x", body="x"))


class WithoutThePlan(Waiting):
    plan, wait = "pro", None

    def test_the_box_says_which_plan(self):
        self.three_changes()
        w = self.changes()["wait"]
        self.assertEqual((w["seconds"], w["on"], w["offer"]["plan"]), (600, False, "Team"))
        status, body = self.api_call("/api/apply", {"ids": ["u2"], "wait": True}, raw=True)
        self.assertEqual(status, 500)
        self.assertIn("Time to change your mind comes with the Team plan", body.decode("utf-8"))
        self.assertEqual((self.smtp.messages, self.statuses()[2]), ([], "staged"))
        self.assertEqual(len(self.apply()["applied"]), 3)  # without the box, it goes on as ever


class TheAppIsClosed(Waiting):
    def alive(self, pid):
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    def now(self):
        with open(os.path.join(self.home, "current.json"), encoding="utf-8") as f:
            return json.load(f)

    def taken_over(self, before):
        def there():
            try:
                return self.now()["pid"] != before["pid"] and self.changes()
            except (OSError, ValueError):
                return False
        self.assertTrue(self.until(there), "nobody took over")
        self.addCleanup(lambda: self.alive(self.now()["pid"]) and os.kill(self.now()["pid"], signal.SIGTERM) if os.path.exists(os.path.join(self.home, "current.json")) else None)

    def test_it_goes_ahead_by_itself(self):
        self.three_changes()
        before = self.now()
        self.apply()
        self.stop()
        self.taken_over(before)
        self.assertEqual((self.now()["port"], self.now()["key"]), (before["port"], before["key"]))  # so the page goes on
        self.assertTrue(self.until(lambda: len(self.smtp.messages) == 1))
        self.assertTrue(self.until(lambda: self.statuses() == {1: "applied", 2: "applied", 3: "applied"}))


class TheAppIsClosedAndThePersonStopsIt(TheAppIsClosed):
    wait = "5s"
    test_it_goes_ahead_by_itself = None

    def test_the_page_that_is_open_still_stops_it(self):
        self.three_changes()
        before = self.now()
        self.apply()
        self.client.proc.kill()
        self.taken_over(before)
        self.assertEqual(self.api_call("/api/stop", {}), {"stopped": ["u2", "u3"]})
        time.sleep(5.2)
        self.assertEqual(self.smtp.messages, [])


class TheTimes(unittest.TestCase):
    def test_what_can_be_written(self):
        self.assertEqual([rules.waiting(x, "--wait") for x in ("30s", "10m", "1 hour", "1d", "90 min")], [30, 600, 3600, 86400, 5400])
        for wrong in ("10", "", "0m", "2d", "soon", "-5m"):
            with self.assertRaisesRegex(rules.RuleError, "--wait is a time such as 30s, 10m or 1h, and at most a day"):
                rules.waiting(wrong, "--wait")
        self.assertEqual([grace.length(x) for x in (600, 3600, 5400, 30, 60, 7200)], ["10 minutes", "1 hour", "90 minutes", "30 seconds", "1 minute", "2 hours"])

    def test_a_companys_file_and_the_computers_own(self):
        import tempfile
        with tempfile.TemporaryDirectory() as home:
            write(os.path.join(home, "rules.json"), '{"wait": "5m"}')
            self.assertEqual(rules.for_computer(home, {}).wait, 300)
            write(os.path.join(home, "company.json"), '{"wait": "20m"}')
            self.assertEqual(rules.for_computer(home, {"REHEARSE_RULES": os.path.join(home, "company.json")}).wait, 1200)
            write(os.path.join(home, "rules.json"), '{"wait": "30m"}')  # a computer's own rules can only be stricter
            self.assertEqual(rules.for_computer(home, {"REHEARSE_RULES": os.path.join(home, "company.json")}).wait, 1800)


if __name__ == "__main__":
    unittest.main()
