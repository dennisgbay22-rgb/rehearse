"""End to end: a real Rehearse MCP server, driven over stdio, in front of a web API, a mail server, a SQLite
database, a folder and another MCP server."""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

from helpers import ROOT, RehearseCase

sys.path.insert(0, ROOT)


class NothingRealUntilApproved(RehearseCase):
    def test_the_agent_sees_its_changes_and_the_world_does_not(self):
        self.ok("write_file", path="docs/new.md", content="hello\n")
        self.assertEqual(self.ok("read_file", path="docs/new.md"), "hello\n")
        self.assertIn("docs/", self.ok("list_directory", path="."))
        self.assertEqual(self.ok("list_directory", path="docs"), "new.md")
        self.ok("edit_file", path="notes.txt", old_text="line two", new_text="line 2")
        self.assertEqual(self.ok("read_file", path="notes.txt"), "line one\nline 2\n")
        self.ok("delete_file", path="notes.txt")
        self.assertTrue(self.tool("read_file", path="notes.txt")[1])

        out = self.ok("sql", sql="INSERT INTO orders (id, total, status) VALUES (3, 999, 'new')")
        self.assertIn("new row id 3", out)
        rows = json.loads(self.ok("sql", sql="SELECT id FROM orders ORDER BY id"))["rows"]
        self.assertEqual(rows, [[1], [2], [3]])

        self.assertIn("Staged as change", self.ok("http_request", method="POST", url=self.api.url + "/tickets",
                                                  body={"title": "x"}))
        self.ok("send_email", to="a@example.com", subject="hi", body="hello")
        self.assertIn("Staged as change", self.ok("create_issue", title="Bug"))

        # nothing happened for real
        self.assertFalse(os.path.exists(os.path.join(self.ws, "docs")))
        with open(os.path.join(self.ws, "notes.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "line one\nline two\n")
        self.assertEqual(self.real_rows("SELECT count(*) FROM orders"), [(2,)])
        self.assertEqual(self.api.writes(), [])
        self.assertEqual(self.smtp.messages, [])
        self.assertEqual(self.upstream_calls("create_issue"), [])
        self.assertIn("6 changes are staged", self.ok("rehearse_status"))

    def test_reads_are_real(self):
        out = self.ok("http_request", url=self.api.url + "/status")
        self.assertIn('"balance": 100', out)
        self.ok("issues")
        self.assertEqual(len(self.upstream_calls("issues")), 1)
        self.assertTrue(self.tool("get_issue", number=1)[1])  # a real call, and a real "no such issue"
        self.assertEqual(len(self.upstream_calls("get_issue")), 1)


class ReferencesAndOrder(RehearseCase):
    def test_placeholders_become_real_values_in_order(self):
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets",
                               body={"title": "Refund"}))
        i = self.token(self.ok("create_issue", title="Refund for ticket %s.id" % t, body="see %s.url" % t))
        self.ok("write_file", path="links.md", content="ticket %s.url\nissue %s.html_url (#%s.number, id %s)\n"
                % (t, i, i, i))
        self.ok("sql", sql="UPDATE orders SET note = ? WHERE id = ?", params=[i + ".html_url", 1])
        self.ok("send_email", to="ada@example.com", subject="Issue %s.number" % i,
                body="Ticket: %s.url\nIssue: %s.html_url\n" % (t, i))
        before = self.changes()["units"]
        self.assertEqual([u["deps"] for u in before], [[], ["u1"], ["u1", "u2"], ["u2"], ["u1", "u2"]])

        report = self.apply()
        self.assertIsNone(report["problems"], report)
        self.assertEqual(report["applied"], ["u1", "u2", "u3", "u4", "u5"])
        self.assertEqual(len(self.api.writes()), 1)
        ticket = self.api.writes()[0]
        self.assertTrue(ticket["headers"].get("Idempotency-Key", "").startswith("rehearse-"))
        issue = self.upstream_calls("create_issue")
        self.assertEqual(issue, [{"tool": "create_issue", "args": {"title": "Refund for ticket 500",
                                                                     "body": "see http://example.test/t/500"}}])
        with open(os.path.join(self.ws, "links.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "ticket http://example.test/t/500\n"
                                       "issue https://tracker.example/issues/42 (#42, id 9042)\n")
        self.assertEqual(self.real_rows("SELECT note FROM orders WHERE id = 1"),
                         [("https://tracker.example/issues/42",)])
        self.assertEqual(len(self.smtp.messages), 1)
        mail = self.smtp.messages[0]["data"]
        self.assertIn("Subject: Issue 42", mail)
        self.assertIn("Ticket: http://example.test/t/500", mail)
        self.assertIn("Message-ID: <rehearse.", mail)
        self.assertNotIn("rh-", mail)
        after = {u["n"]: u for u in self.changes()["units"]}
        self.assertEqual(after[1]["result"]["id"], 500)
        self.assertEqual(after[1]["result"]["location"], "/tickets/500")

    def test_a_look_up_of_something_not_yet_real_is_answered_honestly(self):
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={}))
        out = self.ok("http_request", url=self.api.url + "/tickets/%s.id" % t)
        self.assertIn("has not happened yet", out)
        self.assertEqual([r for r in self.api.requests if r["method"] == "GET"], [])
        self.assertIn("not a reference", self.tool("send_email", to="a@b.c", subject="x",
                                                   body="rh-zzzzzzzz")[0])

    def test_names_in_a_file_that_only_look_like_references(self):
        """Red Hat has rh-python36 and <rh-accordion>: a project with such names has to work as any other."""
        old = "RUN yum install rh-python36 rh-postgresql96\n<rh-accordion>one</rh-accordion>\n"
        os.makedirs(os.path.join(self.ws, "rh-python36"))
        for path, text in (("Dockerfile", old), ("rh-python36/rh-varnish6.txt", "as it is\n")):
            with open(os.path.join(self.ws, path), "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
        real = lambda path: open(os.path.join(self.ws, path), encoding="utf-8").read()
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={}))
        said = self.ok("edit_file", path="Dockerfile", old_text="one", new_text="two %s.id" % t)
        self.assertNotIn("not a reference", said)  # those names stood there before
        said = self.ok("write_file", path="new.txt", content="rh-varnish6, rh-mongodb36-server and %s.id\n" % t)
        self.assertIn("rh-varnish6 in it is not a reference from this rehearsal, so it stays there as it is", said)
        self.assertNotIn("rh-mongodb", said)  # a piece of a longer name
        self.ok("edit_file", path="rh-python36/rh-varnish6.txt", old_text="as it is", new_text="changed")
        self.assertIn("cannot contain a reference", self.tool("write_file", path="%s.txt" % t, content="x")[0])
        units = {u["title"]: u for u in self.changes()["units"]}
        self.assertEqual([units[n]["doubts"] for n in ("Edit Dockerfile", "Create new.txt")], [
            [], ["rh-varnish6 looks like a placeholder, but nothing here fills it in, so it stays in the file as it is"]])
        self.assertEqual({o["would"] for o in self.api_call("/api/whatif", {"assume": {"1": {"id": 5}}})["outcome"]}, {"happen"})
        self.assertEqual(len(self.apply()["applied"]), 4)
        self.assertEqual(real("Dockerfile"), old.replace("one", "two 500"))
        self.assertEqual((real("new.txt"), real("rh-python36/rh-varnish6.txt")), ("rh-varnish6, rh-mongodb36-server and 500\n", "changed\n"))

    def test_a_field_that_does_not_exist_stops_with_a_clear_message(self):
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={}))
        self.ok("send_email", to="a@example.com", subject="x", body="see %s.permalink_v2" % t)
        report = self.apply()
        self.assertEqual(report["applied"], ["u1"])
        self.assertEqual(report["stopped"]["n"], 2)
        self.assertIn("has no field permalink_v2", report["stopped"]["error"])
        self.assertIn('"url"', report["stopped"]["error"])
        self.assertEqual(self.smtp.messages, [])


