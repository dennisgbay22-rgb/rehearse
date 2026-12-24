"""Taking back changes that happened: how each service does it, and that it's only ever done once and on request."""
import json
import os
import sys
import unittest
from unittest import mock

from helpers import ROOT, RehearseCase

sys.path.insert(0, ROOT)

from rehearse import services  # noqa: E402
from rehearse.undoing import keepable  # noqa: E402
from test_github import GitHubFlow, git, seen  # noqa: E402

GH = "https://api.github.com/repos/acme/shop"
KNOWN = [  # the first request, its answer, and the request that takes it back (or why not)
    ("POST https://api.stripe.com/v1/customers", "", {"id": "cus_1"}, "DELETE https://api.stripe.com/v1/customers/cus_1"),
    ("POST https://api.stripe.com/v1/charges", "", {"id": "ch_1"}, "POST https://api.stripe.com/v1/refunds charge=ch_1"),
    ("POST https://api.stripe.com/v1/payment_intents", "", {"id": "pi_1", "status": "succeeded"},
     "POST https://api.stripe.com/v1/refunds payment_intent=pi_1"),
    ("POST https://api.stripe.com/v1/payment_intents", "", {"id": "pi_1", "status": "requires_capture"},
     "POST https://api.stripe.com/v1/payment_intents/pi_1/cancel"),
    ("POST https://api.stripe.com/v1/refunds", "", {"id": "re_1"}, None),
    ("POST https://slack.com/api/chat.postMessage", {"channel": "#ops"}, {"ok": True, "channel": "C1", "ts": "1.2"},
     'POST https://slack.com/api/chat.delete {"channel": "C1", "ts": "1.2"}'),
    ("POST https://slack.com/api/reactions.add", {"channel": "C1", "timestamp": "1.2", "name": "tada"}, {"ok": True},
     'POST https://slack.com/api/reactions.remove {"channel": "C1", "name": "tada", "timestamp": "1.2"}'),
    ("POST %s/issues" % GH, {"title": "x"}, {"number": 12},
     'PATCH %s/issues/12 {"state": "closed", "state_reason": "not_planned"}' % GH),
    ("POST %s/issues/12/comments" % GH, {"body": "x"}, {"id": 99}, "DELETE %s/issues/comments/99" % GH),
    ("POST %s/labels" % GH, {}, {"name": "needs review/ok"}, "DELETE %s/labels/needs%%20review%%2Fok" % GH),
    ("POST https://api.twilio.com/2010-04-01/Accounts/AC1/Messages.json", "Body=hi", {"sid": "SM1"}, None),
    ("POST https://api.sendgrid.com/v3/mail/send", {}, None, None),
    ("POST https://acme.atlassian.net/rest/api/3/issue", {}, {"id": "10", "key": "AC-1"},
     "DELETE https://acme.atlassian.net/rest/api/3/issue/10"),
    ("POST https://acme.zendesk.com/api/v2/tickets.json", {}, {"ticket": {"id": 5}},
     "DELETE https://acme.zendesk.com/api/v2/tickets/5.json"),
    ("POST https://acme.zendesk.com/api/v2/tickets", {}, {"ticket": {"id": 5}}, "DELETE https://acme.zendesk.com/api/v2/tickets/5"),
    ("POST https://api.trello.com/1/cards?key=${secret:K}&name=Hi&token=${secret:T}", {}, {"id": "c1"},
     "DELETE https://api.trello.com/1/cards/c1?key=${secret:K}&token=${secret:T}"),
    ("POST https://api.notion.com/v1/pages", {}, {"id": "p-1"}, 'PATCH https://api.notion.com/v1/pages/p-1 {"in_trash": true}'),
    ("POST https://api.example.com/things", {}, {"id": 1}, None),
]


def request(call, body, **headers):
    method, url = call.split(" ", 1)
    return {"method": method, "url": url, "body": body, "headers": dict({"Authorization": "Bearer ${secret:K}"}, **headers)}


