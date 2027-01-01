import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rehearse import core  # noqa: E402
from rehearse.applying import differences  # noqa: E402
from rehearse.core import (TOKEN_RE, bases_in, fill_email, fill_request, fill_sql, lookup, new_token,  # noqa: E402
                           substitute)

T = "rh-abcdefgh"


def resolver(results):
    def resolve(ref):
        base, _, rest = ref.partition(".")
        if base not in results:
            return False, None
        return lookup(results[base], [p for p in rest.split(".") if p])
    return resolve


class References(unittest.TestCase):
    def test_tokens_are_found_and_unique(self):
        toks = {new_token() for _ in range(2000)}
        self.assertEqual(len(toks), 2000)
        for t in list(toks)[:50]:
            self.assertEqual(TOKEN_RE.fullmatch(t).group(0), t)
        self.assertEqual(bases_in({"a": ["see %s.url and %s" % (T, T)], T + ".id": 1}), {T})

    def test_a_whole_value_keeps_its_type_and_text_is_filled_in(self):
        r = resolver({T: {"id": 7, "url": "https://x.test/t/7"}})
        out, missing = substitute({"ticket": T + ".id", "n": [T], "msg": "see %s.url now" % T}, r)
        self.assertEqual(out, {"ticket": 7, "n": [7], "msg": "see https://x.test/t/7 now"})
        self.assertEqual(missing, [])
        out, missing = substitute("also %s.nope" % T, r)
        self.assertEqual(missing, [T + ".nope"])

    def test_lookup_follows_one_wrapper_and_url_aliases(self):
        res = {"data": {"number": 12, "html_url": "https://h/12"}}
        self.assertEqual(lookup(res, []), (True, 12))
        self.assertEqual(lookup(res, ["url"]), (True, "https://h/12"))
        self.assertEqual(lookup(res, ["Number"]), (True, 12))
        self.assertEqual(lookup({"items": [{"id": 3}]}, ["items", "0", "id"]), (True, 3))
        self.assertEqual(lookup("plain-id-5", []), (True, "plain-id-5"))
        self.assertFalse(lookup({"a": 1}, ["b"])[0])

    def test_values_are_escaped_for_where_they_sit(self):
        r = resolver({T: {"id": 5, "name": "O'Brien & Co", "url": "https://x.test/a?b=1&c=2"}})
        sql, params, missing = fill_sql({"sql": "UPDATE t SET who = '%s.name' WHERE id = ?" % T,
                                         "params": [T + ".id"]}, r)
        self.assertEqual(sql, "UPDATE t SET who = 'O''Brien & Co' WHERE id = ?")
        self.assertEqual(params, [5])
        req, missing = fill_request({"method": "POST", "url": "https://api.test/x?next=%s.url" % T,
                                     "headers": {"Content-Type": "application/x-www-form-urlencoded",
                                                 "X-Note": "Injected?\r\n%s.name" % T},
                                     "body": "who=%s.name" % T}, r)
        self.assertEqual(req["url"], "https://api.test/x?next=https://x.test/a%3Fb%3D1%26c%3D2")
        self.assertEqual(req["body"], "who=O%27Brien+%26+Co")
        self.assertEqual(req["headers"]["X-Note"], "Injected?\r\nO'Brien & Co")  # the agent's own text is kept
        req, _ = fill_request({"method": "POST", "url": "https://api.test/", "headers": {
            "Content-Type": "application/json"}, "body": '{"who": "%s.name says \\"hi\\""}' % T}, r)
        self.assertEqual(req["body"], '{"who": "O\'Brien & Co says \\"hi\\""}')
        msg, _ = fill_email({"to": ["%s.name@x.test" % T], "cc": [], "bcc": [], "subject": "Re\n%s.name" % T,
                             "body": "Dear %s.name,\n" % T}, r)
        self.assertEqual(msg["subject"], "Re O'Brien & Co")
        self.assertEqual(msg["body"], "Dear O'Brien & Co,\n")


