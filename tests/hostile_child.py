"""For test_hostile.py: applies a rehearsal in a program of its own, and is killed at the moment number N. A moment is whatever this program asks of the system: a
file, a connection, a line that goes out."""
import os
import signal
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from rehearse.session import Session  # noqa: E402

home, folder, at = sys.argv[1], sys.argv[2], int(sys.argv[3])
session = Session(home=home, session_dir=folder, start_review=False, log=lambda m: None, watch_outside=False)
top, moments, me = os.path.realpath(sys.argv[4]), [0], threading.main_thread()
NAMES = {"open", "os.rename", "os.remove", "os.link", "os.chmod", "os.mkdir", "socket.connect", "sqlite3.connect", "http.client.connect", "http.client.send", "smtplib.connect", "smtplib.send"}


def count(name, args):
    if name not in NAMES or name == "open" and not (isinstance(args[0], str) and os.path.realpath(args[0]).startswith(top)):
        return
    if threading.current_thread() is not me and not name.startswith(("http", "socket", "smtp")):
        return
    moments[0] += 1
    if moments[0] == at:
        os._exit(77) if os.name == "nt" else os.kill(os.getpid(), signal.SIGKILL)


sys.addaudithook(count)
report = session.apply(list(session.units))
print("moments", moments[0], "applied", len(report["applied"]), flush=True)
