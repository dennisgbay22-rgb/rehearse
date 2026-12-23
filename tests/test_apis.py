"""Requests checked against the service's own description, before anyone is asked to approve them."""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest

from helpers import ROOT, RehearseCase

sys.path.insert(0, ROOT)

from rehearse.apis import Apis, Description  # noqa: E402
from rehearse.schema import sample, shape, validate  # noqa: E402

SHOP = {
    "openapi": "3.0.3", "info": {"title": "The shop"},
    "servers": [{"url": "https://{region}.shop.test/v1", "variables": {"region": {"default": "eu"}}}],
    "paths": {
        "/tickets": {"get": {"responses": {}}, "post": {
            "parameters": [{"name": "team", "in": "query", "required": True, "schema": {"type": "integer"}}],
            "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/NewTicket"}}}},
            "responses": {"default": {}, "201": {"$ref": "#/components/responses/Ticket"}}}},
        "/tickets/{id}": {"parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                          "patch": {"responses": {}}, "delete": {"responses": {"204": {}}}},
        "/tickets/latest": {"patch": {"responses": {}}},
        "/files/{path}": {"put": {"responses": {}}},
        "/charges": {"post": {"requestBody": {"required": True, "content": {"application/x-www-form-urlencoded": {"schema": {
            "type": "object", "required": ["amount"], "additionalProperties": False,
            "properties": {"amount": {"type": "integer"}, "metadata": {"type": "object"},
                           "reason": {"type": "string", "enum": ["duplicate", "fraudulent"]}}}}}}, "responses": {}}}},
    "components": {
        "responses": {"Ticket": {"content": {"application/json; charset=utf-8": {"schema": {"allOf": [
            {"$ref": "#/components/schemas/NewTicket"}, {"type": "object", "properties": {
                "id": {"type": "integer", "readOnly": True}, "url": {"type": "string"},
                "owner": {"type": "object", "properties": {"email": {"type": "string"}}},
                "extra": {"type": "object", "additionalProperties": True, "properties": {"a": {"type": "string"}}},
                "tags": {"type": "array", "items": {"type": "object", "properties": {"name": {"type": "string"}}}}}}]}}}}},
        "schemas": {"NewTicket": {"type": "object", "required": ["title", "id"], "properties": {
            "id": {"type": "integer", "readOnly": True}, "title": {"type": "string", "maxLength": 20},
            "due": {"type": "string", "nullable": True}, "priority": {"type": "integer", "minimum": 0, "exclusiveMinimum": True},
            "parent": {"$ref": "#/components/schemas/NewTicket"}}}}},
}
T = "rh-k3j7xq2a"


def check(method, path, body=None, headers=None):
    d = Description(SHOP)
    req = {"method": method, "url": "https://eu.shop.test" + path, "body": body, "headers": headers or {}}
    import urllib.parse
    return d.check(req, d.path_in(urllib.parse.urlsplit(req["url"])))


