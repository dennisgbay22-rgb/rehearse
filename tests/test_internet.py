"""Real encrypted web services: reads and writes through Rehearse over HTTPS, with certificate checks on.

Runs only with REHEARSE_TEST_INTERNET=1 (CI sets it). A public service that can't be reached directly is skipped,
so these tests fail only when Rehearse fails with a service that works.
"""
import os
import ssl
import sys
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import RehearseCase  # noqa: E402

ENABLED = os.environ.get("REHEARSE_TEST_INTERNET") == "1"
ECHO = ("https://postman-echo.com", "https://httpbin.org")  # public services that echo what they're sent


def reachable(url, verify=True):
    ctx = ssl.create_default_context()
    if not verify:
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "rehearse-tests"})
        with urllib.request.urlopen(req, timeout=20, context=ctx) as r:
            return r.status < 500
    except Exception:  # noqa: BLE001
        return False


@unittest.skipUnless(ENABLED, "set REHEARSE_TEST_INTERNET=1 to test against real web services")
class RealEncryptedServices(RehearseCase):

    def echo(self):
        for base in ECHO:
            if reachable(base + "/get?probe=1"):
                return base
        self.skipTest("no public echo service is reachable from here right now")

    def test_reads_and_writes_go_over_https_to_a_real_service(self):
        base = self.echo()
        self.assertIn("world", self.ok("http_request", url=base + "/get?hello=world"))
        staged = self.ok("http_request", method="POST", url=base + "/post", body={"greeting": "héllo 🙂 日本"})
        self.token(staged)  # answered with a placeholder: nothing was sent yet
        # the service's own trace ids and timestamps differ on every read; they aren't a change in the world
        self.assertEqual(self.api_call("/api/check")["drift"], [])
        report = self.apply()
        self.assertEqual(report["applied"], ["u1"], report)
        self.assertEqual(self.unit(1)["result"]["json"], {"greeting": "héllo 🙂 日本"})

    def test_a_bad_certificate_is_refused(self):
        bad = "https://self-signed.badssl.com/"
        if not reachable(bad, verify=False):
            self.skipTest("badssl.com isn't reachable from here right now")
        for _ in range(2):
            text, failed = self.tool("http_request", url=bad)
            self.assertTrue(failed, text)  # never accepted
            if "certificate" in text.lower():
                return
        self.skipTest("badssl.com didn't answer in time, so the certificate couldn't be judged: %s" % text)


if __name__ == "__main__":
    unittest.main()