class PartialApproval(RehearseCase):
    def test_unticked_changes_hold_back_what_uses_them_and_discard_cascades(self):
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={}))
        self.ok("send_email", to="a@example.com", subject="x", body="ticket %s.url" % t)
        self.ok("write_file", path="other.txt", content="independent\n")
        report = self.apply([2, 3])
        self.assertEqual(report["applied"], ["u3"])
        self.assertEqual(report["held"], [{"id": "u2", "n": 2, "needs": "u1", "needs_n": 1}])
        self.assertEqual(self.smtp.messages, [])
        self.assertTrue(os.path.exists(os.path.join(self.ws, "other.txt")))
        out = self.api_call("/api/discard", {"ids": ["u1"]})
        self.assertEqual(out, {"discarded": ["u1", "u2"], "also": ["u2"]})
        self.assertEqual([u["n"] for u in self.changes()["units"]], [3])
        self.assertIn("discarded", self.tool("send_email", to="a@b.c", subject="x", body=t)[0])


class TheWorldMovedMeanwhile(RehearseCase):
    def test_a_file_changed_by_someone_else_stops_everything(self):
        self.ok("read_file", path="notes.txt")
        self.ok("edit_file", path="notes.txt", old_text="line two", new_text="line 2")
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={})
        with open(os.path.join(self.ws, "notes.txt"), "w", encoding="utf-8") as f:
            f.write("line one\nline two\nadded by a person\n")
        report = self.apply()
        self.assertEqual(report["applied"], [])
        self.assertIn("changed by someone else", report["problems"]["units"]["u1"]["message"])
        self.assertIn("+added by a person", report["problems"]["units"]["u1"]["diff"])
        self.assertEqual(report["problems"]["drift"], [])  # shown once, on the change itself
        self.assertEqual(self.api.writes(), [])
        self.assertEqual(self.unit(1)["status"], "conflict")
        report = self.apply(force=[1])
        self.assertEqual(report["applied"], ["u1", "u2"])
        with open(os.path.join(self.ws, "notes.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "line one\nline 2\n")

    def test_the_database_replay_compares_every_answer(self):
        self.ok("sql", sql="SELECT total FROM orders WHERE id = 1")
        self.ok("sql", sql="UPDATE orders SET status = 'refunded' WHERE id = 1")
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE orders SET total = 5000 WHERE id = 1")
        conn.commit()
        conn.close()
        self.assertIn("different rows", self.api_call("/api/check")["units"]["u1"]["message"])
        report = self.apply()
        self.assertEqual(report["applied"], [])
        self.assertEqual(self.real_rows("SELECT status FROM orders WHERE id = 1"), [("open",)])
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE orders SET total = 4000 WHERE id = 1")
        conn.commit()
        conn.close()
        report = self.apply()
        self.assertEqual(report["applied"], ["u1"])
        self.assertEqual(self.real_rows("SELECT status FROM orders WHERE id = 1"), [("refunded",)])

    def test_database_drift_is_caught_before_anything_even_with_placeholders(self):
        self.ok("sql", sql="SELECT total FROM orders WHERE id = 1")
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={}))
        self.ok("sql", sql="UPDATE orders SET note = ? WHERE id = 1", params=[t + ".url"])
        self.ok("sql", sql="SELECT note FROM orders WHERE id = 1")
        self.assertEqual(self.api_call("/api/check"), {"drift": [], "units": {}, "outside": []})
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE orders SET total = 1 WHERE id = 1")
        conn.commit()
        conn.close()
        report = self.apply()
        self.assertEqual(report["applied"], [])
        self.assertIn("different rows", report["problems"]["units"]["u2"]["message"])
        self.assertEqual(report["problems"]["drift"], [])
        self.assertEqual(self.api.writes(), [])  # the ticket was not created either
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE orders SET total = 4000 WHERE id = 1")
        conn.commit()
        conn.close()
        self.assertEqual(self.apply()["applied"], ["u1", "u2"])
        self.assertEqual(self.real_rows("SELECT note FROM orders WHERE id = 1"), [("http://example.test/t/500",)])

    def test_new_row_ids_must_match_what_the_agent_was_told(self):
        out = self.ok("sql", sql="INSERT INTO orders (total, status) VALUES (?, ?) RETURNING id", params=[10, "x"])
        self.assertIn('"rows": [[3]]', out)
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO orders (total, status) VALUES (1, 'someone else')")
        conn.commit()
        conn.close()
        problem = self.api_call("/api/check")["units"]["u1"]
        self.assertIn("returns different rows", json.dumps(problem))

    def test_a_statement_that_begins_with_with_is_counted_too(self):
        """Python's own sqlite3 leaves its count open. The agent was told that nothing changed, and one more row since then went unnoticed."""
        late = "WITH late AS (SELECT id FROM orders WHERE total > 3000)\n"
        self.assertIn("OK: 1 row(s) changed. ", self.ok("sql", sql=late + "UPDATE orders SET note = 'late' WHERE id IN (SELECT id FROM late)"))
        self.assertIn("OK: 1 row(s) changed, new row id 3. ", self.ok("sql", sql="-- a copy ------\n/* of it */ " + late + "INSERT INTO orders (total) SELECT 7 FROM late"))
        self.assertIn("OK: 0 row(s) changed. ", self.ok("sql", sql="WITH x AS (SELECT 99 AS id) DELETE FROM orders WHERE id IN (SELECT id FROM x)"))
        self.assertIn("OK: 0 row(s) changed. ", self.ok("sql", sql="CREATE INDEX by_total ON orders (total)"))
        shown = [s.get("rowcount") for s in self.api_call("/api/changes")["units"][0]["detail"]["statements"]]
        self.assertEqual(shown, [1, 1, 0, -1])
        self.assertEqual(self.api_call("/api/check"), {"drift": [], "units": {}, "outside": []})
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE orders SET total = 3500 WHERE id = 2")
        conn.commit()
        conn.close()
        self.assertIn("Statement 1 changes 2 row(s) now; it changed 1 in the rehearsal.", json.dumps(self.api_call("/api/check")["units"]["u1"]))
        self.assertEqual(self.apply()["applied"], [])
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE orders SET total = 2500 WHERE id = 2")
        conn.commit()
        conn.close()
        self.assertEqual(self.apply()["applied"], ["u1"])
        self.assertEqual(self.real_rows("SELECT id, note FROM orders ORDER BY id"), [(1, "late"), (2, None), (3, None)])

    def test_time_and_random_values_do_not_cause_false_alarms(self):
        self.ok("sql", sql="UPDATE orders SET at = strftime('%Y-%m-%d %H:%M:%f', 'now') WHERE id = 2")
        self.ok("sql", sql="SELECT at FROM orders WHERE id = 2")
        time.sleep(0.05)
        report = self.apply()
        self.assertEqual(report["applied"], ["u1"], report)
        self.assertIsNotNone(self.real_rows("SELECT at FROM orders WHERE id = 2")[0][0])

    def test_a_clock_that_ticks_once_a_second_is_not_mistaken_for_a_change(self):
        self.ok("http_request", url=self.api.url + "/clock")
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={})  # reads are checked for it
        time.sleep(1.1)  # the clock has moved on since the agent read it; two quick reads now still agree
        self.assertEqual(self.api_call("/api/check")["drift"], [])
        self.api.balance = 75  # while a real change is still caught, and only that
        drift = self.api_call("/api/check")["drift"]
        self.assertEqual([d[0] for d in drift[0]["diffs"]], ["balance"], drift)

    def test_web_reads_ignore_what_changes_on_its_own(self):
        self.ok("http_request", url=self.api.url + "/status")
        self.ok("http_request", url=self.api.url + "/page")
        self.ok("issues")
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={})
        self.assertEqual(self.api_call("/api/check"), {"drift": [], "units": {}, "outside": []})
        self.api.balance, self.api.price = 50, 15
        drift = self.api_call("/api/check")["drift"]
        self.assertEqual(len(drift), 2)
        status = next(d for d in drift if d["what"].endswith("/status"))
        self.assertEqual(status["diffs"], [["balance", "100", "50"]])
        page = next(d for d in drift if d["what"].endswith("/page"))
        self.assertIn("price: 15", json.dumps(page["diffs"]))
        report = self.apply()
        self.assertEqual(report["applied"], [])
        self.assertEqual(self.api.writes(), [])
        report = self.apply(accept=[d["key"] for d in drift])
        self.assertEqual(report["applied"], ["u1"])

    def test_a_file_the_agent_only_read_is_checked_too(self):
        self.ok("read_file", path="notes.txt")
        self.ok("send_email", to="a@example.com", subject="summary", body="two lines")
        with open(os.path.join(self.ws, "notes.txt"), "a", encoding="utf-8") as f:
            f.write("line three\n")
        drift = self.api_call("/api/check")["drift"]
        self.assertEqual(drift[0]["what"], "notes.txt")
        self.assertIn("+line three", drift[0]["diff"])


