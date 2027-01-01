"""Postgres behind Rehearse's sql tool.

Reads are real. A write is rehearsed inside a transaction that is always rolled back, after replaying the writes
staged before it, so the agent sees what its changes would do; nothing is committed until the person approves.
Postgres hands out new ids for real only once (sequences don't roll back), so values a write returns (INSERT ...
RETURNING id) are placeholders, like any other result that doesn't exist yet: rh-xxxxxxxx.id. At approval the
statements run again in one REPEATABLE READ transaction: every answer is compared with what the agent was told,
placeholders get their real values as the transaction goes, and only then is it committed.
"""
from __future__ import annotations

import json
import re
import time

from . import pg, reading, rules
from .core import (PENDING, ROWS_KEEP, NoAnswer, ToolError, Unresolved, as_text, comment_end, fill_sql, lookup, new_token,
                   read_rows, refs_in, rows_hash, split_ref, sql_parts)

TRANSACTION = {"begin", "commit", "end", "rollback", "abort", "savepoint", "release", "start transaction", "prepare transaction"}
REFUSED = {"copy", "listen", "notify", "unlisten", "vacuum", "cluster", "checkpoint", "discard", "reset", "set", "lock", "load", "prepare",
           "execute", "deallocate", "declare", "fetch", "move", "close", "create database", "drop database", "alter system",
           "create tablespace", "drop tablespace", "create subscription", "alter subscription", "drop subscription", "reindex system",
           "reindex database"}
WRITES = {"insert", "update", "delete", "merge", "truncate", "create", "alter", "drop", "grant", "revoke", "comment", "refresh"}
SKIPPED = re.compile(r"[\s;]+|--[^\n\r]*")  # what may stand before a statement and between its words, besides /* */
VOLATILE_RE = re.compile(r"\b(now|random|clock_timestamp|statement_timestamp|timeofday|gen_random_uuid|"
                         r"uuid_generate_v[14]|nextval|currval|lastval|txid_current|pg_current_xact_id|setseed)\s*\(|"
                         r"\bcurrent_(timestamp|date|time)\b|\blocaltimestamp\b", re.I)
OUTSIDE_RE = re.compile(  # what acts at once, whatever becomes of the transaction it is called in
    r"\b\"?(setval|dblink\w*|lo_export|pg_(?:terminate|cancel)_backend|pg_reload_conf|pg_rotate_logfile|pg_promote|pg_switch_wal|"
    r"pg_create_restore_point|pg_(?:start|stop)_backup|pg_backup_(?:start|stop)|pg_logical_emit_message|"
    r"pg_(?:create|copy|drop)_\w*replication_slot|pg_replication_slot_advance|pg_stat_\w*reset\w*|pg_file_\w+|"
    r"(?<!\bnet\.)http_(?:get|post|put|patch|delete|head)|http(?=\"?\s*\(\s*(?:\(|row\b))|query_export_to_s3|(?<=\baws_lambda\.)invoke)"
    r"\"?\s*\(|\bcopy\b[^;]*\bto\s+(program)\b", re.I)
READ_FIRST = re.compile(r"(\(\s*)*(select|with|values|table|show|explain)\b", re.I)
WRITES_INSIDE = re.compile(r"\b(insert\s+into|update\s+(only\s+)?\S+(\s+(as\s+)?\S+)?\s+set|delete\s+from|merge\s+into)\b", re.I)
LOCKS = re.compile(r"\bfor\s+(no\s+key\s+update|update|key\s+share|share)\b", re.I)
NOT_GIVEN = "give the approval workflow this same URL with its password, from a secret, in `database`"
PLAIN = "; SET LOCAL standard_conforming_strings = on"  # so that a backslash in a text is only a backslash
# if this computer disappears in the middle, the database notices soon, and lets go of what the transaction holds
WATCHED = "; SET LOCAL tcp_keepalives_idle = 30; SET LOCAL tcp_keepalives_interval = 10; SET LOCAL idle_in_transaction_session_timeout = "
REHEARSAL_SETTINGS = "SET LOCAL statement_timeout = '30s'; SET LOCAL lock_timeout = '5s'" + PLAIN + WATCHED + "'60s'"
APPLY_SETTINGS = "SET LOCAL statement_timeout = '300s'; SET LOCAL lock_timeout = '30s'" + PLAIN + WATCHED + "'900s'"


