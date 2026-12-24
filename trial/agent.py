"""A scripted agent for the trial. It works through Rehearse, so nothing it does is real until it is approved."""
import os
import re

from rehearse.session import Session

s = Session(workspace=os.getcwd(), start_review=False, watch_outside=False, new=True)


def do(tool, **args):
    r = s.call(tool, args)
    text = r["content"][0]["text"]
    if r.get("isError"):
        raise SystemExit(text)
    return (re.search(r"rh-[a-z2-7]{8}", text) or [None])[0]


def refund(amount, order):
    return do("http_request", method="POST", url="http://127.0.0.1:8799/trial/refunds", body={"amount": amount, "order": order})


first = refund(40, "A-1")
refund(30, "A-2")
refund(20, "A-3")
refund(900, "A-4")
do("http_request", method="POST", url="http://127.0.0.1:8799/trial/notes", body={"refund": first + ".id", "text": "Refunded"})
do("http_request", method="DELETE", url="http://127.0.0.1:8799/trial/orders/A-5")
do("write_file", path="trial/report.txt", content="Refund %s.id was made.\n" % first)
print("staged %d changes" % len(s.units))
