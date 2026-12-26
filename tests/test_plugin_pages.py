"""The website's pages about the plugins: the same plans and prices everywhere, and everything they show is there."""
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import plugin_pages  # noqa: E402

DOCS = os.path.join(ROOT, "docs")


def read(name):
    with open(os.path.join(DOCS, name), encoding="utf-8") as f:
        return f.read()


class ThePages(unittest.TestCase):
    def test_they_are_made_from_the_page_about_claude_code(self):
        self.assertIn("grok", plugin_pages.filmed())
        for name in plugin_pages.filmed():
            file, page = plugin_pages.make(name)
            self.assertEqual(read(file), page, "python3 tools/plugin_pages.py")

    def test_the_plans_are_the_same_everywhere(self):
        """The same prices, and the same links to pay, trial or not."""
        def plans(page):
            return re.findall(r'<div class="price">.*?</div>|https://buy\.polar\.sh/[^"]*', page)
        first = plans(read("claude-code.html"))
        self.assertEqual(len(first), 10)
        for name in plugin_pages.filmed():
            self.assertEqual(plans(plugin_pages.make(name)[1]), first, name)

    def test_customers_find_their_account(self):
        """One "Sign in" in every menu, to where a customer's key and invoices are. That page is black for everybody, as the one for paying is."""
        for page in ["index.html", "plugins.html", "claude-code.html"] + [plugin_pages.make(n)[0] for n in plugin_pages.filmed()]:
            menu = re.search(r"<nav.*?</nav>", read(page), re.S)[0]
            self.assertEqual(re.findall(r'<a class="account" href="([^"]+)"[^>]*>Sign in</a>', menu), ["https://polar.sh/rehearse/portal?theme=dark"], page)

    def test_what_they_show_is_there(self):
        for page in ["plugins.html", "claude-code.html"] + [plugin_pages.make(n)[0] for n in plugin_pages.filmed()]:
            for found in re.findall(r'(?:src|href|poster)="((?!https?:|mailto:|#)[^"#]+)', read(page)):
                self.assertTrue(os.path.exists(os.path.join(DOCS, found)), "%s: %s" % (page, found))
            self.assertIn("/" + page, read("sitemap.xml"), page)


if __name__ == "__main__":
    unittest.main()