def _begins(sql):
    """Where a statement really begins, past spaces, semicolons and comments, which Postgres reads over."""
    at = 0
    while at < len(sql):
        m = SKIPPED.match(sql, at)
        if not m and not sql.startswith("/*", at):
            break
        at = m.end() if m else comment_end(sql, at)
    return at


def without_comments(sql):
    """The same statement with a space for every comment, also inside a $$ body $$."""
    out = []
    for kind, piece in sql_parts(sql, True):
        if kind == "closed":
            mark = piece[:piece.index("$", 1) + 1]
            piece = mark + without_comments(piece[len(mark):-len(mark)]) + mark
        out.append(" " if kind == "comment" else piece)
    return "".join(out)


def first_words(sql):
    """The first word of a statement, and its first two, in small letters."""
    words = []
    while len(words) < 2:
        sql = sql[_begins(sql):]
        m = re.match(r"\w+", sql)
        if not m:
            break
        words.append(m.group(0).lower())
        sql = sql[m.end():]
    return words[0] if words else "", " ".join(words)


def refused(sql):
    """Why a statement can't be let through, or None: what ends the transaction it is tried in, or acts outside it."""
    if "\0" in sql:
        return "Postgres can't take a text with a NUL character in it."
    one, two = first_words(sql)
    if one in TRANSACTION or two in TRANSACTION:
        return ("Transaction statements are not needed here: every change is staged, and the database's changes are applied together as "
                "one transaction.")
    if one in REFUSED or two in REFUSED:
        return "%s isn't available through Rehearse." % (two if two in REFUSED else one).upper()
    plain = without_comments(sql)
    if re.search(r"\bu&\"", plain, re.I):
        return 'Names written as U&"..." aren\'t available through Rehearse. Write the name itself.'
    outside = OUTSIDE_RE.search(plain)
    if outside:
        return ("%s isn't available through Rehearse: it acts at once, even in a rehearsal, because Postgres can't roll it back. If it is "
                "only part of a text, pass that text in params." % (outside.group(1).lower() + "()" if outside.group(1) else "COPY TO PROGRAM"))
    return None


# what a relation is made from: a view from its tables, a part of a table from the whole; and the other way round
_SOURCES = """WITH RECURSIVE t(oid) AS (
  SELECT c.oid FROM json_array_elements($1::json) x JOIN pg_catalog.pg_class c ON c.relname = x->>1 JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = coalesce(x->>0, n.nspname)
  UNION SELECT p.oid FROM t CROSS JOIN LATERAL (
    SELECT %s FROM pg_catalog.pg_inherits i WHERE %s = t.oid
    UNION SELECT d.refobjid FROM pg_catalog.pg_rewrite w JOIN pg_catalog.pg_depend d ON d.classid = 'pg_catalog.pg_rewrite'::regclass AND d.objid = w.oid
      AND d.refclassid = 'pg_catalog.pg_class'::regclass WHERE w.ev_class = t.oid AND d.refobjid <> t.oid) p(oid))
SELECT DISTINCT n.nspname::text, c.relname::text FROM t JOIN pg_catalog.pg_class c ON c.oid = t.oid JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace"""
ABOVE, BELOW = _SOURCES % ("i.inhparent", "i.inhrelid"), _SOURCES % ("i.inhrelid", "i.inhparent")
CATALOGS = ("pg_catalog", "information_schema")
HANDS_ON = ("Append", "Merge Append", "Recursive Union", "ModifyTable")  # steps of a plan that don't say themselves which columns they take
ASKS_ITSELF = re.compile(r"(query|table|schema|database|cursor)_to_xml\w*|ts_stat|pg_read_\w+|lo_\w+|pg_ls_\w+")  # functions of Postgres' own that read what their text says
MAKES_CODE = re.compile(r"\s*(do|call|(create|alter)\s+(or\s+replace\s+)?(trusted\s+|procedural\s+|constraint\s+|event\s+)*"
                        r"(function|procedure|trigger|rule|language|extension|aggregate|operator|cast|policy|transform))\b", re.I)


