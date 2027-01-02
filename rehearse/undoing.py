"""Taking back changes that already happened, when a person asks for it.

A change is undone with what the agent said when it staged it, with your own rules, or with what Rehearse knows about
the service (services.py). A file goes back to what it was, if nobody has changed it since. An undo is a new, real
action: it is shown before it runs, runs once, is recorded in the receipt, and says so when it isn't possible.
"""
from __future__ import annotations

import json
import os
import re
import time

from . import events, plans, services
from .core import (APPLIED, MASK, SECRET_HEADERS, CutOff, SecretError, alone, fetch, file_hash, fill_request, fill_secrets, mask_secrets,
                   within)
from .mcpclient import UpstreamError, result_text

ONLY_A_SECRET = re.compile(r"(?:(?:bearer|basic|token)\s+)?\$\{secret:[A-Za-z_][A-Za-z0-9_]{0,63}\}", re.I)


def keepable(header, value):
    """Whether a header may stay on disk after the round: one that only names a secret holds none."""
    return header.lower() not in SECRET_HEADERS or bool(ONLY_A_SECRET.fullmatch(str(value).strip()))


def _with(body):
    """What a request to undo carries, for the person who is about to send it."""
    if body in (None, "", {}, []):
        return ""
    text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False, default=str)
    return " with " + (text if len(text) <= 300 else text[:300] + "…")


