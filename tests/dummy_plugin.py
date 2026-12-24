"""A plugin for the tests: it records notices, adds an option and a command, offers a fake:// database, and can put
a guard in front of the review page that trusts an X-Test-User header."""
import os

NOTICES = []


def register(api):
    api.listen(NOTICES.append)
    api.add_options(lambda command, parser: parser.add_argument("--dummy-flag", action="store_true")
                    if command == "serve" else None)
    api.database("fake", FakeBackend)
    api.review_guard(lambda session, args: HeaderGuard() if os.environ.get("DUMMY_GUARD") else None)
    api.on_session(lambda session, args: NOTICES.append({"event": "dummy.session", "args": args is not None}))
    api.command("dummy", "a command from a plugin", lambda p: p.add_argument("--x"),
                lambda args: print("dummy ran with", args.x))


class FakeBackend:
    instances = []

    def __init__(self, session, url):
        self.session, self.url = session, url
        self.committed, self.resets = [], 0
        FakeBackend.instances.append(self)

    def tool_description(self):
        return "Run SQL on the fake database."

    def tool_sql(self, sql, params):
        u = self.session._db_unit()
        u["payload"]["statements"].append({"kind": "write", "sql": sql, "params": params or [], "rowcount": 1,
                                           "lastrowid": None, "volatile": False})
        self.session.save()
        return "staged on the fake database"

    def replay(self, u, resolve, force=False, dry=False):
        backend = self

        class Transaction:
            def execute(self, sql):
                if sql == "COMMIT":
                    backend.committed.append(u["id"])

            def close(self):
                pass

        return (None if dry else Transaction()), [], False

    def recheck(self, r):
        return None

    def rebaseline(self, r):
        pass

    def reset(self):
        self.resets += 1


class HeaderGuard:
    host = None
    ssl_context = None
    public_url = None

    def handle(self, handler, method):
        if handler.headers.get("X-Test-User"):
            return False
        handler.send_response(401)
        handler.send_header("Content-Length", "0")
        handler.end_headers()
        return True

    def host_ok(self, host):
        return False

    def origin_ok(self, origin):
        return False

    def identity(self, handler):
        return {"type": "person", "name": handler.headers.get("X-Test-User") or "nobody", "via": "test sign-in"}

    def may_act(self, handler):
        return handler.headers.get("X-Test-User") != "viewer"