class Checking(unittest.TestCase):
    def test_whose_request_it_is(self):
        import urllib.parse
        d = Description(SHOP)
        for url, path in (("https://eu.shop.test/v1/tickets?x=1", "/tickets"), ("https://eu.shop.test/v1", "/"),
                          ("https://eu.shop.test/v10/tickets", None), ("https://other.test/v1/tickets", None)):
            self.assertEqual(d.path_in(urllib.parse.urlsplit(url)), path, url)

    def test_what_is_wrong(self):
        ok = {"title": "Broken door"}
        for method, path, body, headers, says in (
                ("POST", "/v1/tickets?team=3", ok, None, None),
                ("POST", "/v1/tickets?team=%s.id" % T, {"title": T}, None, None),
                ("POST", "/v1/tickets?team=3", json.dumps(ok), {"Content-Type": "application/json"}, None),
                ("POST", "/v1/tickets?team=3", {"title": "x", "due": None, "priority": 1}, None, None),
                ("POST", "/v1/tikets", ok, None, "eu.shop.test has no /tikets. Close to it: /tickets"),
                ("PUT", "/v1/tickets", ok, None, "eu.shop.test doesn't take PUT on /tickets, only GET, POST"),
                ("POST", "/v1/tickets", ok, None, "it needs team in the address, after the ?"),
                ("POST", "/v1/tickets?team=blue", ok, None, "team must be a whole number, not blue"),
                ("POST", "/v1/tickets?team=3", {}, None, "the body needs title"),
                ("POST", "/v1/tickets?team=3", None, None, "it needs a body"),
                ("POST", "/v1/tickets?team=3", {"title": 5}, None, "title must be string, not integer"),
                ("POST", "/v1/tickets?team=3", {"title": "x", "parent": {"title": 5}}, None, "parent.title must be string"),
                ("DELETE", "/v1/tickets/seven", None, None, "id must be a whole number, not seven"),
                ("DELETE", "/v1/tickets/%s.id" % T, None, None, None),
                ("PATCH", "/v1/tickets/latest", None, None, None),
                ("PUT", "/v1/files/a/b%20c/d.txt", None, None, None),
                ("POST", "/v1/charges", {"amount": 5}, None, "it takes form fields, not JSON"),
                ("POST", "/v1/charges", "metadata[a]=1", {"Content-Type": "application/x-www-form-urlencoded"}, "the body needs amount"),
                ("POST", "/v1/charges", "amount=10.50", {"Content-Type": "application/x-www-form-urlencoded"}, "amount must be a whole number, not 10.50"),
                ("POST", "/v1/charges", "amount=%s.id" % T, {"Content-Type": "application/x-www-form-urlencoded"}, None),
                ("POST", "/v1/charges", "amount=", {"Content-Type": "application/x-www-form-urlencoded"}, None),  # how some services take a value away
                ("POST", "/v1/charges", "amount=5&metadata[a]=1", {"Content-Type": "application/x-www-form-urlencoded"}, None)):
            wrong = check(method, path, body, headers)[0]
            self.assertIn(says, "; ".join(wrong)) if says else self.assertEqual(wrong, [], (method, path, body))

    def test_what_may_be_refused(self):
        self.assertEqual(check("POST", "/v1/tickets?team=3", {"title": "x" * 30})[1], ["title is longer than 20 characters"])
        self.assertEqual(check("POST", "/v1/charges", "amount=5&curency=eur", {"Content-Type": "application/x-www-form-urlencoded"})[1],
                         ["curency is not an allowed field"])
        self.assertEqual(check("POST", "/v1/charges", "amount=5&reason=bored", {"Content-Type": "application/x-www-form-urlencoded"})[1],
                         ["reason must be one of 'duplicate', 'fraudulent'"])

    def test_the_shape_of_the_answer(self):
        form = check("POST", "/v1/tickets?team=3", {"title": "x"})[2]
        self.assertEqual((form["id"], form["owner"], form["tags"], form["extra"]["*"]),
                         ("integer", {"email": "string"}, [{"name": "string"}], "any"))
        self.assertEqual(sample({"id": "integer", "tags": [{"name": "string"}]}), {"id": 1, "tags": [{"name": "text"}]})
        self.assertIsNone(shape(None))
        self.assertIsNone(shape({"type": "object"}))

    def test_openapi_ways_of_saying_things(self):
        self.assertEqual(validate(None, {"type": "string", "nullable": True}), [])
        self.assertEqual(validate(0.5, {"type": "number", "minimum": 0, "exclusiveMinimum": True}), [])
        self.assertEqual(validate({}, {"properties": {"id": {"readOnly": True}}, "required": ["id"]}), [])