class Undoing:
    undo_web, undo_tools = (), {}  # your own rules, from --undo FILE

    def undo_plan(self, u):
        """How a change that happened can be taken back: {"can": True, "how", "what"} or {"can": False, "why"}."""
        if u["status"] != APPLIED:
            return None
        if u.get("undone"):
            return {"can": False, "undone": u["undone"]}
        try:
            plan = self._undo_plan(u)
        except services.CannotUndo as e:
            return {"can": False, "why": str(e)}
        used = sorted(x["n"] for x in self.units.values()
                      if x["status"] == APPLIED and not x.get("undone") and u["id"] in self.deps(x))
        return dict({"can": True, "how": plan["how"], "what": plan.get("what")}, **({"used_by": used} if used else {}))

    def _undo_plan(self, u):
        kind, p = u["kind"], u["payload"]
        if kind == "file":
            path = os.path.join(self.root, p["path"])
            if not within(path, self.root):
                raise services.CannotUndo("its folder is now a link that leads outside the workspace")
            if file_hash(path) != p.get("applying_hash"):
                raise services.CannotUndo("the file has changed since")
            moved = [x["n"] for x in self.units.values()
                     if x["status"] == APPLIED and not x.get("undone") and u["id"] in (x.get("after") or [])]
            if moved:
                raise services.CannotUndo("undo #%d first, or the file would be gone from both places" % moved[0])
            old = p.get("old", p["base"])  # what was really there when it was replaced
            kept = p.get("old_blob") or (p.get("base_blob") if old == p["base"] else None)
            if old and (kept != old or not os.path.exists(self.store.path(kept))):
                raise services.CannotUndo("what was there before wasn't kept")
            return {"path": path, "before": old, "mode": p.get("old_mode"), "what": "put back what was there" if old else "remove it",
                    "how": ("Restore " if old else "Delete ") + p["path"]}
        if kind == "web":
            req = fill_request({k: p.get(k) for k in ("method", "url", "headers", "body")}, self.resolver())[0]
            back = services.how_to_undo(req, u.get("result"), self._undo_rules(p, req))
            if MASK in back["headers"].values():
                raise services.CannotUndo("the agent typed a password or key into the request, and Rehearse doesn't keep "
                                          "those. By hand: %s %s" % (back["method"], back["url"]))
            return dict(back, how="%s %s%s" % (back["method"], back["url"], _with(back["body"])))
        if kind == "tool":
            rule = self.undo_tools.get(p["tool"])
            if rule is None:
                raise services.CannotUndo("Rehearse doesn't know how to undo this tool's action")
            tool, args = services.undo_tool(rule, u.get("result"), p.get("args"))
            return {"server": p["server"], "tool": tool, "args": args, "what": rule["what"], "how": "%s %s" % (tool, args)}
        raise services.CannotUndo("an email that was sent can't be called back" if kind == "email" else
                                  "a database change that was committed can't be taken back by itself")

    def _undo_rules(self, p, req):
        mine = [services.planned(req, p["undo"], p.get("undo_body"))] if p.get("undo") else []
        return mine + list(self.undo_web)

    def undo_outlook(self, u):
        """Before approval: whether this could be taken back afterwards, in a few words. None when nobody knows."""
        kind, p = u["kind"], u["payload"]
        if kind == "file":
            return {"can": True, "what": "put back what was there" if p["base"] else "remove the file"}
        if kind == "web":
            found = services.outlook(p, self._undo_rules(p, p))
            if found:
                return {"can": True, "what": p["undo"] + _with(p.get("undo_body")) if p.get("undo") else found[1]} if found[0] else {
                    "can": False, "why": found[1]}
            return None
        if kind == "tool":
            rule = self.undo_tools.get(p["tool"])
            return rule and ({"can": False, "why": rule["never"]} if rule["never"] else {
                "can": True, "what": rule["what"] or rule["tool"]})
        return {"can": False, "why": "an email that was sent can't be called back" if kind == "email" else
                "a committed database change can't be taken back by itself"}

    def partway(self):
        """What had already happened when the last round stopped at a change that didn't work."""
        at = self.state.get("partway")
        left = [i for i in at["ids"] if i in self.units and not self.units[i].get("undone")] if at else []
        return {"stopped": self.units[at["stopped"]]["n"], "ids": left} if left else None

    def keep(self):
        """The person has decided to leave what happened as it is."""
        with self.lock:
            self.state.pop("partway", None)
            self.save()
            return {"kept": True}

    def undo(self, ids, actor=None, possible=False):
        """Take these back, the latest first. Stops at the first that doesn't work. With possible=True, what can't be taken back
        stays as it is, and the rest is taken back all the same."""
        plans.require(self.tier(), "undo", self.on_github)
        with self.lock, events.acting(actor or events.current() or events.person()):
            report = {"undone": [], "stopped": None, **({"left": []} if possible else {})}
            for u in sorted((self.units[i] for i in ids if i in self.units), key=lambda x: (x.get("applied_at") or 0, x["n"]),
                            reverse=True):
                plan = self.undo_plan(u)
                if plan is None or plan.get("undone"):
                    continue
                if possible and plan.get("why"):
                    report["left"].append({"id": u["id"], "n": u["n"], "why": plan["why"]})
                    continue
                error = plan.get("why") or self._undo_one(u)
                if error:
                    report["stopped"] = {"id": u["id"], "n": u["n"], "error": error}
                    break
                report["undone"].append(u["id"])
            return report

    def _undo_one(self, u):
        plan = self._undo_plan(u)
        note, error = plan["how"], None
        u["undoing"] = True  # after a crash, the receipt shows that this one was underway
        self.save()
        try:
            if u["kind"] == "file":
                with alone(self.home, self.root, "file", 5):
                    plan = self._undo_plan(u)  # as it is at this very moment
                    if plan["before"] is None:
                        os.unlink(plan["path"])
                    else:
                        os.makedirs(os.path.dirname(plan["path"]), exist_ok=True)
                        self.store.take(plan["before"], plan["path"], plan["mode"] or 0o644)
                self._manifest_note(u["payload"]["path"])
            elif u["kind"] == "web":
                error = self._undo_web(u, plan)
            else:
                res = self.ask(plan["server"], plan["tool"], plan["args"], timeout=300)
                error = (result_text(res)[:500] or "the tool reported an error") if res.get("isError") else None
        except (OSError, UpstreamError, SecretError, services.CannotUndo) as e:
            error = str(e)
        u.pop("undoing", None)
        if error is None:
            u["undone"] = {"at": time.time(), "how": note}
        self.save()
        self._undo_receipt(u, note, error)
        return error

    def _undo_web(self, u, plan):
        sent = fill_secrets({k: plan[k] for k in ("method", "url", "headers", "body")}, self.secrets)
        refused = u.get("undo_refused", 0)  # each time it said no: the next try needs a new key, or the service gives the same answer again
        headers = dict(sent["headers"], **{services.repeat_header(sent["url"]): "rehearse-%s-%s-undo%s" % (
            self.state["session"], u["id"], "-%d" % (refused + 1) if refused else "")})
        try:
            status, rh, text, parsed = fetch(sent["method"], sent["url"], headers, sent["body"], timeout=60, stay=bool(sent.get("stay")), longest=300)
        except CutOff as e:
            if not 200 <= e.status < 300:
                return "no complete answer came back (%s), so it may or may not have been undone" % e
            return None
        except (OSError, ValueError) as e:
            return "no complete answer came back (%s), so it may or may not have been undone" % getattr(e, "reason", e)
        if status in (404, 410):  # it is already gone
            return None
        no = services.elsewhere(status, rh) or services.refused(sent["url"], parsed)
        if status >= 400:
            no = "HTTP %d: %s" % (status, mask_secrets(text, self.secrets).strip()[:400])
            if services.unclear(status):
                return no + "\nA server that breaks down like this may or may not have undone it, so look there before you try again."
        if no and status not in (409, 425):  # those can be about an earlier try that is still under way
            u["undo_refused"] = refused + 1
        return no

    def _undo_receipt(self, u, how, error):
        line = "%s  #%-3d %-9s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), u["n"], "undo", how + ("  (it didn't work: %s)" % error if error else ""))
        self._receipt_line(line)
        events.emit("change.undo_failed" if error else "change.undone", session=self.state["session"],
                    change=self.notice_change(u), how=how, error=error)
