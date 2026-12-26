"""The settings, for apps that have no place for them. The person enters them on the review page, which nobody else can open.

They are kept in a file that only this user of the computer can read, once for all of Rehearse's plugins with this page. A licence key is kept
where `rehearse key` keeps it.
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
KEY = "licence_key"


def home():
    return os.environ.get("REHEARSE_HOME") or os.path.join(os.path.expanduser("~"), ".rehearse")


def _file():
    return os.path.join(home(), "settings.json")


def fields():
    with open(os.path.join(HERE, "settings.json"), "rb") as f:
        return json.loads(f.read().decode("utf-8"))


def saved():
    try:
        with open(_file(), "rb") as f:
            found = json.loads(f.read().decode("utf-8"))
        return {k: v for k, v in found.items() if isinstance(v, str)} if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def lend():
    """Hand them to this process as Claude Code does with its own: in the environment, from where the rehearsal takes them out at once."""
    for name, value in saved().items():
        os.environ.setdefault("REHEARSE_PLUGIN_" + name.upper(), value)


def form():
    """What the page shows. Of a key or a password, only whether there is one."""
    from rehearse import plans
    has, out = saved(), []
    for f in fields():
        value = has.get(f["name"], "")
        if f["name"] == KEY:
            value = plans._read(home()).get("key") or ""
        out.append(dict(f, **({"set": bool(value)} if f.get("sensitive") else {"value": value or f.get("default", "")})))
    return {"plan": plans.current(home(), wait=False), "fields": out}


def save(given):
    """Keep what the person has changed: {name: text}, where nothing takes a setting away. What to tell the person."""
    from rehearse import plans
    known, has = {f["name"]: f for f in fields()}, saved()
    given = {k: str(v or "").strip() for k, v in given.items() if k in known}
    said = []
    if given.get(KEY):
        plan = plans.keep(home(), given[KEY])
        if plan is None:
            return {"error": "That licence key isn't valid. Copy it once more from the email you got, or from your customer portal at Polar."}
        said.append("Thank you. This computer has the %s plan now." % plan.capitalize() if plan != "unverified" else
                    "The key is saved. It couldn't be checked just now, so Rehearse checks it again later.")
    elif KEY in given:
        plans.forget(home())
        said.append("The licence key is gone from this computer.")
    others = {k: v for k, v in given.items() if k != KEY}
    if others:
        try:
            check(others)
        except (SystemExit, ValueError, OSError) as e:
            return {"error": " ".join(said + [re.sub("^rehearse: ", "", str(e))])}
        has.update(others)
        os.makedirs(home(), mode=0o700, exist_ok=True)
        from rehearse.core import atomic_write
        atomic_write(_file(), json.dumps({k: v for k, v in has.items() if v and v != known.get(k, {}).get("default")}, indent=1).encode("utf-8"))
        said.append("Saved." if all(k.startswith("smtp_") for k in others) else "Saved. It counts from your next conversation on.")
    return {"ok": True, "said": " ".join(said) or "Nothing was changed."}


def check(given):
    """Refuse what the next rehearsal would refuse, while the person is still looking at it."""
    from rehearse import ready
    if given.get("budget"):
        ready.budget([given["budget"]], "Budget")
    if given.get("websites"):
        ready.websites([given["websites"]], "Websites for programs")
    if given.get("wait"):
        ready.wait(given["wait"], "Time to change your mind")
    for name, what in (("servers", "Other tools"), ("rules", "Rules")):
        if given.get(name):
            with open(os.path.expanduser(given[name]), "rb") as f:
                try:
                    json.loads(f.read().decode("utf-8"))
                except ValueError as e:
                    raise ValueError("%s: that file isn't JSON: %s" % (what, e))
    if given.get("tests"):
        ready.needs("tests", wait=False)
