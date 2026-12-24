"""Is there a newer Rehearse? Looked up at most once a day and shown in one line. Nothing is ever installed.

The look is one request to GitHub for the latest release, made in the background so it never slows anything down. A
failure (no internet, a proxy that refuses it) is silent and waits a day like a success. Off with
REHEARSE_NO_UPDATE_CHECK=1, and off on CI, in GitHub Actions and with a signed Rehearse Enterprise licence, which is for
networks where nothing may connect to the outside by itself, unless REHEARSE_UPDATE_CHECK=1.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time

from . import __version__

LATEST = "https://api.github.com/repos/dennisgbay22-rgb/rehearse/releases/latest"
RELEASES = "https://github.com/dennisgbay22-rgb/rehearse/releases/"
DAY = 24 * 60 * 60
_YES = ("1", "true", "yes", "on")
_memo = {}


def enabled(environ=None, home=None):
    env = os.environ if environ is None else environ
    if env.get("REHEARSE_NO_UPDATE_CHECK", "").strip().lower() in _YES:
        return False
    if env.get("REHEARSE_UPDATE_CHECK", "").strip().lower() in _YES:
        return True
    signed = env.get("REHEARSE_LICENSE") or env.get("REHEARSE_LICENSE_FILE") or home and os.path.exists(os.path.join(home, "licence.txt"))
    return not (env.get("CI") or env.get("GITHUB_ACTIONS") or signed)


def version_tuple(text):
    nums = [int(n) for n in re.findall(r"\d+", str(text or ""))[:3]]
    return tuple(nums + [0] * (3 - len(nums)))


def _path(home):
    return os.path.join(home, "update-check.json")


def _read(home):
    try:
        with open(_path(home), "rb") as f:
            data = json.loads(f.read().decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def check(home, timeout=5):
    """Ask GitHub for the latest release, unless that was done in the last day. Never raises."""
    try:
        if not enabled(home=home):
            return None
        last = _read(home) or {}
        if time.time() - float(last.get("checked") or 0) < DAY:
            return last
        info = {"checked": time.time(), "version": last.get("version"), "url": last.get("url")}
        try:
            from .core import fetch
            status, _, _, release = fetch("GET", os.environ.get("REHEARSE_UPDATE_URL") or LATEST,
                                          {"Accept": "application/vnd.github+json"}, None, timeout=timeout)
            if status == 200 and isinstance(release, dict) and release.get("tag_name"):
                url = str(release.get("html_url") or "")
                info = {"checked": info["checked"], "version": str(release["tag_name"]).lstrip("vV"),
                        "url": url if url.startswith(RELEASES) else None}
        except Exception:  # noqa: BLE001 - no internet, a refusing proxy: try again tomorrow
            pass
        from .core import atomic_write
        os.makedirs(home, exist_ok=True)
        atomic_write(_path(home), json.dumps(info).encode("utf-8"))
        _memo.pop(home, None)
        return info
    except Exception:  # noqa: BLE001 - this must never get in anyone's way
        return None


def start(home):
    """Look in the background, if it's due."""
    if enabled(home=home):
        threading.Thread(target=check, args=(home,), daemon=True, name="rehearse-update-check").start()


def how_to_upgrade(prefix=None):
    where = (sys.prefix if prefix is None else prefix).replace("\\", "/").lower()
    if "/pipx/" in where or "/pipx_" in where or where.endswith("/pipx"):
        return "pipx upgrade rehearse"
    return 'pip install --upgrade "https://github.com/dennisgbay22-rgb/rehearse/archive/refs/heads/v0.zip"'


def notice(home):
    """What to say when a newer release is known, else None. Cheap enough to call often (re-read once a minute)."""
    now = time.time()
    seen = _memo.get(home)
    if seen and now - seen[0] < 60:
        return seen[1]
    out = None
    if enabled(home=home):
        last = _read(home) or {}
        latest = last.get("version")
        if latest and version_tuple(latest) > version_tuple(__version__):
            out = {"version": latest, "current": __version__, "url": last.get("url"), "how": how_to_upgrade()}
    _memo[home] = (now, out)
    return out


def line(home):
    """The notice as one line for the terminal, or None."""
    n = notice(home)
    if not n:
        return None
    return "Rehearse %s is out (you have %s). Upgrade with: %s%s" % (
        n["version"], n["current"], n["how"], "  What's new: %s" % n["url"] if n["url"] else "")
