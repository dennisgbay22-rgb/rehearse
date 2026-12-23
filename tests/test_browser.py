"""The review page in a real browser: what a person sees, ticks and clicks, checked against what really happened.

Needs Playwright and its Chromium (pip install playwright; python -m playwright install chromium). Without them
these tests are skipped, unless REHEARSE_TEST_BROWSER=1 (as on CI), where a missing browser is a failure.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import RehearseCase  # noqa: E402

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # pragma: no cover - depends on the machine
    sync_playwright = None

REQUIRED = os.environ.get("REHEARSE_TEST_BROWSER") == "1"
WAIT = 20000  # ms: CI machines can be slow


def setUpModule():
    if sync_playwright is None and REQUIRED:
        raise RuntimeError("REHEARSE_TEST_BROWSER=1 but Playwright isn't installed")


@unittest.skipIf(sync_playwright is None, "Playwright isn't installed")
class ReviewPageInABrowser(RehearseCase):

    def setUp(self):
        super().setUp()
        self.pw = sync_playwright().start()
        try:
            self.browser = self.pw.chromium.launch()
        except Exception as e:  # noqa: BLE001
            self.pw.stop()
            if REQUIRED:
                raise
            self.skipTest("Playwright has no Chromium here: %s" % e)
        self.problems = []

    def tearDown(self):
        self.browser.close()
        self.pw.stop()
        super().tearDown()

    def open(self, width=1280, height=900):
        page = self.browser.new_page(viewport={"width": width, "height": height})
        page.set_default_timeout(WAIT)
        page.on("pageerror", lambda e: self.problems.append("script error: %s" % e))
        page.on("console", lambda m: self.problems.append("console %s: %s" % (m.type, m.text))
                if m.type in ("error", "warning") else None)
        page.on("requestfailed", lambda r: self.problems.append("request failed: %s" % r.url))
        page.goto(self.info["url"])
        return page

    def item(self, page, n):
        return page.locator("#list li.item").filter(has=page.locator(".title")).nth(n - 1)

    def tick(self, page, unit_id):
        return page.locator('input[data-tick="%s"]' % unit_id)

    def ready_to_apply(self, page, label):
        """The checks have run and the Apply button offers exactly this."""
        expect(page.locator("#check")).to_contain_text("Nothing has changed since the rehearsal")
        expect(page.locator("#apply")).to_be_enabled()
        expect(page.locator("#apply")).to_have_text(label)

    def unit_ids(self):
        return {u["n"]: u["id"] for u in self.changes()["units"]}

    def test_nothing_is_hidden_and_nothing_runs(self):
        self.ok("send_email", to="ada@example.com", subject="invoice\u202efdp.exe", body="pay\u200bpal <img src=x onerror=\"document.title='ran'\"> \U000e0041 Zoë \u05e9\u05dc\u05d5\u05dd")
        page = self.open()
        self.ready_to_apply(page, "Apply 1 change")
        for text in ("invoice[U+202E]fdp.exe", "pay[U+200B]pal <img src=x", "[U+E0041] Zoë \u05e9\u05dc\u05d5\u05dd"):
            expect(page.locator("#list")).to_contain_text(text)
        page.evaluate("document.querySelector('#list').insertAdjacentHTML('beforeend', '<img src=x onerror=\"document.title=1234\">')")  # as if a check had been missed
        page.wait_for_timeout(300)
        self.assertNotIn(page.title(), ("ran", "1234"))

    def test_what_the_agent_changes_under_your_finger_is_not_applied(self):
        self.ok("write_file", path="a.txt", content="harmless\n")
        page = self.open()
        self.ready_to_apply(page, "Apply 1 change")
        page.evaluate("window.setInterval = null; busy = true")  # hold the page's own refresh, as if the click came just before it
        self.ok("write_file", path="a.txt", content="something else\n")
        page.evaluate("busy = false")
        page.locator("#apply").click()
        expect(page.locator("#note")).to_contain_text("the agent changed #1 after you last looked", timeout=WAIT)
        expect(page.locator("#list")).to_contain_text("something else")
        self.assertFalse(os.path.exists(os.path.join(self.ws, "a.txt")))
        page.wait_for_timeout(1300)
        self.ready_to_apply(page, "Apply 1 change")
        page.locator("#apply").click()
        expect(page.locator("#note")).to_contain_text("Applied 1 change.")
        with open(os.path.join(self.ws, "a.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "something else\n")

    def test_a_person_unticks_a_change_applies_the_rest_and_later_the_rest(self):
        self.ok("write_file", path="hello.txt", content="hi\n")
        ticket = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets",
                                    body={"title": "Refund order 1"}))
        self.ok("send_email", to="ada@example.com", subject="Your refund",
                body="Ticket %s.url is open for you." % ticket)
        self.ok("sql", sql="UPDATE orders SET status = 'refunded' WHERE id = 1")
        ids = self.unit_ids()

        page = self.open()
        expect(page.locator("#headline")).to_have_text("The agent wants to make 4 changes.")
        expect(page.locator("#list li.item")).to_have_count(4)
        self.ready_to_apply(page, "Apply 4 changes")

        # unticking the web request unticks the email that uses its result
        self.tick(page, ids[2]).uncheck()
        expect(page.locator("#note")).to_contain_text("Also unticked #3")
        expect(self.tick(page, ids[3])).not_to_be_checked()
        expect(page.locator("#apply")).to_have_text("Apply 2 changes")
        page.locator("#apply").click()
        expect(page.locator("#note")).to_contain_text("Applied 2 changes.")

        # only what was ticked happened
        with open(os.path.join(self.ws, "hello.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "hi\n")
        self.assertEqual(self.real_rows("SELECT status FROM orders WHERE id = 1"), [("refunded",)])
        self.assertEqual(self.api.writes(), [])
        self.assertEqual(self.smtp.messages, [])
        expect(page.locator("#list li.item")).to_have_count(2)
        expect(page.locator("#donesum")).to_have_text("Done (2)")

        # ticking the email ticks the request it needs; both happen, with the real ticket in the email
        self.tick(page, ids[3]).check()
        expect(page.locator("#note")).to_contain_text("Also ticked #2")
        self.ready_to_apply(page, "Apply 2 changes")
        page.locator("#apply").click()
        expect(page.locator("#note")).to_contain_text("Applied 2 changes.")
        self.assertEqual(len(self.api.writes()), 1)
        self.assertEqual(len(self.smtp.messages), 1)
        self.assertIn("http://example.test/t/500", self.smtp.messages[0]["data"])
        expect(page.locator("#headline")).to_have_text("Done. Nothing else is waiting.")
        self.assertEqual(self.problems, [])

    def test_a_change_in_the_world_is_shown_and_applying_anyway_is_a_choice(self):
        self.assertIn("line one", self.ok("read_file", path="notes.txt"))
        self.ok("write_file", path="summary.txt", content="notes summarised\n")
        page = self.open()
        self.ready_to_apply(page, "Apply 1 change")

        with open(os.path.join(self.ws, "notes.txt"), "w", newline="\n", encoding="utf-8") as f:  # someone else edits it meanwhile
            f.write("line one\nedited by someone else\n")
        page.locator("#recheck").click()
        expect(page.locator("#check")).to_contain_text("notes.txt")
        expect(page.locator("#apply")).to_be_disabled()
        self.assertFalse(os.path.exists(os.path.join(self.ws, "summary.txt")))

        page.locator("#acceptAll").check()
        expect(page.locator("#apply")).to_be_enabled()
        expect(page.locator("#apply")).to_have_text("Apply anyway: 1 change")
        page.locator("#apply").click()
        expect(page.locator("#note")).to_contain_text("Applied 1 change.")
        with open(os.path.join(self.ws, "summary.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "notes summarised\n")
        self.assertEqual(self.problems, [])

    def test_discarding_everything_needs_a_second_click_and_nothing_happens(self):
        self.ok("write_file", path="draft.txt", content="draft\n")
        self.ok("sql", sql="DELETE FROM orders")
        page = self.open()
        expect(page.locator("#list li.item")).to_have_count(2)
        page.locator("#discardAll").click()
        expect(page.locator("#discardAll")).to_have_text("Click again to discard all 2")
        page.locator("#discardAll").click()
        expect(page.locator("#note")).to_contain_text("Discarded 2 changes.")
        expect(page.locator("#headline")).to_have_text("Nothing is waiting yet.")
        self.assertFalse(os.path.exists(os.path.join(self.ws, "draft.txt")))
        self.assertEqual(len(self.real_rows("SELECT id FROM orders")), 2)
        self.assertEqual(self.problems, [])

    def test_the_page_fits_a_phone_and_shows_details(self):
        self.ok("write_file", path="a-file-with-a-rather-long-name-to-wrap/inside/a/deep/folder/notes.md",
                content="# A heading\n" + "A long line of text that must wrap on a narrow screen. " * 20 + "\n")
        self.ok("http_request", method="POST", url=self.api.url + "/tickets",
                body={"title": "x" * 300, "tags": ["a", "b"]})
        page = self.open(width=390, height=844)
        expect(page.locator("#list li.item")).to_have_count(2)
        page.locator("button.more").first.click()
        expect(page.locator("button.more").first).to_have_text("Hide")
        overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        self.assertLessEqual(overflow, 1, "the page scrolls sideways on a phone by %d px" % overflow)
        expect(page.locator("#apply")).to_be_visible()
        self.assertEqual(self.problems, [])



@unittest.skipIf(sync_playwright is None, "Playwright isn't installed")
class UpdateNoticeInABrowser(ReviewPageInABrowser):
    """The review page mentions a newer release in one quiet line, with how to upgrade and what's new."""

    def more_env(self):
        return {"REHEARSE_NO_UPDATE_CHECK": "", "REHEARSE_UPDATE_CHECK": "1",
                "REHEARSE_UPDATE_URL": self.api.url + "/releases/latest"}

    def test_a_newer_release_shows_on_the_review_page(self):
        self.ok("write_file", path="x.txt", content="x\n")
        page = self.open()
        notice = page.locator("#update")
        expect(notice).to_be_visible()
        expect(notice).to_contain_text("Rehearse 9.9.9 is out")
        expect(notice).to_contain_text("upgrade")
        expect(notice.locator("a")).to_have_attribute(
            "href", "https://github.com/dennisgbay22-rgb/rehearse/releases/tag/v9.9.9")
        expect(page.locator("#list li.item")).to_have_count(1)
        self.assertEqual(self.problems, [])

    # the inherited tests run here too, now with a notice on the page; skip them to keep the run short
    test_a_person_unticks_a_change_applies_the_rest_and_later_the_rest = None
    test_a_change_in_the_world_is_shown_and_applying_anyway_is_a_choice = None
    test_discarding_everything_needs_a_second_click_and_nothing_happens = None
    test_the_page_fits_a_phone_and_shows_details = None

if __name__ == "__main__":
    unittest.main()
