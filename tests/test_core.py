import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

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
        from unittest import mock
        from rehearse import core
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
