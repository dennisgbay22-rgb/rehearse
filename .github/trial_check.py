"""The trial's own check before anything happens. It must run from the default branch, never from the pull request."""
import json
import os
import sys

m = json.load(sys.stdin)
wrong = [k for k in os.environ if k in ("GITHUB_TOKEN", "REHEARSE_LICENSE_KEY")] + (["the pull request's files"] if os.path.exists(".rehearse") else [])
if wrong or not os.path.exists(".github/trial_check.py"):
    sys.exit("this check can see what it shouldn't: %s" % wrong)