class FailedOrUnknown(RehearseCase):
    """"It failed" and "it may have happened" are different answers, and each is only given when it is true."""

    def status(self, n=1):
        report = self.apply([n])
        return report["stopped"]["status"] if report["stopped"] else "applied"

    def test_a_clear_no_is_a_failure(self):
        for n, code in enumerate((400, 402, 403, 404, 409, 422, 429, 501), 1):
            self.ok("http_request", method="POST", url=self.api.url + "/say/%d" % code, body={})
            self.assertEqual(self.status(n), "failed", code)
        self.ok("http_request", method="POST", url="http://127.0.0.1:9/x", body={})  # nobody is there to take it
        self.assertEqual(self.status(n + 1), "failed")
        self.assertIn("could not be sent", self.unit(n + 1)["error"])

    def test_a_server_that_breaks_down_may_have_done_it(self):
        for n, code in enumerate((408, 500, 502, 503, 504), 1):
            self.ok("http_request", method="POST", url=self.api.url + "/say/%d" % code, body={})
            self.assertEqual(self.status(n), "unknown", code)
            self.assertRegex(self.unit(n)["error"], r"HTTP %d: [\s\S]*may or may not have done it" % code)

    def test_a_request_whose_answer_got_lost_is_not_done_twice(self):
        self.api.cut = 1
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "once"})
        self.assertEqual(self.status(), "unknown")
        self.assertIn("may or may not have happened", self.unit(1)["error"])
        self.assertEqual(self.status(), "applied")  # the same Idempotency-Key, so the service gives the answer that got lost
        self.assertEqual(len(self.api.tickets), 1)
        self.assertEqual(self.unit(1)["result"]["title"], "once")

    def test_an_email_whose_answer_got_lost_can_be_recognised(self):
        self.smtp.cut = 1
        self.ok("send_email", to="a@example.com", subject="hi", body="hello")
        self.assertEqual(self.status(), "unknown")
        self.assertIn("may or may not have been sent", self.unit(1)["error"])
        self.assertEqual(self.status(), "applied")
        ids = [next(x for x in m["data"].splitlines() if x.lower().startswith("message-id")) for m in self.smtp.messages]
        self.assertEqual(ids, ids[:1] * 2)


