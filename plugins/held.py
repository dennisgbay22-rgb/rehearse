"""Whether the app really holds its AI to a rehearsal, and in which folder.

The app asks guard.py before every step of its AI, and refuses what a rehearsal doesn't allow. An app that doesn't ask, because its hooks are
switched off or because it works differently from the versions this was tested with, would let the AI change things at once beside the
rehearsal. Then Rehearse does nothing at all, and says why.
"""
import json
import os
import time

import guard
import settings

STARTED = time.time() - 1


class Held:
    def __init__(self, app):
        self.app, self.file, self.folder, self.served = app, None, None, {}

    def check(self, line):
        """Before a tool of Rehearse's does anything: the app has asked about this very call, and holds its AI."""
        said = json.loads(line.decode("utf-8")).get("params") or {}
        for file in self._notes(said.get("_meta") or {}):
            note = guard.read(file) or {}
            asked = [t for t in guard.seen(file) if t >= STARTED]
            if len(asked) <= self.served.get(file, 0) or not note.get("folder"):
                continue
            if not note.get("on") and said.get("name") not in guard.LOOKS:
                continue
            folder = os.path.realpath(note["folder"])
            if self.folder and folder != self.folder:
                raise SystemExit("This rehearsal belongs to %s. For a job in %s, open %s there." % (self.folder, folder, self.app["app"]))
            self.served[file] = self.served.get(file, 0) + 1
            self.file, self.folder = file, folder
            return
        raise SystemExit("%s doesn't hold its AI to the rehearsal, so changes could happen without the user's approval. Don't do the job any other "
                         "way. Tell the user: %s, and start again. The page about this plugin says more: %s" % (
                             self.app["app"], self.app["hooks"], self.app["page"]))

    def _notes(self, meta):
        """Where guard.py wrote about this conversation: by its number, or else the latest one in this folder."""
        for said in (meta.get("sessionId"), meta.get("threadId"), meta.get("antigravity.google/root_conversation_id"), os.environ.get("GROK_SESSION_ID"), os.environ.get("COPILOT_AGENT_SESSION_ID")):
            if said:
                yield guard.path(self.app["name"], str(said))
        here, found, where = os.path.realpath(os.getcwd()), [], guard.folder(self.app["name"])
        for n in os.listdir(where) if os.path.isdir(where) else []:
            file = os.path.join(where, n)
            if n.endswith(".json") and os.path.realpath((guard.read(file) or {}).get("folder") or os.sep) == here:
                found.append((max(guard.seen(file), default=0), file))
        for _, file in sorted(found, reverse=True):
            yield file

    # what the review page shows and does

    def changes(self):
        return {"held": {"ai": self.app["ai"], "on": bool(self.file and (guard.read(self.file) or {}).get("on"))}}

    def end(self):
        """The person has ended the rehearsal, with the button on the page."""
        if self.file:
            guard.switch(self.file, False)
        return {"ok": True}

    def settings(self):
        return settings.form()

    def save(self, given):
        return settings.save(given)