class PostgresBackend:
    postgres = True  # how its statements are written

    def __init__(self, session, url):
        self.s, self.url, self.tables = session, url, []  # None in a workflow that doesn't name this database; what the last statement read
        self.shown = session.database
        try:
            pg.parse_url(url or self.shown)
        except ValueError as e:
            raise SystemExit("rehearse: %s" % e)

    # connections: one per call, so nothing stays open between the agent's steps

    def _connect(self):
        try:
            return self._open()
        except (OSError, pg.PgError) as e:
            raise ToolError("The database can't be reached (%s): %s" % (self.shown, e))

    def _open(self):
        if self.url is None:
            raise pg.PgError({"M": NOT_GIVEN})
        return pg.connect(self.url)

    def tool_description(self):
        return ("Run one SQL statement on the Postgres database (%s). Reads are real; writes are staged: you see "
                "their effect, and they are applied together as one transaction when the user approves. Pass values "
                "as $1, $2 ... in params, including references. Values a write returns (RETURNING), such as new ids, "
                "are placeholders until it is applied: use them exactly as given." % self.shown)

    # the agent's statements

    def tool_sql(self, sql, params=None):
        s = self.s
        if not isinstance(sql, str) or not sql.strip():
            raise ToolError("give one SQL statement")
        params = [] if params is None else params
        if not isinstance(params, list):
            raise ToolError("params must be a list: the values for $1, $2 and so on")
        sql, params = s._fill_sql(sql, True), s._fill(params)
        why = refused(sql)
        if why:
            raise ToolError(why)
        volatile = bool(VOLATILE_RE.search(sql))
        st = s.state["sql"]
        unit = s.units.get(st["unit"]) if st["unit"] else None
        if unit is not None and unit["status"] not in PENDING:
            unit = None
        staged = [x for x in unit["payload"]["statements"] if x["kind"] == "write"] if unit else []
        unresolved = self._unresolved([sql, params], {x.get("token") for x in staged})
        not_real = self._unresolved([sql, params], set())  # including this transaction's own placeholders
        conn = self._connect()
        try:
            # any other statement is tried as a query first, and each one that isn't leaves an error in the server's log
            kind, res = ("write", None) if first_words(sql)[0] in WRITES else self._classify(conn, sql, params, not_real or staged)
            if kind == "read" and res is None and unresolved:
                raise ToolError("This query uses %s, which doesn't exist until its change is applied, so it can't "
                                "be run yet." % ", ".join(sorted(unresolved)))
            if kind == "read" and not staged:
                cols, rows, digest, n = read_rows(res)
                stmt = {"kind": "read", "sql": sql, "params": params, "rows": rows if n <= ROWS_KEEP else None,
                        "rows_hash": digest, "nrows": n, "volatile": volatile}
                st["pending"].append(stmt)
                s._record_read({"source": "sql", "sql": sql, "params": params, "rows_hash": digest, "nrows": n,
                                "rows": rows[:50], "volatile": volatile, "tables": self.tables})
                s._saw_rows(self.tables, cols, rows)
                s.save()
                return s._rows_json(cols, rows, n)
            if kind == "read":
                res, bindings = self._rehearse(conn, staged, sql, params)
                cols, rows = res.columns, _masked(conn, res, bindings)
                n = len(rows)
                stmt = {"kind": "read", "sql": sql, "params": params, "rows": rows if n <= ROWS_KEEP else None,
                        "rows_hash": rows_hash(rows), "nrows": n, "volatile": volatile}
                unit["payload"]["statements"].append(stmt)
                s._saw_rows(self.tables, cols, rows)
                s.save()
                return s._rows_json(cols, rows[:ROWS_KEEP], n)
            s._charge("sql")
            deferred = bool(unresolved)
            res = None if deferred else self._rehearse(conn, staged, sql, params)[0]
        finally:
            conn.close()
        if deferred:
            self._may_name(sql)
        s._may_stage_sql(sql, None if deferred else res.rowcount, params)
        unit = s._db_unit()
        stmt = {"kind": "write", "sql": sql, "params": params, "rowcount": None if deferred else res.rowcount,
                "lastrowid": None, "volatile": volatile}
        if deferred:
            stmt["deferred"] = True
        token, shown = None, []
        if res is not None and res.columns:
            token = new_token()
            stmt.update(token=token, columns=res.columns, nrows=len(res.rows))
            s.state["tokens"][token] = unit["id"]
            shown = [[_placeholder(token, i, c) for c in res.columns] for i in range(len(res.rows))]
        unit["payload"]["statements"].append(stmt)
        unit["updated"] = time.time()
        s.save()
        note = "Staged as change #%d; the database's changes are applied together as one transaction." % unit["n"]
        if deferred:
            return ("Staged as part of change #%d. It uses %s, which doesn't exist yet, so it can't be tried now; it "
                    "runs with the real values when it is applied." % (unit["n"], ", ".join(sorted(unresolved))))
        if token:
            return (json.dumps({"columns": res.columns, "rows": shown[:50], "total": len(shown)}, ensure_ascii=False)
                    + "\n%s The values it returns don't exist until then: use %s.%s and the like exactly as given."
                    % (note, token, res.columns[0]))
        return "OK: %d row(s) would change. %s" % (max(res.rowcount, 0), note)

    def _unresolved(self, value, inside):
        """References not yet real: not applied, and not returned by this transaction's own statements."""
        resolve = self.s.resolver()
        out = set()
        for ref in refs_in(value):
            base = split_ref(ref)[0]
            if base in inside:
                continue
            if not resolve(ref)[0]:
                out.add(ref)
        return out

    def _reads(self, conn, sql, params):
        """Stop here if the person doesn't let the agent read what this statement reads. Returns the tables and views that it reads, by the
        database's own plan for it, which goes through every view."""
        s, limits = self.s, self.s.limits()
        named = rules.tables_in(sql, True)
        if not limits.about("sql") and not s.looks_deeper():
            return named
        conn.simple("SAVEPOINT rehearse_look")
        try:
            plan = conn.query("EXPLAIN (VERBOSE, FORMAT JSON) " + sql, params).rows[0][0]
        except pg.PgError:  # there is no plan for SHOW or CREATE TABLE, and none for what is wrong
            plan = None
        conn.simple("ROLLBACK TO rehearse_look")
        found, texts, alias = [], [], {}
        todo = [(json.loads(plan) if isinstance(plan, str) else plan, None)]
        while todo:
            x, above = todo.pop()
            if isinstance(x, dict):
                if x.get("Relation Name"):
                    found.append((x.get("Schema"), x["Relation Name"]))
                    alias.setdefault(found[-1], set()).add(x.get("Alias") or x["Relation Name"])
                # what a step hands on to the next one can be more than is used: what is used of it stands in that one
                more = x.get("Parent Relationship") in ("Outer", "Inner") and above not in HANDS_ON
                todo += [(v, x.get("Node Type") or above) for k, v in x.items() if k != "Output" or not more]
            elif isinstance(x, list):
                todo += [(v, above) for v in x]
            elif isinstance(x, str):
                texts.append(re.sub(r"'(?:[^']|'')*'", "''", x))
        found = list(dict.fromkeys(found))
        sources = [tuple(r) for r in conn.query(ABOVE, [found + [(None, n.rpartition(".")[2]) for n in named]]).rows] if found or named else []
        if limits.about("sql"):
            no = self._no(limits, conn, sql, plan is not None, found, sources, named, "\n".join(texts), alias)
            if no:
                s.refuse_to_read(no)
        tables = list(dict.fromkeys([t for _, t in sources] + named))
        s.may_read_from(tables, sql)
        return tables

    def _may_name(self, sql):
        """For a statement that can't be tried yet: the tables in its text."""
        limits = self.s.limits()
        for n in rules.tables_in(sql, True) if limits.about("sql") else ():
            no = limits.table([n]) or limits.named_table([n.rpartition(".")[2], n])
            if no:
                self.s.refuse_to_read(no)

    def _no(self, limits, conn, sql, planned, found, sources, named, texts, alias):
        def names(schema, table):
            return [table.lower(), "%s.%s" % (schema, table.lower())] if schema else [table.lower()]
        if MAKES_CODE.match(without_comments(sql)):
            return reading.No("The user doesn't let you read everything in this database, and it can't be told what a program in it reads", True)
        for schema, table in sources + [(None, n) for n in named]:
            if reading.HOLDS_ALL.fullmatch(table.lower()):
                return reading.No("The user doesn't let you read everything in this database, and %s can show it" % table, True)
            no = limits.table(names(schema, table))
            if no:
                return no
            for column in limits.columns_of(names(schema, table)) if found else ():
                here = re.compile(r'(?:"?([^\s".()]+)"?\.)?(?:"?\b%s\b"?|\*)' % re.escape(column).replace(r"\*", r"\w*"), re.I)
                by = alias.get((schema, table))  # with more than one table in a plan, each column stands there with the name of its own
                if any(by is None or (m.group(1) or next(iter(by))) in by for m in here.finditer(texts) if m.group(1) or m.group(0) != "*"):
                    return reading.No("The user doesn't let you read %s.%s" % (table, column), True)
        called = sorted(set(re.findall(r"([A-Za-z_][\w$]*)\"?\s*\(", texts if planned else without_comments(sql))))
        own = [n for n in called if ASKS_ITSELF.fullmatch(n.lower())] or [r[0] for r in conn.query(
            "SELECT p.proname::text FROM json_array_elements_text($1::json) x JOIN pg_catalog.pg_proc p ON p.proname = x JOIN pg_catalog.pg_language l ON l.oid = p.prolang "
            "WHERE l.lanname NOT IN ('internal', 'c') AND p.pronamespace <> 'pg_catalog'::regnamespace LIMIT 1", [called]).rows if called]
        if own:
            return reading.No("The user doesn't let you read everything in this database, and it can't be told what %s() reads" % own[0], True)
        if not limits.has_only("sql"):
            return None
        planned = {t.lower() for _, t in found}
        given = [n for n in named if n not in rules.named_with(sql, True) or n.rpartition(".")[2] in planned]
        for n in given:
            if "." not in n and (any(x.endswith("." + n) for x in given) or {s for s, t in found if t.lower() == n} and {s for s, t in found if t.lower() == n} <= set(CATALOGS)):
                continue  # it stands there with its schema too, or it is one of Postgres' own
            no = None if n.split(".")[0] in CATALOGS else limits.named_table([n.rpartition(".")[2], n])
            if no:
                return no
        below = {tuple(r) for r in conn.query(BELOW, [[(n.rpartition(".")[0] or None, n.rpartition(".")[2]) for n in given]]).rows} if given else set()
        for schema, table in found:
            no = None if schema in CATALOGS or (schema, table) in below else limits.named_table(names(schema, table))
            if no:
                return no
        return None

    def _classify(self, conn, sql, params, later):
        """Read or write: a statement that runs in a read-only transaction is a read. later: something that it may need is only
        there in the rehearsal (a placeholder, a table that is staged), so an error here doesn't say that it's wrong."""
        plain = without_comments(sql)
        only_reads = READ_FIRST.match(plain[_begins(plain):]) and not WRITES_INSIDE.search(plain)
        conn.simple("BEGIN READ ONLY; " + REHEARSAL_SETTINGS)
        try:
            self.tables = self._reads(conn, sql, params)
            return "read", conn.query(sql, params)
        except pg.PgError as e:
            if e.code == "25006":
                if "SELECT FOR" in str(e) and LOCKS.search(plain) and only_reads:
                    raise ToolError("Leave out FOR UPDATE and FOR SHARE: a rehearsal keeps no locks, and approval checks again that the "
                                    "rows are still as you read them.")
                return "write", None
            if later and (e.code.startswith("22") or e.code.startswith("42")):
                return ("read" if only_reads else "write"), None
            raise ToolError("SQL error: %s" % e)
        finally:
            conn.end()

    def _rehearse(self, conn, staged, sql, params):
        """Run the staged writes and then this statement in a transaction, and roll it all back."""
        conn.simple("BEGIN; " + REHEARSAL_SETTINGS)
        try:
            bindings = {}
            for i, w in enumerate(staged, 1):
                if w.get("deferred"):
                    continue
                wsql, wparams, missing = self._fill(w, bindings)
                if missing:
                    continue
                try:
                    r = conn.query(wsql, wparams)
                except pg.PgError as e:
                    raise ToolError("A statement staged earlier fails now, so the database has moved since: %s" % e)
                if w.get("token") and r.columns:
                    bindings[w["token"]] = _bound(r)
            fsql, fparams, missing = self._fill({"sql": sql, "params": params}, bindings)
            self.tables = self._reads(conn, fsql, fparams)
            try:
                res = conn.query(fsql, fparams)
            except pg.PgError as e:
                raise ToolError("SQL error: %s" % e)
            if conn.status == "I":  # nothing that is let through does this
                raise ToolError("That statement ended the transaction it was tried in, so look at the database: something may have "
                                "changed for real.")
            return res, bindings
        finally:
            conn.end()

    def _fill(self, stmt, bindings, resolve=None):
        resolve = resolve or self.s.resolver()

        def both(ref):
            base, path = split_ref(ref)
            if base in bindings:
                return lookup(bindings[base], path)
            return resolve(ref)
        return fill_sql(stmt, both, True)

    # approval

    def replay(self, u, resolve, force=False, dry=False):
        try:
            conn = self._open()
        except (OSError, pg.PgError) as e:
            return None, [{"message": "The database can't be reached (%s): %s" % (self.shown, e), "setup": self.url is None}], True
        try:
            conn.simple("BEGIN ISOLATION LEVEL REPEATABLE READ; " + APPLY_SETTINGS)
            conn.sock.settimeout(330)  # longer than the database itself allows a statement
        except pg.PgError as e:
            conn.close()
            return None, [{"message": "The database won't start a transaction: %s" % e}], True
        tx = Transaction(conn)
        issues, fatal, tainted = [], False, False
        for i, s in enumerate(u["payload"]["statements"], 1):
            try:
                sql, params, missing = self._fill(s, tx.bindings, resolve)
                why = None if missing else refused(sql)
            except ValueError as e:  # staged by an older version, which let this through
                missing, why = [], str(e)
            if why:
                issues.append({"statement": i, "sql": s["sql"], "message": "Statement %d: %s" % (i, why)})
                fatal = True
                break
            if missing:
                if dry:
                    continue  # it needs results that don't exist yet: it is checked for real at its turn
                tx.execute("ROLLBACK")
                tx.close()
                raise Unresolved(missing)
            try:
                res = conn.query(sql, params)
            except pg.PgError as e:
                issues.append({"statement": i, "sql": s["sql"], "message": "Statement %d fails now: %s" % (i, e)})
                fatal = True
                break
            if s.get("token") and res.columns:
                tx.bindings[s["token"]] = _bound(res)
            loose = s.get("volatile") or tainted
            if s["kind"] == "read":
                rows = _masked(conn, res, tx.bindings)
                problem = self.s._compare_rows(i, s, rows[:ROWS_KEEP], rows_hash(rows), len(rows), loose, resolve)
                if problem:
                    issues.append(dict(problem, statement=i, sql=s["sql"]))
            elif s.get("rowcount") is not None and res.rowcount != s["rowcount"]:
                issues.append({"statement": i, "sql": s["sql"], "message": (
                    "Statement %d changes %d row(s) now; it changed %d in the rehearsal." % (
                        i, res.rowcount, s["rowcount"]))})
            if s["kind"] == "write" and s.get("volatile"):
                tainted = True
        if dry or fatal or (issues and not force):
            tx.execute("ROLLBACK")
            tx.close()
            return None, issues, fatal
        return tx, issues, False

    def outcome(self, number, waits=(0,)):
        """What became of a transaction: "committed", "aborted", "in progress", or None if the database can't say."""
        said = None
        for wait in waits:  # it may be starting again
            time.sleep(wait)
            try:
                conn = self._open()
                try:
                    said = conn.query("SELECT txid_status($1::bigint)", [number]).rows[0][0]
                finally:
                    conn.close()
            except (OSError, pg.PgError):
                continue
            if said != "in progress":
                break
        return said

    def recheck(self, r):
        try:
            conn = self._open()
            try:
                conn.simple("BEGIN READ ONLY; " + REHEARSAL_SETTINGS)
                _, rows, digest, n = read_rows(conn.query(r["sql"], r["params"]))
                conn.end()
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001
            return {"key": r["key"], "source": "sql", "what": r["sql"],
                    "message": "This query can't be run again now: %s" % e, "diffs": []}
        if n == r["nrows"] and (r.get("volatile") or digest == r["rows_hash"]):
            return None
        return {"key": r["key"], "source": "sql", "what": r["sql"],
                "message": "This query gives a different answer now (%d row(s), was %d)." % (n, r["nrows"]),
                "diffs": [["rows", json.dumps(r.get("rows", [])[:5], default=str)[:300],
                           json.dumps(rows[:5], default=str)[:300]]]}

    def rebaseline(self, r):
        conn = self._open()
        try:
            conn.simple("BEGIN READ ONLY")
            _, rows, digest, n = read_rows(conn.query(r["sql"], r["params"]))
            conn.end()
        finally:
            conn.close()
        r.update(rows_hash=digest, nrows=n, rows=rows[:50])

    def reset(self):
        pass