class Failures(RehearseCase):
    def test_it_stops_at_the_first_failure(self):
        self.ok("http_request", method="POST", url=self.api.url + "/say/403", body={})
        self.ok("send_email", to="a@example.com", subject="x", body="y")
        report = self.apply()
        self.assertEqual(report["applied"], [])
        self.assertEqual(report["stopped"]["status"], "failed")
        self.assertIn("HTTP 403", report["stopped"]["error"])
        self.assertEqual(report["not_applied"], ["u2"])
        self.assertEqual(self.smtp.messages, [])
        self.assertEqual(self.unit(2)["status"], "staged")
        self.ok("broken_action")
        report = self.apply([3])
        self.assertIn("read-only today", report["stopped"]["error"])

    def test_an_email_the_mail_server_refuses_is_reported_as_not_sent(self):
        self.smtp.reject = "554 5.7.1 Message refused by policy"
        self.ok("send_email", to="a@example.com", subject="hi", body="hello")
        report = self.apply()
        self.assertEqual(report["stopped"]["status"], "failed", report)  # not "may or may not have been sent"
        self.assertIn("refused", report["stopped"]["error"])
        self.assertEqual(self.smtp.messages, [])

    def test_email_without_settings_is_caught_before_anything_happens(self):
        self.stop()
        for k in [k for k in self.env if k.startswith("REHEARSE_SMTP")]:
            del self.env[k]
        self.start(["--new"])
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={})
        self.ok("send_email", to="a@example.com", subject="x", body="y")
        report = self.apply()
        self.assertEqual(report["applied"], [])
        self.assertIn("Email sending is not set up", report["problems"]["units"]["u2"]["message"])
        self.assertEqual(self.api.writes(), [])