class Services(unittest.TestCase):
    def test_every_known_way_back(self):
        for call, body, answer, back in KNOWN:
            with self.subTest(call):
                if back is None:
                    with self.assertRaises(services.CannotUndo):
                        services.how_to_undo(request(call, body), answer)
                    continue
                got = services.how_to_undo(request(call, body, **{"Content-Type": "x", "Idempotency-Key": "first"}), answer)
                said = got["body"] if isinstance(got["body"], str) or not got["body"] else json.dumps(got["body"], sort_keys=True)
                self.assertEqual("%s %s %s" % (got["method"], got["url"], said or ""), back + (
                    "" if said else " "), call)
                self.assertEqual(got["headers"]["Authorization"], "Bearer ${secret:K}")
                self.assertNotIn("Idempotency-Key", got["headers"])

    def test_known_before_it_happens(self):
        self.assertEqual(services.outlook(request("POST https://api.twilio.com/2010-04-01/Accounts/A/Messages.json", "")),
                         (False, "a message that was sent can't be called back"))
        self.assertEqual(services.outlook(request("POST https://slack.com/api/chat.postMessage", {})),
                         (True, "delete the message"))
        self.assertIsNone(services.outlook(request("POST https://api.example.com/x", {})))

    def test_repeats_and_references(self):
        self.assertEqual(services.repeat_header("https://api-m.paypal.com/v2/checkout/orders"), "PayPal-Request-Id")
        self.assertEqual(services.repeat_header("https://api.example.com/x"), "Idempotency-Key")
        for url, says in (("https://api.stripe.com/v1/refunds", "won't do it twice"), ("https://api-m.paypal.com/v2/checkout/orders", "for most kinds"), ("https://slack.com/api/chat.postMessage", "look there before"),
                          ("https://api.example.com/x", "look there first")):
            self.assertIn(says, services.about_repeating(url))
        for header in ("Request-Id", "X-Request-ID", "X-GitHub-Request-Id", "x-slack-req-id", "Twilio-Request-Id", "x-amzn-RequestId", "X-Correlation-Id"):
            self.assertEqual(services.reference({"Date": "x", header: "abc"}), "abc", header)
        self.assertEqual(services.reference({"X-GitHub-Request-Id": "b", "Request-Id": "a", "X-Request-Identity": "c"}), "a")
        self.assertIsNone(services.reference({"ETag": "x"}))

    def test_saying_no_with_http_200(self):
        self.assertEqual(services.refused("https://slack.com/api/chat.postMessage", {"ok": False, "error": "not_in_channel"}),
                         "Slack refused it: not_in_channel")
        self.assertIsNone(services.refused("https://slack.com/api/chat.postMessage", {"ok": True}))
        self.assertIsNone(services.refused("https://api.example.com/", {"ok": False}))

    def test_what_an_agent_may_plan(self):
        r = request("POST https://api.example.com/tickets", {})
        plan = services.planned(r, "delete /tickets/{id}?hard=1")
        self.assertEqual(services.how_to_undo(r, {"id": "a/b"}, [plan])["url"], "https://api.example.com/tickets/a%2Fb?hard=1")
        services.planned(r, "DELETE https://api.example.com/tickets/{id}")
        for hostile in ("..", ".", ""):  # an answer can't lead the undo somewhere else
            with self.assertRaises(services.CannotUndo):
                services.how_to_undo(r, {"id": hostile}, [plan])
        self.assertEqual(services.how_to_undo(r, {"id": "../admin?x=1#"}, [plan])["url"],
                         "https://api.example.com/tickets/..%2Fadmin%3Fx%3D1%23?hard=1")
        for bad in ("DELETE https://evil.example/tickets/{id}", "GET /tickets/{id}", "/tickets/{id}", "DELETE", ""):
            with self.assertRaises(ValueError, msg=bad):
                services.planned(r, bad)

    def test_headers_that_only_name_a_secret_are_kept(self):
        for kept in ("Bearer ${secret:K}", "${secret:K}"):
            self.assertTrue(keepable("Authorization", kept))
        for dropped in ("Bearer sk-live-1", "Bearer ${secret:K}-and-more", "Basic abc"):
            self.assertFalse(keepable("Authorization", dropped))
        self.assertTrue(keepable("X-Version", "3"))


