"""Run test modules the way CI does, with a watchdog.

    python ci.py test_core test_rehearse ...
    python ci.py all          every module, except the two that need a browser or the internet

A test that runs longer than REHEARSE_TEST_WATCHDOG seconds (default 180) prints every thread's stack and stops the
run, so a hang on a CI machine shows exactly where it is. Errors and failures are printed as they happen.
"""
import faulthandler
import os
import sys
import unittest

LIMIT = int(os.environ.get("REHEARSE_TEST_WATCHDOG", "180"))


class Result(unittest.TextTestResult):
    def startTest(self, test):
        faulthandler.dump_traceback_later(LIMIT, exit=True)
        super().startTest(test)

    def stopTest(self, test):
        super().stopTest(test)
        faulthandler.cancel_dump_traceback_later()

    def addError(self, test, err):
        super().addError(test, err)
        self.stream.writeln(self._exc_info_to_string(err, test))
        self.stream.flush()

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.stream.writeln(self._exc_info_to_string(err, test))
        self.stream.flush()


def main(names):
    faulthandler.enable()
    if "all" in names:
        here = sorted(f[:-3] for f in os.listdir(os.path.dirname(os.path.abspath(__file__))) if f.startswith("test_") and f.endswith(".py"))
        apart = ["test_browser", "test_internet"]
        if not os.path.exists(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "claude_plugin.py")):
            apart += ["test_claude_plugin", "test_demo", "test_other_apps", "test_plugin_pages"]  # these tests stand beside an installed Rehearse, and what they look at is made from the repository
        names = [n for n in here if n not in apart] + [n for n in names if n != "all"]
    suite = unittest.defaultTestLoader.loadTestsFromNames(names)
    result = unittest.TextTestRunner(verbosity=2, resultclass=Result, stream=sys.stderr).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