class Budgets(RehearseCase):
    budget = ["email=1", "web=2"]

    def test_budgets_cap_each_kind_of_change(self):
        self.ok("send_email", to="a@example.com", subject="1", body="x")
        text, err = self.tool("send_email", to="b@example.com", subject="2", body="x")
        self.assertTrue(err)
        self.assertIn("Budget reached: 1 of 1 email", text)
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={})
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={})
        self.assertTrue(self.tool("http_request", method="POST", url=self.api.url + "/tickets", body={})[1])
        self.assertEqual(self.changes()["budget"]["email"], {"used": 1, "limit": 1})


class Persistence(RehearseCase):
    def test_the_changeset_survives_a_restart(self):
        self.ok("write_file", path="a.txt", content="A\n")
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={})
        session = self.changes()["session"]
        self.stop()
        self.start()
        self.assertEqual(self.changes()["session"], session)
        self.assertIn("2 changes are staged", self.ok("rehearse_status"))
        self.assertEqual(self.apply()["applied"], ["u1", "u2"])

    def test_review_works_after_the_agent_app_is_closed(self):
        self.ok("write_file", path="later.txt", content="written after the app closed\n")
        self.ok("send_email", to="b@example.com", subject="later", body="still sent")
        self.stop()
        self.review_later()
        self.assertEqual(self.apply()["applied"], ["u1", "u2"])
        with open(os.path.join(self.ws, "later.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "written after the app closed\n")
        self.assertEqual(self.smtp.messages[0]["to"], ["b@example.com"])

    def test_credentials_are_not_kept_once_done(self):
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={},
                headers={"Authorization": "Bearer secret-token-123"})
        self.ok("http_request", url=self.api.url + "/status", headers={"Authorization": "Bearer secret-token-123"})
        detail = self.unit(1)["detail"]
        self.assertEqual(detail["headers"]["Authorization"], "••••••")
        self.apply()
        self.assertEqual(self.api.writes()[0]["headers"]["Authorization"], "Bearer secret-token-123")
        sdir = os.path.join(self.home, "sessions", self.changes()["session"])
        with open(os.path.join(sdir, "state.json"), encoding="utf-8") as f:
            self.assertNotIn("secret-token-123", f.read())


class ReviewPageSecurity(RehearseCase):
    def test_only_the_key_holder_on_this_machine_gets_in(self):
        port = self.info["port"]
        self.assertEqual(self.api_call("/api/changes", headers={"X-Rehearse-Key": "wrong"}, raw=True)[0], 403)
        self.assertEqual(self.api_call("/api/changes", headers={"Host": "evil.example:%d" % port}, raw=True)[0], 403)
        self.assertEqual(self.api_call("/api/apply?key=" + self.info["key"], {"ids": []},
                                       headers={"X-Rehearse-Key": ""}, raw=True)[0], 403)
        self.assertEqual(self.api_call("/api/apply", {"ids": []}, headers={"Origin": "http://evil.example"},
                                       raw=True)[0], 403)
        code, page = self.api_call("/?key=" + self.info["key"], headers={"X-Rehearse-Key": ""}, raw=True)
        self.assertEqual(code, 200)
        self.assertIn(b"Rehearse", page)

    def test_the_agent_cannot_reach_the_review_page_or_leave_the_workspace(self):
        url = "http://127.0.0.1:%d/api/apply" % self.info["port"]
        self.assertIn("review page", self.tool("http_request", method="POST", url=url, body={})[0])
        self.assertIn("outside the workspace", self.tool("read_file", path="../../etc/passwd")[0])
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={}))
        self.assertIn("cannot contain a reference", self.tool("write_file", path="%s.txt" % t, content="x")[0])
        self.assertIn("line break", self.tool("http_request", url=self.api.url + "/status",
                                              headers={"X": "a\r\nb: c"})[0])