class OnTheReviewPage(RehearseCase):
    def more_env(self):
        rules = os.path.join(self.tmp, "undo.json")
        with open(rules, "w", encoding="utf-8") as f:
            json.dump([{"request": "POST http://127.0.0.1/other", "never": "nobody can"},
                       {"tool": "create_note", "undo": "delete_note", "args": {"id": "{id}"}, "what": "delete the note"}], f)
        self.rules = rules
        return {"SHOP_KEY": "sk-very-secret"}

    def start(self, extra=()):
        super().start(["--secret", "SHOP_KEY@127.0.0.1", "--undo", self.rules] + list(extra))

    def undo(self, *ns):
        ids = {u["n"]: u["id"] for u in self.changes()["units"]}
        return self.api_call("/api/undo", {"ids": [ids[n] for n in ns]})

    def receipt(self):
        with open(os.path.join(self.info["dir"], "receipt.txt"), encoding="utf-8") as f:
            return f.read()

    def test_requests_and_files_go_back(self):
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "a"},
                               headers={"Authorization": "Bearer ${secret:SHOP_KEY}"}, undo="DELETE /tickets/{id}"))
        self.ok("edit_file", path="notes.txt", old_text="line one", new_text="see %s.url" % t)
        self.ok("write_file", path="new.txt", content="new\n")
        self.ok("send_email", to="ada@example.com", subject="Hi", body="x")
        self.assertEqual([u["undo"].get("what") or u["undo"]["why"] for u in self.changes()["units"]],
                         ["DELETE /tickets/{id}", "put back what was there", "remove the file",
                          "an email that was sent can't be called back"])
        self.assertEqual(len(self.apply()["applied"]), 4)
        self.assertEqual(self.unit(1)["reference"], "req_500")
        self.assertIn("[req_500]", self.receipt())
        self.assertEqual(self.unit(1)["undo"], {"can": True, "what": "as the agent planned",
                                                "how": "DELETE %s/tickets/500" % self.api.url, "used_by": [2]})
        self.assertEqual(self.undo(4)["stopped"]["error"], "an email that was sent can't be called back")

        report = self.undo(1, 2, 3)
        self.assertEqual((len(report["undone"]), report["stopped"]), (3, None), report)
        self.assertEqual(self.api.tickets, {})
        back = self.api.writes()[-1]
        self.assertEqual((back["method"], back["path"], back["headers"]["Authorization"]),
                         ("DELETE", "/tickets/500", "Bearer sk-very-secret"))
        self.assertTrue(back["headers"]["Idempotency-Key"].endswith("-undo"))
        with open(os.path.join(self.ws, "notes.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "line one\nline two\n")
        self.assertFalse(os.path.exists(os.path.join(self.ws, "new.txt")))

        self.assertEqual(self.undo(1, 2, 3), {"undone": [], "stopped": None})  # once is enough
        self.assertEqual(len([r for r in self.api.writes() if r["method"] == "DELETE"]), 1)
        self.assertIn("undone", self.unit(1)["undo"])
        self.assertEqual(self.receipt().count(" undo "), 3)
        with open(os.path.join(self.info["dir"], "state.json"), encoding="utf-8") as f:
            self.assertNotIn("sk-very-secret", f.read())

    @unittest.skipIf(os.name == "nt", "making links needs special rights on Windows")
    def test_nothing_is_undone_through_a_link_that_was_not_there(self):
        self.ok("write_file", path="docs/new.txt", content="new\n")
        self.apply()
        away = os.path.join(self.tmp, "away")
        os.rename(os.path.join(self.ws, "docs"), away)
        os.symlink(away, os.path.join(self.ws, "docs"))
        self.assertIn("leads outside the workspace", self.undo(1)["stopped"]["error"])
        self.assertTrue(os.path.exists(os.path.join(away, "new.txt")))

    def test_what_someone_changed_since_is_left_alone(self):
        self.ok("write_file", path="notes.txt", content="the agent's version\n")
        self.apply()
        with open(os.path.join(self.ws, "notes.txt"), "a", encoding="utf-8") as f:
            f.write("a person added this\n")
        self.assertEqual(self.unit(1)["undo"], {"can": False, "why": "the file has changed since"})
        self.assertEqual(self.undo(1)["undone"], [])
        with open(os.path.join(self.ws, "notes.txt"), encoding="utf-8") as f:
            self.assertIn("a person added this", f.read())

    def test_latest_first_and_stopping_at_trouble(self):
        for title in ("one", "locked", "three"):
            self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": title},
                    undo="DELETE /tickets/{id}")
        self.apply()
        report = self.undo(1, 2, 3)
        self.assertEqual((len(report["undone"]), report["stopped"]["n"]), (1, 2))
        self.assertIn("HTTP 409", report["stopped"]["error"])
        self.assertEqual(sorted(self.api.tickets), ["500", "501"])
        self.assertIn("it didn't work", self.receipt())
        del self.api.tickets["500"]  # someone deleted it by hand: that is what undoing it would do
        self.assertEqual(len(self.undo(1)["undone"]), 1)

    def test_an_approval_that_stops_partway_can_be_taken_back(self):
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "a"},
                               undo="DELETE /tickets/{id}"))
        self.ok("write_file", path="link.txt", content="see %s.url\n" % t)
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={}, when="%s.id == 0" % t)
        self.ok("send_email", to="ada@example.com", subject="Hi", body="x")
        self.ok("http_request", method="POST", url=self.api.url + "/fail", body={})
        report = self.apply()
        self.assertEqual(report["stopped"]["n"], 5)
        partway = self.changes()["partway"]
        self.assertEqual((partway["stopped"], [u["n"] for u in self.changes()["units"] if u["id"] in partway["ids"]]),
                         (5, [1, 2, 4]))  # not the one that was skipped
        self.assertEqual(self.unit(1)["undo"]["used_by"], [2])
        self.assertEqual(self.undo(1, 2)["stopped"], None)
        self.assertEqual(self.api.tickets, {})
        self.assertFalse(os.path.exists(os.path.join(self.ws, "link.txt")))
        self.assertEqual(len(self.changes()["partway"]["ids"]), 1)  # the email is still out there
        self.assertEqual(self.api_call("/api/undo", {"keep": True}), {"kept": True})
        self.assertIsNone(self.changes()["partway"])

    def test_what_used_an_undone_result_does_not_go_out(self):
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "a"}, undo="DELETE /tickets/{id}"))
        self.ok("send_email", to="ada@example.com", subject="Your ticket", body="Follow it: %s.url" % t)
        self.ok("write_file", path="other.txt", content="unrelated\n")
        self.apply([1])
        self.undo(1)
        report = self.api_call("/api/apply", {"ids": ["u2", "u3"], "force": ["u2", "u3"]})
        self.assertEqual((report["applied"], list(report["problems"]["units"])), ([], ["u2"]))
        self.assertIn("It uses the result of #1, which was undone", report["problems"]["units"]["u2"]["message"])
        self.assertEqual(self.api_call("/api/whatif", {"assume": {}})["outcome"][0]["why"], "it uses the result of #1, which was undone")
        text, err = self.tool("send_email", to="b@example.com", subject="x", body="%s.url" % t)
        self.assertTrue(err)
        self.assertIn("which the user has undone", text)
        self.assertEqual(self.smtp.messages, [])
        self.assertEqual(len(self.apply([3])["applied"]), 1)

    def test_a_typed_password_is_not_kept_so_it_cannot_be_reused(self):
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={}, undo="DELETE /tickets/{id}",
                headers={"Authorization": "Bearer typed-in-by-the-agent"})
        self.apply()
        why = self.unit(1)["undo"]["why"]
        self.assertIn("Rehearse doesn't keep those. By hand: DELETE", why)
        self.assertNotIn("typed-in", why)

    def test_a_refusal_can_be_retried_and_an_unclear_answer_is_never_done_twice(self):
        self.ok("http_request", method="POST", url=self.api.url + "/pay", body={"amount": 5})
        keys = lambda: [r["headers"]["Idempotency-Key"][-4:] for r in self.api.requests if r["path"] == "/pay"]  # noqa: E731
        self.api.card = 402
        self.assertIn("card problem 402", self.apply()["stopped"]["error"])
        self.api.card = 500
        self.assertIn("card problem 500", self.apply()["stopped"]["error"])  # a new key, so a new answer
        self.api.card = 200  # the server error may have gone through, so the key stays: the service knows what happened
        self.assertIn("card problem 500", self.apply()["stopped"]["error"])
        self.assertEqual([k.endswith("-u1") for k in keys()], [True, False, False])
        self.assertEqual(keys()[1], keys()[2])

    def test_the_same_goes_for_taking_it_back(self):
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={"title": "a"}, undo="POST /pay")
        self.apply()
        self.api.card = 402
        self.assertIn("card problem 402", self.undo(1)["stopped"]["error"])
        self.api.card = 500
        self.assertRegex(self.undo(1)["stopped"]["error"], r"card problem 500[\s\S]*may or may not have undone it")
        self.api.card = 200  # the refund may have gone through, so it isn't asked for a second time
        self.assertIn("card problem 500", self.undo(1)["stopped"]["error"])
        keys = [r["headers"]["Idempotency-Key"] for r in self.api.requests if r["path"] == "/pay"]
        self.assertEqual([k.rsplit("-u1-", 1)[1] for k in keys], ["undo", "undo-2", "undo-2"])
        self.api.by_key[keys[2]] = 200  # what the service would say then, knowing that it did
        self.assertEqual((len(self.undo(1)["undone"]), self.unit(1)["undo"]["can"]), (1, False))

    def test_a_wrong_plan_is_refused_while_the_agent_can_fix_it(self):
        text, err = self.tool("http_request", method="POST", url=self.api.url + "/tickets", undo="DELETE https://evil.example/")
        self.assertTrue(err)
        self.assertIn("same site", text)
        self.assertEqual(self.changes()["units"], [])

    def test_nothing_is_undone_without_the_page_key(self):
        self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={}, undo="DELETE /tickets/{id}")
        self.apply()
        code, _ = self.api_call("/api/undo", {"ids": [self.unit(1)["id"]]}, headers={"X-Rehearse-Key": "wrong"}, raw=True)
        self.assertEqual((code, len(self.api.tickets)), (403, 1))