class OneThatCannotBeUsed(unittest.TestCase):
    def test_it_is_noticed_at_the_start(self):
        """Not at the first request, with the agent in the middle of its work."""
        tmp = tempfile.mkdtemp(prefix="rehearse-api-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        for name, text, says in (("old.json", '{"swagger": "2.0"}', "an older kind of description (Swagger 2.0)"), ("other.json", "{}", "isn't an OpenAPI 3"),
                                 ("nowhere.json", '{"openapi": "3.1.0"}', "doesn't say where the service is"), ("missing.json", None, "can't read"),
                                 ("picture.json", b"\x89PNG\xff", "can't read"), ("words.json", "- a\n b: [", "")):
            path = os.path.join(tmp, name)
            if text is not None:
                with open(path, "wb") as f:
                    f.write(text if isinstance(text, bytes) else text.encode())
            with self.assertRaises(SystemExit) as e:
                Apis([path])
            self.assertIn(says, str(e.exception))
            self.assertIn(name, str(e.exception))
        with open(os.path.join(tmp, "shop.json"), "w", encoding="utf-8-sig") as f:  # as some Windows programs save it
            json.dump(SHOP, f)
        self.assertEqual(len(Apis([os.path.join(tmp, "shop.json")]).known), 1)

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "PyYAML isn't installed")
    def test_yaml(self):
        """With a date and a lone "=", as Zendesk's own description has them."""
        with tempfile.TemporaryDirectory(prefix="rehearse-api-") as tmp:
            with open(os.path.join(tmp, "shop.yaml"), "w", encoding="utf-8") as f:
                f.write("openapi: 3.0.3\nservers:\n  - url: https://eu.shop.test\npaths:\n  /x:\n    post:\n      parameters:\n"
                        "        - {name: op, in: query, schema: {type: string, enum: [=, 2020-01-01]}}\n")
            d, = Apis([os.path.join(tmp, "shop.yaml")]).known
            self.assertEqual(d.check({"method": "POST", "url": "https://eu.shop.test/x?op=2020-01-01"}, "/x")[:2], ([], []))
            self.assertEqual(d.check({"method": "POST", "url": "https://eu.shop.test/x?op=no"}, "/x")[1], ["op must be one of '=', '2020-01-01'"])


class WhileRehearsing(RehearseCase):
    def start(self, extra=()):
        path = os.path.join(self.tmp, "shop.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(SHOP, f)
        super().start(["--api", "%s/v1=%s" % (self.api.url, path)] + list(extra))

    def test_the_agent_hears_about_it_at_once(self):
        text, err = self.tool("http_request", method="POST", url=self.api.url + "/v1/tikets", body={"title": "x"})
        self.assertTrue(err)
        self.assertIn("Close to it: /tickets", text)
        self.assertEqual(self.changes()["units"], [])
        self.assertIn("#1", self.ok("http_request", method="POST", url=self.api.url + "/elsewhere", body={}))  # not described
        self.ok("http_request", method="POST", url=self.api.url + "/v1/tikets", body={"title": "x"})  # it insists
        self.assertIn("has no /tikets", self.unit(2)["doubts"][0])
        self.assertTrue(self.tool("http_request", method="POST", url=self.api.url + "/v1/tikets", body={"title": "y"})[1])

    def test_a_field_the_answer_does_not_have(self):
        said = self.ok("http_request", method="POST", url=self.api.url + "/v1/tickets?team=3", body={"title": "x"})
        t = self.token(said)
        self.assertIn("%s.owner" % t, said)
        for fine in (".id", ".url", ".owner.email", ".tags.4.name", ".extra.anything", "._status", ""):
            self.ok("write_file", path="ok.txt", content="%s%s" % (t, fine))
        text, err = self.tool("write_file", path="a.txt", content="see %s.html_link" % t)
        self.assertTrue(err)
        self.assertIn("#1's answer is described without .html_link. It has: due, extra, id, owner", text)
        self.assertIn("make the same call again", text)
        self.ok("write_file", path="a.txt", content="see %s.html_link" % t)  # the agent insists, and the person is told
        self.assertIn("without .html_link", next(u for u in self.changes()["units"] if u["title"].endswith("a.txt"))["doubts"][0])

    def test_other_servers_tools_too(self):
        t = self.token(self.ok("create_issue", title="A"))
        text, err = self.tool("send_email", to="a@example.com", subject="x", body="#%s.nummer" % t)
        self.assertTrue(err)
        self.assertIn("It has: html_url, id, number", text)
        self.ok("send_email", to="a@example.com", subject="x", body="#%s.number %s.url" % (t, t))


if __name__ == "__main__":
    unittest.main()