class ValuesInStatements(unittest.TestCase):
    """A real value stays one value where its placeholder stands, whatever is in it."""
    NASTY = "x'); DROP TABLE x; -- \\' OR '1'='1' */ \n $$ \" ` ]"

    def fill(self, sql, value, postgres=False):
        return fill_sql({"sql": sql.replace("§", T + ".v")}, resolver({T: {"v": value}}), postgres)[0]

    def test_on_its_own_it_becomes_a_number_null_or_a_text(self):
        for value, plain, pg in ((5, "5", "5"), (-3, "(-3)", "(-3)"), (2.5, "2.5", "2.5"), (True, "1", "TRUE"), (False, "0", "FALSE"),
                                 (None, "NULL", "NULL"), ("Ada", "'Ada'", "'Ada'"), ("it's", "'it''s'", "'it''s'"), (float("inf"), "'inf'", "'inf'"),
                                 ("1; DELETE", "'1; DELETE'", "'1; DELETE'"), ({"a": "b'c"}, "'{\"a\": \"b''c\"}'", "'{\"a\": \"b''c\"}'")):
            self.assertEqual(self.fill("SELECT 5-§, 1", value), "SELECT 5-%s, 1" % plain)
            self.assertEqual(self.fill("SELECT 5-§, 1", value, True), "SELECT 5-%s, 1" % pg)

    def test_in_a_text_a_name_or_a_comment(self):
        for sql, value, out in (("SELECT 'a § b'", "it's", "SELECT 'a it''s b'"), ('SELECT "§"', 'a"b', 'SELECT "a""b"'), ("SELECT `§`", "a`b", "SELECT `a``b`"),
                                ("SELECT 1 -- §\n", "a\nx", "SELECT 1 -- a x\n"), ("/* § */ SELECT 1", "*/ x /*", "/*   x   */ SELECT 1"),
                                ("SELECT 'it''s §'", "'", "SELECT 'it''s '''")):
            self.assertEqual(self.fill(sql, value), out)
        self.assertEqual(self.fill(r"SELECT E'a\' §'", r"\' OR 1", True), r"SELECT E'a\' \\'' OR 1'")
        self.assertEqual(self.fill("SELECT '§'", "\\'", True), "SELECT '\\'''")
        self.assertEqual(self.fill("/* a /* b */ § */ SELECT 1", "*/ x", True), "/* a /* b */   x */ SELECT 1")
        self.assertEqual(self.fill("SELECT $1, §", 5, True), "SELECT $1, 5")

    def test_where_it_cannot_stand(self):
        for sql, postgres in (("SELECT 'open §", False), ('SELECT "open §', False), ("SELECT [§]", False), ("SELECT [open §", False), ("SELECT 'open §", True),
                              ("DO $$ BEGIN §; END $$", True), ("SELECT $a$ open §", True)):
            with self.assertRaises(ValueError, msg=sql):
                self.fill(sql, "x", postgres)
        self.assertEqual(self.fill("SELECT ARRAY[§]", 5, True), "SELECT ARRAY[5]")
        self.assertEqual(self.fill("SELECT [a], '§'", "x"), "SELECT [a], 'x'")

    def test_sqlite_reads_every_value_back_as_it_was(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE t (v TEXT)")
        for value in (self.NASTY, "", "ü 名前 \U0001f468", "5", "null"):
            self.assertEqual(conn.execute(self.fill("SELECT §, '§' -- §\n, /* § */ 'é' FROM (SELECT 1)", value)).fetchall(), [(value, value, "é")])
        self.assertEqual(conn.execute("SELECT count(*) FROM sqlite_master").fetchall(), [(1,)])


class Differences(unittest.TestCase):
    def test_fields_that_change_on_their_own_are_ignored(self):
        old = {"balance": 100, "time": 1, "items": [1, 2]}
        a = {"balance": 100, "time": 50, "items": [1, 2]}
        b = {"balance": 100, "time": 51, "items": [1, 2]}
        self.assertEqual(differences(old, a, b), [])
        a2, b2 = dict(a, balance=50), dict(b, balance=50)
        self.assertEqual(differences(old, a2, b2), [["balance", "100", "50"]])
        self.assertEqual(differences(old, dict(a, items=[1]), dict(b, items=[1])), [["items", "2 items", "1 items"]])

    def test_text_lines_that_rotate_are_ignored(self):
        old = "title\ntoken: aaa\nprice: 12\n"
        a, b = "title\ntoken: bbb\nprice: 12\n", "title\ntoken: ccc\nprice: 12\n"
        self.assertEqual(differences(old, a, b), [])
        a, b = "title\ntoken: bbb\nprice: 15\n", "title\ntoken: ccc\nprice: 15\n"
        found = differences(old, a, b)
        self.assertEqual(len(found), 1)
        self.assertIn("price: 15", found[0][2])

    def test_a_later_read_shows_what_two_quick_reads_missed(self):
        old = {"balance": 100, "now": 1000, "items": [{"seen": 1}], "page": "a\nupdated 1000\nz\n"}
        a = {"balance": 100, "now": 1005, "items": [{"seen": 7}], "page": "a\nupdated 1005\nz\n"}
        later = {"balance": 100, "now": 1006, "items": [{"seen": 8}], "page": "a\nupdated 1006\nz\n"}
        self.assertEqual(len(differences(old, a, dict(a))), 3)  # two quick reads agree on the clock
        self.assertEqual(differences(old, a, dict(a), later), [])  # a later look shows it changes on its own
        moved = dict(a, balance=50)
        self.assertEqual(differences(old, moved, dict(moved), dict(later, balance=50)), [["balance", "100", "50"]])


class SomebodyElseHasTheFileInHand(unittest.TestCase):
    """Windows refuses to replace a file while another program reads it. On GitHub's computer that stopped the alerts on 1 January 2027: one thread
    looked at the list of phones in the very moment in which another one wrote it."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="rehearse-test-")
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.path = os.path.join(self.folder, "phones.json")

    def refusing(self, do, times):
        """do, but it is refused so many times first, as Windows refuses it."""
        self.asked = 0

        def maybe(*args):
            self.asked += 1
            if self.asked <= times:
                raise PermissionError(13, "Access is denied")
            return do(*args)
        return maybe

    def test_on_windows_it_waits_a_moment(self):
        core.atomic_write(self.path, b"old")
        with mock.patch.object(core, "WINDOWS", True), mock.patch.object(core.os, "replace", self.refusing(os.replace, 5)):
            core.atomic_write(self.path, b"new")
        self.assertEqual((core.patiently(open, self.path, "rb").read(), os.listdir(self.folder), self.asked), (b"new", ["phones.json"], 6))

    def test_what_stays_refused_is_told(self):
        for windows, often in ((True, 3), (False, 1)):  # nowhere else does a refusal go away by itself
            with mock.patch.object(core, "WINDOWS", windows), self.assertRaises(PermissionError):
                core.patiently(self.refusing(len, 10 ** 9), "x", seconds=0.1)
            self.assertTrue(self.asked == 1 if often == 1 else self.asked >= often, self.asked)

    def test_one_reads_while_another_writes(self):
        """For real, and on Windows in earnest."""
        core.atomic_write(self.path, b"0" * 2000)
        over, torn = threading.Event(), []

        def read():
            while not over.is_set():
                with core.patiently(open, self.path, "rb") as f:
                    found = f.read()
                if len(found) != 2000 or len(set(found)) != 1:
                    torn.append(found)
                time.sleep(0.0005)
        readers = [threading.Thread(target=read) for _ in range(3)]
        for r in readers:
            r.start()
        try:
            for n in range(300):
                core.atomic_write(self.path, str(n % 10).encode() * 2000)
        finally:
            over.set()
            for r in readers:
                r.join()
        self.assertEqual((torn, os.listdir(self.folder)), ([], ["phones.json"]))


class TrustedCertificates(unittest.TestCase):
    def test_certificates_are_always_checked(self):
        import ssl
        from rehearse.core import tls_context
        ctx = tls_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_a_python_that_trusts_nothing_uses_the_systems_own_list(self):
        import importlib.util
        import ssl
        if not any(os.path.isfile(p) for p in core.CA_FILES) and importlib.util.find_spec("certifi") is None:
            self.skipTest("this system keeps its certificates elsewhere (on Windows, in the certificate store)")
        bare = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # what python.org's Python on a Mac starts with
        self.assertEqual(bare.cert_store_stats()["x509_ca"], 0)
        with mock.patch("ssl.create_default_context", return_value=bare):
            ctx = core.tls_context()
        self.assertGreater(ctx.cert_store_stats()["x509_ca"], 0)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)


if __name__ == "__main__":
    unittest.main()
