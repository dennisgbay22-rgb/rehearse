"""Rehearse: a dress rehearsal for everything an AI agent does.

The agent works through its whole task as usual. Reads are real; every change it makes (files, database writes, web
requests that change something, emails, other tools' actions) is staged, and the agent sees it as done. The person
reviews one changeset and approves it, and only then does it happen for real: exactly once, in order, after checking
that the world has not changed underneath it.
"""

__version__ = "0.3.12"