class Transaction:
    """The open transaction at approval, as the rest of Rehearse expects it (execute COMMIT or ROLLBACK, close)."""

    def __init__(self, conn):
        self.conn, self.bindings = conn, {}

    def execute(self, sql):
        if self.conn is None or self.conn.sock is None:
            if sql == "COMMIT":
                raise pg.PgError({"M": "the connection had broken before"})
            return
        try:
            said = self.conn.simple(sql)
        except pg.PgError as e:
            if sql == "COMMIT" and e.over:
                raise NoAnswer(str(e))
            raise
        if sql == "COMMIT" and said != "COMMIT":
            raise pg.PgError({"M": "it answered %s" % said})

    def number(self):
        """The transaction's number, by which the database can say afterwards whether it happened."""
        self.conn.simple("SAVEPOINT rehearse")
        try:
            return self.conn.query("SELECT txid_current()").rows[0][0]
        except pg.PgError:  # not quite Postgres
            self.conn.simple("ROLLBACK TO SAVEPOINT rehearse")
            return None

    def close(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    def result(self):
        return {"by_token": self.bindings} if self.bindings else {}


class Bound(dict):
    """What a statement returned, for its placeholders: its first row's fields, and rows; plus (not looked up) the
    table column each value came from."""
    sources = {}


def _bound(res):
    rows = [dict(zip(res.columns, r)) for r in res.rows]
    out = Bound(rows[0] if rows else {})
    out["rows"] = rows
    out.sources = dict(zip(res.columns, res.sources))
    return out


_FK = ("SELECT conrelid::int, conkey::text, confrelid::int, confkey::text FROM pg_constraint WHERE contype = 'f'")


def _foreign_keys(conn):
    """For each table column that references another, the column it references."""
    refs = {}
    for rel, keys, frel, fkeys in conn.query(_FK).rows:
        for a, b in zip(keys.strip("{}").split(","), fkeys.strip("{}").split(",")):
            if a and b:
                refs.setdefault((rel, int(a)), set()).add((frel, int(b)))
    return refs


def _placeholder(token, i, column):
    return "%s.%s" % (token, column) if i == 0 else "%s.rows.%d.%s" % (token, i, column)


def _masked(conn, res, bindings):
    """Rows with the values this transaction's own writes returned shown as their placeholders, so the agent sees
    rh-….id rather than an id that isn't final, and the rows compare the same at approval. A value is replaced only
    where it comes from the same table column, or from a column that references it (a foreign key)."""
    rows = [list(r) for r in res.rows]
    if not bindings:
        return rows
    known = {}  # (table, column number, value) -> placeholder
    for token, bound in bindings.items():
        sources = getattr(bound, "sources", {})
        for i, row in enumerate(bound.get("rows") or []):
            for col, val in row.items():
                src = sources.get(col, (0, 0))
                if val is not None and src[0]:
                    known.setdefault((src[0], src[1], as_text(val)), _placeholder(token, i, col))
    if not known:
        return rows
    refs = None
    for j, src in enumerate(res.sources):
        if not src[0]:
            continue
        if refs is None:
            refs = _foreign_keys(conn)
        targets = {src} | refs.get(src, set())
        for r in rows:
            if r[j] is None:
                continue
            text = as_text(r[j])
            for t in targets:
                hit = known.get((t[0], t[1], text))
                if hit:
                    r[j] = hit
                    break
    return rows
