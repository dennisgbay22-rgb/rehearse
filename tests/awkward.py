"""Run a Python script with home and temporary folders whose names have spaces, accents and Japanese.

    python awkward.py ci.py test_core test_rehearse ...
    python awkward.py client_smoke.py

Clients' folders look like "C:\\Users\\José María\\..." or "/Users/名前/...", so everything Rehearse creates (its home,
workspaces, databases, temporary files) goes under such a name here, on every system.
"""
import os
import subprocess
import sys
import tempfile


def main():
    base = os.path.join(tempfile.gettempdir(), "Dennis Brown ü 名前 (José)")
    tmp = os.path.join(base, "Temp files")
    os.makedirs(tmp, exist_ok=True)
    env = dict(os.environ, TMPDIR=tmp, TEMP=tmp, TMP=tmp, HOME=base, USERPROFILE=base)
    check = subprocess.run([sys.executable, "-c", "import tempfile; print(tempfile.gettempdir())"], env=env,
                           capture_output=True, timeout=60)
    print("Temporary files go to:", check.stdout.decode("utf-8", "replace").strip(), flush=True)
    return subprocess.call([sys.executable] + sys.argv[1:], env=env)


if __name__ == "__main__":
    sys.exit(main())
