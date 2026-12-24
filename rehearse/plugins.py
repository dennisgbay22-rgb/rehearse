"""Extensions plug in here.

Rehearse Enterprise, sold separately, adds sign-in with your identity provider, an audit trail for SIEM tools and
offline licences through these hooks. Anyone can write a plugin the same way, for another database, say: a module
with a register(api) function.

Rehearse finds plugins in the "rehearse.plugins" entry point group, in the REHEARSE_PLUGINS environment variable
(module names, separated by commas or spaces), and the rehearse_enterprise module when it can be imported.
REHEARSE_PLUGINS=none turns them all off.
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import sys

from . import core, events

ENTERPRISE = "rehearse_enterprise"
POSTGRES = ("postgres", "postgresql")  # the URLs that the built-in client takes


class Api:
    """What a plugin's register(api) can hook into."""

    def __init__(self):
        self.names = []
        self.option_hooks = []     # fn(command, parser): add options to a rehearse command
        self.session_hooks = []    # fn(session, args): a session has started (args: the command's, or None)
        self.databases = {}        # URL scheme -> factory(session, url): a database the sql tool can use
        self.review_guards = []    # fn(session, args) -> guard or None: who may open the review page
        self.tool_filters = []     # fn(home, tools, log): take out of tools what the agent isn't offered
        self.commands = {}         # name -> (help, setup(parser), run(args)): extra rehearse commands
        self.listen = events.listen

    def add_options(self, fn):
        self.option_hooks.append(fn)
        return fn

    def on_session(self, fn):
        self.session_hooks.append(fn)
        return fn

    def database(self, schemes, factory):
        for scheme in ([schemes] if isinstance(schemes, str) else schemes):
            self.databases[scheme.lower()] = factory

    def review_guard(self, fn):
        self.review_guards.append(fn)
        return fn

    def tool_filter(self, fn):
        self.tool_filters.append(fn)
        return fn

    def secret_source(self, fn):
        core.secret_sources.append(fn)
        return fn

    def command(self, name, help, setup, run):
        self.commands[name] = (help, setup, run)


_api = None


def _names():
    raw = os.environ.get("REHEARSE_PLUGINS", "")
    if raw.strip().lower() == "none":
        return []
    names = [n for n in raw.replace(",", " ").split() if n]
    try:
        from importlib.metadata import entry_points
        eps = entry_points()
        group = eps.select(group="rehearse.plugins") if hasattr(eps, "select") else eps.get("rehearse.plugins", [])
        names += [ep.value.split(":")[0] for ep in group]
    except Exception:  # noqa: BLE001
        pass
    if ENTERPRISE not in names:
        try:
            if importlib.util.find_spec(ENTERPRISE) is not None:
                names.append(ENTERPRISE)
        except (ImportError, ValueError):
            pass
    return list(dict.fromkeys(names))


def load():
    """The plugins, loaded once per process."""
    global _api
    if _api is None:
        api = Api()
        for name in _names():
            try:
                module = importlib.import_module(name)
                register = getattr(module, "register", None)
                if register is None:
                    raise ImportError("it has no register(api)")
                register(api)
                api.names.append(name)
            except SystemExit:
                raise
            except Exception as e:  # noqa: BLE001
                print("rehearse: the plugin %s did not load: %s" % (name, e), file=sys.stderr, flush=True)
        _api = api
    return _api


def reset():
    """Forget the loaded plugins (for tests)."""
    global _api
    _api = None
    core.secret_sources.clear()


def database_factory(url):
    scheme = url.split("://", 1)[0].lower() if "://" in url else ""
    if scheme in POSTGRES:  # also where Rehearse Enterprise 0.4 brings a client of its own
        from .postgres import PostgresBackend
        return PostgresBackend
    factory = load().databases.get(scheme)
    if factory is None:
        raise SystemExit("rehearse: %s databases need a plugin. Built in: SQLite, with --sqlite PATH, and Postgres." % (scheme or url))
    return factory


def review_guard(session, args):
    for fn in load().review_guards:
        guard = fn(session, args)
        if guard is not None:
            return guard
    return None


def filter_tools(home, tools, log):
    for fn in load().tool_filters:
        fn(home, tools, log)


def started(session, args):
    for fn in load().session_hooks:
        fn(session, args)