class ByComment(GitHubFlow):
    def test_undo_from_a_pull_request(self):
        rule = services.planned({"method": "POST", "url": self.api.url + "/tickets"}, "DELETE /tickets/{id}")
        with mock.patch.dict(services.SERVICES, {"127.0.0.1": ("Test", [rule])}):
            self.publish()
            self.assertRegex(self.fake.changeset_comment()["body"], r"`/rehearse undo 1` would take it back: `[^`]+`\.")
            self.assertIn("It can't be undone afterwards: an email that was sent", self.fake.changeset_comment()["body"])
            self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0)
            self.assertIn("`/rehearse undo 1` would take it back: `DELETE %s/tickets/500`." % self.api.url, self.fake.changeset_comment()["body"])
            self.assertIn("It can't be undone: an email that was sent", self.fake.changeset_comment()["body"])
            self.assertEqual(self.comment_event("mallory", "/rehearse undo 1"), 1)
            self.assertEqual(len(self.api.tickets), 1)
            self.assertEqual(self.comment_event("alice", "/rehearse undo"), 1)
            self.assertIn("Say which changes", self.fake.comments[7][-1]["body"])
            self.assertEqual(self.comment_event("alice", "/rehearse undo 1 3"), 0, self.fake.comments[7][-1]["body"])
            self.assertIn("↩️ Undid #3, #1.", seen(self.fake.comments[7][-1]["body"]))
            self.assertEqual(self.api.tickets, {})
            self.assertEqual(self.branch_file("notes.txt"), "line one\n")
            self.assertIn("~~ undone", self.fake.changeset_comment()["body"])
            self.assertEqual(self.comment_event("alice", "/rehearse undo 2"), 1)
            self.assertIn("#2 can't be undone here: an email that was sent can't be called back",
                          seen(self.fake.comments[7][-1]["body"]))
            self.assertEqual(self.comment_event("alice", "/rehearse undo 1 3"), 1)
            self.assertIn("#1, #3 were undone already.", seen(self.fake.comments[7][-1]["body"]))

    def test_undo_all_takes_back_what_it_can(self):
        """An email that was sent can't be taken back. The rest still can."""
        rule = services.planned({"method": "POST", "url": self.api.url + "/tickets"}, "DELETE /tickets/{id}")
        with mock.patch.dict(services.SERVICES, {"127.0.0.1": ("Test", [rule])}):
            self.publish()
            self.assertEqual(self.comment_event("alice", "/rehearse undo all"), 1)
            self.assertIn("Nothing here has happened yet", self.fake.comments[7][-1]["body"])
            self.assertEqual(self.comment_event("alice", "/rehearse apply"), 0)
            self.assertEqual(self.comment_event("alice", "/rehearse undo all"), 0, self.fake.comments[7][-1]["body"])
            said = seen(self.fake.comments[7][-1]["body"])
            self.assertIn("↩️ Undid #6, #3, #1.\n#2 stays as it is: an email that was sent can't be called back.\n"
                          "#4 stays as it is: a database change that was committed can't be taken back by itself.", said)
            self.assertEqual((self.api.tickets, self.branch_file("notes.txt")), ({}, "line one\n"))
            self.assertNotIn("unrelated.txt", git(self.remote, "ls-tree", "--name-only", "feature"))
            self.assertEqual(self.comment_event("alice", "/rehearse undo all"), 1)  # only what can't be undone is left
            self.assertNotIn("Undid", self.fake.comments[7][-1]["body"])
            self.assertIn("#2 stays as it is", seen(self.fake.comments[7][-1]["body"]))


for name in [n for n in dir(GitHubFlow) if n.startswith("test_")]:
    if name not in ByComment.__dict__:
        setattr(ByComment, name, None)  # those run in test_github
del GitHubFlow

if __name__ == "__main__":
    unittest.main()