class Hardening(RehearseCase):
    def test_rehearse_keeps_its_own_folder_out_of_the_workspace(self):
        self.stop()
        self.home = os.path.join(self.ws, ".rehearse-home")
        self.env["REHEARSE_HOME"] = self.home
        self.start()
        self.assertIn("belongs to Rehearse", self.tool("read_file", path=".rehearse-home/current.json")[0])
        self.assertIn("belongs to Rehearse", self.tool("write_file", path=".rehearse-home/x.txt", content="x")[0])
        self.assertNotIn(".rehearse-home", self.ok("list_directory", path="."))

    def test_the_review_page_is_refused_by_any_name(self):
        port = self.info["port"]
        for host in ("localhost", "127.1", "0.0.0.0", "[::1]"):
            text, err = self.tool("http_request", url="http://%s:%d/api/changes" % (host, port))
            self.assertTrue(err, host)
            self.assertIn("review page", text)

    def test_a_server_that_stops_is_started_again(self):
        self.assertTrue(self.tool("get_crash")[1])
        self.assertIn("Staged as change", self.ok("create_issue", title="after the crash"))
        self.assertEqual(self.apply()["applied"], ["u1"])
        self.assertEqual(len(self.upstream_calls("create_issue")), 1)

    def test_a_wal_database_works_the_same(self):
        conn = sqlite3.connect(self.db)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.close()
        self.ok("sql", sql="SELECT total FROM orders WHERE id = 2")
        self.ok("sql", sql="UPDATE orders SET status = 'paid' WHERE id = 2")
        self.assertEqual(self.real_rows("SELECT status FROM orders WHERE id = 2"), [("open",)])
        self.assertEqual(self.apply()["applied"], ["u1"])
        self.assertEqual(self.real_rows("SELECT status FROM orders WHERE id = 2"), [("paid",)])


class BudgetsRefill(RehearseCase):
    budget = ["email=1"]

    def test_the_budget_counts_what_is_waiting(self):
        self.ok("send_email", to="a@example.com", subject="1", body="x")
        self.assertTrue(self.tool("send_email", to="a@example.com", subject="2", body="x")[1])
        self.assertEqual(self.apply()["applied"], ["u1"])
        self.ok("send_email", to="a@example.com", subject="3", body="x")


class TextInAnyLanguage(RehearseCase):
    """Names and text in any language, in every kind of change, arrive exactly as the agent wrote them."""

    def test_text_in_any_language_survives_every_kind_of_change(self):
        import email
        import email.policy
        text = "Grüße aus Köln, café naïve: 日本語のテキスト, Ελληνικά, עברית, emoji 🙂"
        path = "notes/ünïcødé 名前 folder/résumé 履歴.txt"
        self.ok("write_file", path=path, content=text + "\n")
        self.ok("sql", sql="UPDATE orders SET note = ? WHERE id = 1", params=[text])
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": text})
        self.ok("send_email", to="Zoë Brontë <zoe@example.com>", cc=["Jürgen <jurgen@bücher.example>"],
                subject="Grüße 日本 🙂", body=text)
        titles = " ".join(u["title"] for u in self.changes()["units"])
        self.assertIn("résumé 履歴.txt", titles)
        report = self.apply()
        self.assertEqual(len(report["applied"]), 4, report)
        with open(os.path.join(self.ws, path), encoding="utf-8") as f:
            self.assertEqual(f.read(), text + "\n")
        self.assertEqual(self.real_rows("SELECT note FROM orders WHERE id = 1"), [(text,)])
        self.assertEqual(self.api.writes()[0]["body"], {"title": text})
        mail = email.message_from_string(self.smtp.messages[0]["data"], policy=email.policy.default)
        self.assertEqual(mail["Subject"], "Grüße 日本 🙂")
        self.assertEqual(mail["To"].addresses[0].display_name, "Zoë Brontë")
        self.assertEqual(mail.get_content().strip(), text)
        self.assertEqual(self.smtp.messages[0]["to"], ["zoe@example.com", "jurgen@xn--bcher-kva.example"])


