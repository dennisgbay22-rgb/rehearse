"""Run test modules the way CI does, with a watchdog.

    python ci.py test_core test_rehearse ...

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
    suite = unittest.defaultTestLoader.loadTestsFromNames(names)
    result = unittest.TextTestRunner(verbosity=2, resultclass=Result, stream=sys.stderr).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