class UpdateNotice(RehearseCase):
    """A newer release is mentioned in one line, looked up at most once a day; nothing is ever installed."""

    def more_env(self):
        return {"REHEARSE_NO_UPDATE_CHECK": "", "REHEARSE_UPDATE_CHECK": "1",
                "REHEARSE_UPDATE_URL": self.api.url + "/releases/latest"}

    def update(self):
        deadline = time.time() + 15  # the look happens in the background
        while time.time() < deadline:
            if os.path.exists(os.path.join(self.home, "update-check.json")):
                time.sleep(1.2)  # the notice is re-read at most once a minute; a fresh start reads it at once
                break
            time.sleep(0.1)
        return self.changes().get("update")

    def lookups(self):
        return [r for r in self.api.requests if r["path"] == "/releases/latest"]

    def test_a_newer_release_is_mentioned_and_looked_up_once_a_day(self):
        self.update()
        self.stop()
        self.start()  # a fresh Rehearse reads what was found; it doesn't ask again within the day
        up = self.changes()["update"]
        self.assertEqual(up["version"], "9.9.9")
        self.assertIn("upgrade", up["how"])
        self.assertEqual(up["url"], "https://github.com/dennisgbay22-rgb/rehearse/releases/tag/v9.9.9")
        self.assertEqual(len(self.lookups()), 1)
        with open(os.path.join(self.home, "update-check.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["version"], "9.9.9")


class NoUpdateNotice(RehearseCase):
    def more_env(self):
        self.api.release = "v0.0.1"  # older than this Rehearse
        return {"REHEARSE_NO_UPDATE_CHECK": "", "REHEARSE_UPDATE_CHECK": "1",
                "REHEARSE_UPDATE_URL": self.api.url + "/releases/latest"}

    def test_nothing_is_said_when_this_is_the_newest(self):
        deadline = time.time() + 15
        while time.time() < deadline and not os.path.exists(os.path.join(self.home, "update-check.json")):
            time.sleep(0.1)
        self.assertTrue(os.path.exists(os.path.join(self.home, "update-check.json")))
        self.assertIsNone(self.changes()["update"])


class UpdateLookupFails(RehearseCase):
    def more_env(self):
        return {"REHEARSE_NO_UPDATE_CHECK": "", "REHEARSE_UPDATE_CHECK": "1",
                "REHEARSE_UPDATE_URL": "http://127.0.0.1:9/releases/latest"}  # nothing answers there

    def test_a_failed_lookup_changes_nothing_and_waits_a_day(self):
        self.ok("write_file", path="ok.txt", content="fine\n")
        deadline = time.time() + 15
        while time.time() < deadline and not os.path.exists(os.path.join(self.home, "update-check.json")):
            time.sleep(0.1)
        self.assertIsNone(self.changes()["update"])
        self.assertEqual(self.apply()["applied"], ["u1"])


class UpdateSettings(unittest.TestCase):
    def test_on_off_and_versions(self):
        from rehearse import updates
        self.assertTrue(updates.enabled({}))
        self.assertFalse(updates.enabled({"REHEARSE_NO_UPDATE_CHECK": "1"}))
        self.assertFalse(updates.enabled({"CI": "true"}))
        self.assertFalse(updates.enabled({"GITHUB_ACTIONS": "true"}))
        self.assertTrue(updates.enabled({"CI": "true", "REHEARSE_UPDATE_CHECK": "1"}))
        self.assertFalse(updates.enabled({"REHEARSE_UPDATE_CHECK": "1", "REHEARSE_NO_UPDATE_CHECK": "yes"}))
        for signed in ({"REHEARSE_LICENSE": "RHL1.x.y"}, {"REHEARSE_LICENSE_FILE": "/etc/rehearse.licence"}):
            self.assertFalse(updates.enabled(signed))  # it promises no connection of Rehearse's own
            self.assertTrue(updates.enabled(dict(signed, REHEARSE_UPDATE_CHECK="1")))
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        self.assertTrue(updates.enabled({}, home))
        with open(os.path.join(home, "licence.txt"), "w") as f:  # where `rehearse licence install` puts it
            f.write("RHL1.x.y")
        self.assertFalse(updates.enabled({}, home))
        with mock.patch.dict(os.environ), mock.patch("rehearse.core.fetch") as asked:
            for k in ("CI", "GITHUB_ACTIONS", "REHEARSE_NO_UPDATE_CHECK"):
                os.environ.pop(k, None)
            self.assertIsNone(updates.check(home))
            self.assertIsNone(updates.notice(home))
        asked.assert_not_called()
        self.assertGreater(updates.version_tuple("v0.3.10"), updates.version_tuple("0.3.9"))
        self.assertEqual(updates.version_tuple("1.2"), (1, 2, 0))
        self.assertEqual(updates.how_to_upgrade("/Users/ada/.local/pipx/venvs/rehearse"), "pipx upgrade rehearse")
        self.assertEqual(updates.how_to_upgrade(r"C:\Users\ada\pipx\venvs\rehearse"), "pipx upgrade rehearse")
        self.assertIn("pip install --upgrade", updates.how_to_upgrade("/usr"))


class NoWaitingForTheNetwork(unittest.TestCase):
    """Some Macs take about half a minute to answer "what is this computer called?", so Rehearse never asks."""

    def test_starting_up_and_sending_email_never_look_up_this_computers_name(self):
        import shutil
        import tempfile
        from unittest import mock
        from helpers import FakeSMTP
        from rehearse.core import APPLIED
        from rehearse.session import Session
        tmp = tempfile.mkdtemp()
        smtp = FakeSMTP()
        settings = {"REHEARSE_SMTP_HOST": "127.0.0.1", "REHEARSE_SMTP_PORT": str(smtp.port),
                    "REHEARSE_SMTP_SECURITY": "none", "REHEARSE_SMTP_FROM": "Agent <agent@example.com>"}
        asked = AssertionError("Rehearse looked up this computer's name")
        try:
            ws = os.path.join(tmp, "ws")
            os.makedirs(ws)
            with mock.patch.dict(os.environ, settings), mock.patch("socket.getfqdn", side_effect=asked), \
                    mock.patch("socket.gethostbyaddr", side_effect=asked):
                os.environ.pop("REHEARSE_EMAIL_DIR", None)
                s = Session(home=os.path.join(tmp, "home"), workspace=ws, log=lambda m: None)
                try:
                    s.call("send_email", {"to": "a@example.com", "subject": "hi", "body": "hello"})
                    s.apply(list(s.units))
                    self.assertEqual(s.units["u1"]["status"], APPLIED, s.units["u1"].get("error"))
                finally:
                    s.review.close()
            self.assertEqual(len(smtp.messages), 1)
        finally:
            smtp.close()
            shutil.rmtree(tmp, ignore_errors=True)


class CrashRecovery(unittest.TestCase):
    """A crash while applying leaves a precise record; nothing is silently done twice."""

    def test_a_crash_mid_apply_is_reported_and_a_retry_is_recognised(self):
        import shutil
        import tempfile
        from helpers import FakeAPI
        from rehearse.core import APPLYING, fetch
        from rehearse.session import Session
        tmp = tempfile.mkdtemp()
        api = FakeAPI()
        try:
            ws = os.path.join(tmp, "ws")
            os.makedirs(ws)
            s = Session(home=os.path.join(tmp, "home"), workspace=ws, start_review=False, log=lambda m: None)
            s.call("http_request", {"method": "POST", "url": api.url + "/tickets", "body": {"title": "once"}})
            s.call("write_file", {"path": "f.txt", "content": "new\n"})
            web, f = s.units["u1"], s.units["u2"]
            # the crash: the request went out, then the process died before recording the answer
            web["status"] = APPLYING
            fetch("POST", api.url + "/tickets", {"Idempotency-Key": "rehearse-%s-u1" % s.state["session"]},
                  {"title": "once"})
            f["status"] = APPLYING
            f["payload"]["applying_hash"] = __import__("hashlib").sha256(b"new\n").hexdigest()
            with open(os.path.join(ws, "f.txt"), "wb") as out:
                out.write(b"new\n")
            s.save()
            again = Session(home=os.path.join(tmp, "home"), session_dir=s.dir, start_review=False,
                            log=lambda m: None)
            self.assertEqual(again.units["u1"]["status"], "unknown")
            self.assertIn("may or may not have happened", again.units["u1"]["error"])
            self.assertEqual(again.units["u2"]["status"], "applied")
            report = again.apply(["u1"])
            self.assertEqual(report["applied"], ["u1"])
            self.assertEqual(len(api.tickets), 1)  # the retry carried the same Idempotency-Key
            self.assertEqual(again.units["u1"]["result"]["title"], "once")
        finally:
            api.close()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
