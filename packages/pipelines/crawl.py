"""Crawl + profiling (spec §7.2 steps 1-2; Sprint 8 warehouse-safe rewrite).

Deterministic, no LLM. Dialects: 'postgres' (batched pg_catalog queries) and
'sqlite' (PRAGMA) — same graph output either way, so the draft pipeline never
cares which produced it:

    {dialect, schemas: [schemas actually crawled], tables: [...], crawl_notes: [...]}
    table = {name, schema (None for sqlite), qualified_name, kind
             (table|view|materialized_view), is_partition, row_count (int|None),
             row_count_approx, columns: [...]}
    col   = {name, type, nullable, primary_key,
             foreign_key: {table: qualified_name, column} | None, profile: {...}}

Safety contract (a stranger's warehouse must survive this):
- Postgres: schema allowlist (default = all non-system schemas; system schemas
  are never crawled, even if requested), read-only transaction + statement
  timeout for the whole crawl, approximate row counts from pg_class.reltuples
  with exact count(*) only under a size cap (or when reltuples is unknown),
  one aggregate profiling query per table instead of a scan per column, and a
  profiling row cap above which columns are recorded as profile_skipped rather
  than scanned. Risky queries run inside savepoints, so one timeout /
  permission error / exotic type is recorded in crawl_notes and never kills
  the crawl (an aborted Postgres transaction would otherwise poison it).
- SQLite: quoted identifiers, views included, PRAGMA query_only for the crawl,
  a progress-handler deadline standing in for statement_timeout, same caps.
- Both: identifiers double-quoted everywhere (names may contain spaces or
  quotes), bytea/blob/tsvector/json/array-style columns get null counts only,
  samples OFF by default, and PII-suspected columns never return raw samples,
  observed values, or min/max — counts only.

Nothing here writes to the source database. The connection is left usable:
a transaction we started is rolled back; a caller's pre-existing transaction
is left open (and the notes say read-only could not be guaranteed for it).
"""
import datetime
import decimal
import math
import re
import time
import uuid

# ---------------------------------------------------------------- PII hints
# Token-aware, not substring: "filename"/"category_name"/bare "name" are not
# PII, "customer_email"/"first_name"/"address2"/"zip code" are. This is a
# name-based heuristic, deliberately biased toward flagging: a false positive
# costs a dimension until a human overrides it, a false negative leaks samples.
_PII_TOKENS = {
    "email", "phone", "telephone", "cellphone", "ssn", "password", "passwd",
    "pwd", "passport", "dob", "birth", "birthday", "username", "address",
    "surname", "firstname", "lastname", "fullname", "nickname", "maiden",
    "iban", "postcode", "postalcode", "zipcode", "secret", "token",
}
_PII_PHRASES = {  # adjacent token pairs, checked before the suffix guards
    ("postal", "code"), ("zip", "code"), ("e", "mail"), ("user", "name"),
    ("tax", "id"), ("national", "id"), ("social", "security"),
    ("driver", "license"), ("drivers", "license"), ("credit", "card"),
    ("card", "number"), ("account", "number"), ("routing", "number"),
    ("mobile", "number"), ("contact", "number"), ("api", "key"),
    ("access", "token"), ("auth", "token"), ("given", "name"),
    ("family", "name"), ("legal", "name"), ("display", "name"),
    ("preferred", "name"),
}
_PERSON_TOKENS = {  # "<person>_name" is PII; "category_name" is not
    "first", "last", "full", "middle", "maiden", "customer", "employee",
    "person", "user", "contact", "member", "patient", "student", "owner",
    "client", "guest", "staff", "driver", "applicant", "recipient", "sender",
    "author", "borrower", "tenant", "subscriber", "manager", "doctor",
    "physician", "teacher", "parent", "child", "spouse", "agent", "vendor",
    "passenger", "beneficiary", "guardian",
}
# address_id is a foreign key, email_status/address_type/phone_count are
# ordinary analytics columns — the raw PII is elsewhere. Strong identifiers
# (ssn_id, passport_no handled via token) stay flagged.
_NON_PII_SUFFIXES = {"id", "ids", "key", "fk", "uuid", "guid", "ref", "type",
                     "status", "verified", "confirmed", "count", "flag", "indicator"}
_STRONG_PII = {"ssn", "passport", "password", "passwd"}


def _tokens(name):
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(name))          # camelCase
    s = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", s)                # HTTPServer
    out = []
    for part in re.split(r"[^A-Za-z0-9]+", s.lower()):
        if part:
            out.append(re.sub(r"\d+$", "", part) or part)           # address2 -> address
    return out


# Sprint 10 (theLook live missed users.latitude/longitude and
# events.session_id, and session_id was actively *exempted* by the _id
# suffix guard): precise geo, tracking identifiers, IP variants and
# user_agent are checked BEFORE the suffix guards, exactly as tax_id
# already was. Ordinary foreign keys stay non-PII. City/state/country/
# region stay dimensions — precise coordinates are the PII, not geography.
_GEO_TOKENS = {"latitude", "longitude", "lat", "lng", "lon", "coordinate",
               "coordinates", "geolocation", "gps"}
_TRACKING_TOKENS = {"session", "cookie", "fingerprint", "visitor",
                    "advertising", "gaid", "idfa", "idfv"}
_FREE_TEXT = {"notes", "note", "comment", "comments", "bio", "biography",
              "message", "messages", "description", "remarks", "memo"}
# What makes a table people-shaped for context rules: person PII itself,
# not geo/tracking/free-text (an events table with a session id is not a
# people table, and its `description` is not somebody's bio).
_PERSON_PII_TOKENS = {"email", "phone", "telephone", "cellphone", "ssn",
                      "passport", "dob", "birth", "birthday", "username",
                      "surname", "firstname", "lastname", "fullname", "address"}


def _people_shaped(column_names):
    for name in column_names or []:
        ordered = _tokens(name)
        if not ordered or ordered[-1] in _NON_PII_SUFFIXES:
            continue          # address_id / email_status are not person PII
        toks = set(ordered)
        if toks & _PERSON_PII_TOKENS:
            return True
        if "name" in toks and toks & {"first", "last", "full", "given", "family",
                                      "legal", "middle", "maiden"}:
            return True
    return False


def pii_reason(col, table_columns=None):
    """Why this column is PII-suspected, or None. Every flag carries its
    reason into the profile and the draft YAML — a flag a human cannot
    see the basis for is a flag they will either trust blindly or override
    blindly. Still name+table-context heuristics, still not content
    scanning (known-gaps keeps saying so). `table_columns` is the sibling
    column names, for the context rules: bare `name` and free text are
    PII on a people-shaped table and ordinary columns elsewhere."""
    toks = _tokens(col)
    if not toks:
        return None
    tokset, raw = set(toks), str(col).lower()
    # --- checked before the _id/_key suffix guards, on purpose
    if toks[-1] in ("count", "status", "type", "flag", "indicator", "duration"):
        return None          # session_count / ip_count are analytics, not identifiers
    if (tokset & _TRACKING_TOKENS
            and (len(toks) == 1 or "fingerprint" in tokset
                 or tokset & {"id", "uuid", "guid", "key", "token", "identifier", "hash"})) \
            or ({"device", "anonymous"} & tokset
                and tokset & {"id", "uuid", "guid", "identifier", "fingerprint"}):
        return (f"{col} is a session/device/visitor tracking identifier — "
                "flagged despite the _id exemption that covers ordinary "
                "foreign keys; it follows a person across visits")
    if "ip" in tokset or re.search(r"\bipv[46]\b|_ipv[46]\b", raw) \
            or ("remote" in tokset and tokset & {"addr", "address", "host"}):
        return f"{col} is an IP address / remote host — a personal identifier"
    if ({"user", "agent"} <= tokset) or "useragent" in tokset:
        return (f"{col} is a user-agent string — fingerprinting material, "
                "counts only until a human overrides it")
    pair = next((p for p in zip(toks, toks[1:]) if p in _PII_PHRASES), None)
    if pair:
        return f"{col} matches the PII phrase '{' '.join(pair)}'"
    if toks[-1] in _NON_PII_SUFFIXES and not _STRONG_PII.intersection(toks):
        return None
    if tokset & _GEO_TOKENS or ({"geo", "point"} <= tokset) or "geopoint" in tokset:
        return (f"{col} is a precise geo coordinate — precise location is "
                "PII (city/state/country stay dimensions); override it at "
                "edit time if this is a public store/warehouse location")
    hit = _PII_TOKENS & tokset
    if hit:
        return f"{col} carries the PII token '{sorted(hit)[0]}'"
    if "name" in tokset and _PERSON_TOKENS & tokset:
        return f"{col} is a person's name ({sorted(_PERSON_TOKENS & tokset)[0]}_name shape)"
    # --- table context, not column name alone
    if table_columns and _people_shaped(table_columns):
        if toks == ["name"]:
            return (f"bare 'name' on a people-shaped table (person PII such "
                    "as email/phone/dob is present) — this name is a person, "
                    "unlike category.name")
        if tokset & _FREE_TEXT and len(toks) <= 3:
            return (f"{col} is free text on a people-shaped table — notes "
                    "and bios about people routinely contain personal "
                    "details, so it is suspected and counts-only")
    return None


def _is_pii(col, table_columns=None):
    return pii_reason(col, table_columns) is not None


def apply_pii_context(table):
    """(Re)flag a table's columns with sibling context + reasons. Called
    before any profiling SQL is built, in every dialect, so a context
    flag (customer_list.name) is counts-only by construction, not
    fetched and then regretted."""
    names = [c["name"] for c in table["columns"]]
    for c in table["columns"]:
        reason = pii_reason(c["name"], names)
        prof = c.setdefault("profile", {})
        prof["pii_suspected"] = reason is not None
        prof["pii_reason"] = reason
    return table


# ---------------------------------------------------------------- helpers
def _q(ident):
    """Double-quote an identifier (Postgres and SQLite), escaping quotes."""
    return '"' + str(ident).replace('"', '""') + '"'


def _jsonable(v):
    if isinstance(v, bool) or v is None or isinstance(v, (str, int)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else str(v)
    if isinstance(v, decimal.Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
        return v.isoformat()
    if isinstance(v, uuid.UUID):
        return str(v)
    return str(v)


def _is_timeout(ex):
    return getattr(ex, "sqlstate", None) == "57014" or "statement timeout" in str(ex).lower() \
        or "interrupted" in str(ex).lower()


def _err(ex):
    msg = " ".join(str(ex).split())[:200]
    return f"{type(ex).__name__}: {msg}" if msg else type(ex).__name__


def _is_numeric(t):  # kept for compatibility with older callers
    return any(k in str(t).lower() for k in ("int", "numeric", "decimal", "real", "float", "double", "money"))


# Type categories drive profiling: 'skip' types get null counts only (distinct
# either errors — json, xml — or is a wasteful full detoast — bytea, tsvector,
# arrays); min/max only for numeric and date/timestamp/time.
_PG_SKIP_TYPES = {"bytea", "tsvector", "tsquery", "json", "jsonb", "xml"}
_PG_TEMPORAL = {"date", "timestamp", "timestamptz", "time", "timetz"}


def _pg_category(typname, typcategory, typtype, base_typname, base_category):
    # Domains classify by their base type (Pagila's `year` is an int4 domain).
    if typtype == "d" and base_typname:
        typname, typcategory = base_typname, base_category
    if typname in _PG_SKIP_TYPES or typcategory == "A" or typtype in ("c", "p"):
        return "skip"
    if typcategory == "N":
        return "numeric"
    if typname in _PG_TEMPORAL:
        return "temporal"
    if typcategory == "B":
        return "boolean"
    if typcategory in ("S", "E"):
        return "text"
    return "other"  # uuid, inet, interval, ranges, ...: distinct/nulls only


def _sqlite_category(declared):
    t = (declared or "TEXT").upper()
    if any(k in t for k in ("BLOB", "JSON", "BYTEA")):
        return "skip"
    if "BOOL" in t:
        return "boolean"
    if any(k in t for k in ("DATE", "TIME")):
        return "temporal"
    if any(k in t for k in ("INT", "REAL", "FLOA", "DOUB", "NUMERIC", "DECIMAL", "MONEY")):
        return "numeric"
    return "text"


# ---------------------------------------------------------------- profiling
def _profile_table(table, relation_sql, run, include_samples, profile_cap_rows, notes):
    """run(sql) -> rows, raising on failure; risky-query isolation (savepoint /
    deadline) is the dialect runner's job. One aggregate query per table where
    feasible, then small distinct-value queries for low-cardinality columns."""
    label = table["qualified_name"]
    cols = table["columns"]
    for col in cols:
        col["profile"] = {"distinct_count": None, "null_count": None, "null_rate": None}
    apply_pii_context(table)   # sibling context + a reason per flag, before any SQL
    if not cols:
        return
    rc = table["row_count"]
    if rc is not None and rc > profile_cap_rows:
        reason = (f"row_count {rc} exceeds profile_cap_rows {profile_cap_rows} — "
                  "per-column distinct/null/min/max scans skipped")
        for col in cols:
            col["profile"]["profile_skipped"] = reason
            if include_samples and col["profile"]["pii_suspected"]:
                col["profile"]["samples"] = ["***masked***"]
        notes.append(f"{label}: profiling skipped ({reason})")
        return

    def col_exprs(col):
        c, cat, pii = _q(col["name"]), col["_category"], col["profile"]["pii_suspected"]
        distinct = "NULL" if cat == "skip" else f"count(DISTINCT {c})"
        # No min/max for PII either: min(date_of_birth) is somebody's real DOB.
        minmax = cat in ("numeric", "temporal") and not pii
        return [distinct, f"count(*) - count({c})",
                f"min({c})" if minmax else "NULL", f"max({c})" if minmax else "NULL"]

    stats = {}   # id(col) -> (distinct, nulls, min, max)
    total = None
    exprs = [e for col in cols for e in col_exprs(col)]
    try:
        row = run(f"SELECT count(*), {', '.join(exprs)} FROM {relation_sql}")[0]
        total = row[0]
        for i, col in enumerate(cols):
            stats[id(col)] = row[1 + 4 * i: 5 + 4 * i]
    except Exception as ex:
        # No per-column retry after a timeout (it would just time out N times)
        # or when the whole relation is unreadable: 42501 permission denied,
        # 55000 unpopulated materialized view, 42P01 relation vanished.
        if _is_timeout(ex) or getattr(ex, "sqlstate", None) in ("42501", "55000", "42P01"):
            reason = f"profiling query {'timed out' if _is_timeout(ex) else 'failed'} ({_err(ex)})"
            for col in cols:
                col["profile"]["profile_skipped"] = reason
                if include_samples and col["profile"]["pii_suspected"]:
                    col["profile"]["samples"] = ["***masked***"]
            notes.append(f"{label}: {reason}")
            return
        notes.append(f"{label}: aggregate profiling failed ({_err(ex)}); retrying per column")
        try:
            total = run(f"SELECT count(*) FROM {relation_sql}")[0][0]
        except Exception:
            total = rc
        for col in cols:
            try:
                stats[id(col)] = run(f"SELECT {', '.join(col_exprs(col))} FROM {relation_sql}")[0]
            except Exception as cex:
                col["profile"]["profile_skipped"] = f"profiling failed ({_err(cex)})"
                notes.append(f"{label}.{col['name']}: profiling failed ({_err(cex)})")

    for col in cols:
        prof, cat = col["profile"], col["_category"]
        if id(col) not in stats:
            if include_samples and prof["pii_suspected"]:
                prof["samples"] = ["***masked***"]
            continue
        distinct, nulls, mn, mx = stats[id(col)]
        prof["distinct_count"] = int(distinct) if distinct is not None else None
        prof["null_count"] = int(nulls) if nulls is not None else None
        prof["null_rate"] = round(prof["null_count"] / total, 4) if total and prof["null_count"] is not None else None
        if cat == "skip":
            prof["profile_skipped"] = f"type {col['type']} not profiled for distinct/min/max (null count only)"
        if cat in ("numeric", "temporal") and not prof["pii_suspected"]:
            for key, v in (("min", mn), ("max", mx)):
                if v is None:
                    continue
                v = _jsonable(v)
                if cat == "numeric" and not isinstance(v, (int, float)):
                    try:
                        v = float(v)
                    except (TypeError, ValueError):
                        continue  # dynamically-typed SQLite column holding text
                prof[key] = v
        if prof["pii_suspected"]:
            if include_samples:
                prof["samples"] = ["***masked***"]
            continue  # counts only: never observed_values, samples, or min/max
        if cat == "skip" or prof["distinct_count"] is None:
            continue
        c = _q(col["name"])
        if prof["distinct_count"] <= 20:
            if prof["distinct_count"] == 0:
                prof["observed_values"] = []
            else:
                try:
                    vals = [_jsonable(r[0]) for r in
                            run(f"SELECT DISTINCT {c} FROM {relation_sql} WHERE {c} IS NOT NULL LIMIT 21")]
                    if len(vals) <= 20:  # >20 means the table changed under us; drop it
                        try:
                            prof["observed_values"] = sorted(vals)
                        except TypeError:  # mixed dynamic types (SQLite)
                            prof["observed_values"] = sorted(vals, key=lambda v: (type(v).__name__, str(v)))
                except Exception as ex:
                    notes.append(f"{label}.{col['name']}: observed-values query failed ({_err(ex)})")
        if include_samples:
            if "observed_values" in prof:
                prof["samples"] = prof["observed_values"][:5]
            else:
                try:
                    prof["samples"] = [_jsonable(r[0]) for r in
                                       run(f"SELECT DISTINCT {c} FROM {relation_sql} WHERE {c} IS NOT NULL LIMIT 5")]
                except Exception as ex:
                    notes.append(f"{label}.{col['name']}: sample query failed ({_err(ex)})")


def _finish(graph):
    for table in graph["tables"]:
        for col in table["columns"]:
            col.pop("_category", None)
    return graph


# ---------------------------------------------------------------- Postgres
_PG_KINDS = {"r": "table", "p": "table", "v": "view", "m": "materialized_view"}


def _is_system_schema(name):
    return name in ("pg_catalog", "information_schema", "pg_toast") or name.startswith("pg_temp")


def _crawl_postgres(con, include_samples, schemas, profile_cap_rows, exact_count_cap, statement_timeout_s):
    notes = []
    status = getattr(getattr(con, "info", None), "transaction_status", None)
    idle = getattr(status, "name", str(status)) in ("IDLE", "0", "None")
    orig_read_only, orig_autocommit = getattr(con, "read_only", None), getattr(con, "autocommit", False)
    changed = False
    read_only_applied = None

    def query(sql, params=None):
        with con.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall() if cur.description else []

    def run(sql, params=None):
        """Risky query inside a savepoint: a timeout/error rolls back to the
        savepoint instead of aborting the whole crawl transaction."""
        with con.transaction():
            return query(sql, params)

    prev_timeout = None
    try:
        if idle:
            try:
                if orig_autocommit:
                    con.autocommit = False
                con.read_only = True
                changed = True
                read_only_applied = "read-only transaction (connection read_only=True)"
            except Exception:
                try:
                    query("SET TRANSACTION READ ONLY")  # first statement of the transaction
                    read_only_applied = "read-only transaction (SET TRANSACTION READ ONLY)"
                except Exception as ex:
                    notes.append(f"could not set read-only transaction ({_err(ex)}); "
                                 "crawl issues SELECTs only, but the role should be read-only")
        else:
            notes.append("connection was already in a transaction: read-only could not be "
                         "guaranteed for this crawl (SELECTs only; caller's transaction left open)")
            try:
                prev_timeout = query("SELECT current_setting('statement_timeout')")[0][0]
            except Exception:
                prev_timeout = None
        if read_only_applied:
            notes.append(read_only_applied)
        if statement_timeout_s:
            ms = int(statement_timeout_s * 1000)
            query("SELECT set_config('statement_timeout', %s, true)", (str(ms),))
            notes.append(f"statement_timeout {statement_timeout_s}s applied (SET LOCAL)")

        # ---- schema allowlist
        existing = [r[0] for r in query("SELECT nspname FROM pg_namespace ORDER BY nspname")]
        if schemas is None:
            chosen = [s for s in existing if not _is_system_schema(s)]
        else:
            chosen = []
            for s in schemas:
                if _is_system_schema(s):
                    notes.append(f"schema {s!r} is a system schema — never crawled, skipped")
                elif s not in existing:
                    notes.append(f"schema {s!r} requested but does not exist — skipped")
                elif s not in chosen:
                    chosen.append(s)
            chosen.sort()
        graph = {"dialect": "postgres", "schemas": chosen, "tables": [], "crawl_notes": notes}
        if not chosen:
            notes.append("no schemas to crawl")
            return graph

        # ---- batched catalog: relations, columns, constraints (3 queries total)
        rel_rows = query(
            """SELECT n.nspname, c.relname, c.relkind, c.relispartition, c.reltuples
               FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname = ANY(%s) AND c.relkind IN ('r', 'p', 'v', 'm')
               ORDER BY n.nspname, c.relname""", (chosen,))
        col_rows = query(
            """SELECT n.nspname, c.relname, a.attname, a.attnotnull,
                      format_type(a.atttypid, a.atttypmod), t.typname, t.typcategory, t.typtype,
                      bt.typname, bt.typcategory
               FROM pg_attribute a
               JOIN pg_class c ON c.oid = a.attrelid
               JOIN pg_namespace n ON n.oid = c.relnamespace
               JOIN pg_type t ON t.oid = a.atttypid
               LEFT JOIN pg_type bt ON bt.oid = t.typbasetype
               WHERE n.nspname = ANY(%s) AND c.relkind IN ('r', 'p', 'v', 'm')
                 AND a.attnum > 0 AND NOT a.attisdropped
               ORDER BY n.nspname, c.relname, a.attnum""", (chosen,))
        con_rows = query(
            """SELECT n.nspname, c.relname, con.contype,
                      (SELECT array_agg(a.attname ORDER BY k.ord)
                         FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
                         JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum),
                      fn.nspname, fc.relname,
                      (SELECT array_agg(a.attname ORDER BY k.ord)
                         FROM unnest(con.confkey) WITH ORDINALITY AS k(attnum, ord)
                         JOIN pg_attribute a ON a.attrelid = fc.oid AND a.attnum = k.attnum)
               FROM pg_constraint con
               JOIN pg_class c ON c.oid = con.conrelid
               JOIN pg_namespace n ON n.oid = c.relnamespace
               LEFT JOIN pg_class fc ON fc.oid = con.confrelid
               LEFT JOIN pg_namespace fn ON fn.oid = fc.relnamespace
               WHERE n.nspname = ANY(%s) AND con.contype IN ('p', 'f')""", (chosen,))

        tables, by_key = [], {}
        for schema, name, relkind, is_part, reltuples in rel_rows:
            table = {"name": name, "schema": schema, "qualified_name": f"{schema}.{name}",
                     "kind": _PG_KINDS[relkind], "is_partition": bool(is_part),
                     "row_count": None, "row_count_approx": False, "columns": [],
                     "_reltuples": reltuples}
            tables.append(table)
            by_key[(schema, name)] = table
        for schema, rel, attname, notnull, fmt, typname, typcat, typtype, base, base_cat in col_rows:
            table = by_key.get((schema, rel))
            if table is None:
                continue
            # format_type schema-qualifies user types outside the search path and
            # information_schema calls them USER-DEFINED; the real name is typname
            # (mpaa_rating, year). Built-ins keep format_type: numeric(5,2),
            # character varying(45), timestamp with time zone, text[].
            display = typname if typtype in ("e", "d", "c", "r", "m") else fmt
            table["columns"].append({
                "name": attname, "type": display, "nullable": not bool(notnull),
                "primary_key": False, "foreign_key": None,
                "_category": _pg_category(typname, typcat, typtype, base, base_cat)})
        for schema, rel, contype, local_cols, f_schema, f_rel, f_cols in con_rows:
            table = by_key.get((schema, rel))
            if table is None or not local_cols:
                continue
            cols = {c["name"]: c for c in table["columns"]}
            if contype == "p":
                for name in local_cols:
                    if name in cols:
                        cols[name]["primary_key"] = True
            elif contype == "f" and f_rel and f_cols:
                # Composite FKs map column-by-column; target may sit outside the
                # allowlist — the constraint metadata is still reported honestly.
                for name, target in zip(local_cols, f_cols):
                    if name in cols:
                        cols[name]["foreign_key"] = {"table": f"{f_schema}.{f_rel}", "column": target}

        # ---- row counts: reltuples unless small/unknown, exact under the timeout
        for table in tables:
            reltuples = table.pop("_reltuples")
            relation = f"{_q(table['schema'])}.{_q(table['name'])}"
            # reltuples = -1 means never vacuumed/analyzed (freshly loaded DBs):
            # unknown, so eligible for an exact count, protected by the timeout.
            if table["kind"] != "view" and reltuples is not None and reltuples >= exact_count_cap:
                table["row_count"] = int(round(reltuples))
                table["row_count_approx"] = True
                continue
            try:
                table["row_count"] = int(run(f"SELECT count(*) FROM {relation}")[0][0])
            except Exception as ex:
                table["row_count"] = None
                notes.append(f"{table['qualified_name']}: exact row count failed ({_err(ex)}); row_count=None")

        graph["tables"] = tables
        for table in tables:
            _profile_table(table, f"{_q(table['schema'])}.{_q(table['name'])}", run,
                           include_samples, profile_cap_rows, notes)
        return _finish(graph)
    finally:
        if idle:
            try:
                con.rollback()
            except Exception:
                pass
            if changed:
                try:
                    con.read_only = orig_read_only
                    con.autocommit = orig_autocommit
                except Exception:
                    pass
        elif prev_timeout is not None:
            try:
                query("SELECT set_config('statement_timeout', %s, true)", (prev_timeout,))
            except Exception:
                pass


# ---------------------------------------------------------------- SQLite
def _crawl_sqlite(con, include_samples, schemas, profile_cap_rows, statement_timeout_s):
    notes = []
    if schemas:
        notes.append(f"schemas allowlist {list(schemas)!r} ignored for sqlite (single database)")
    prev_query_only = None
    try:
        prev_query_only = con.execute("PRAGMA query_only").fetchone()[0]
        con.execute("PRAGMA query_only = ON")
        notes.append("read-only crawl (PRAGMA query_only = ON)")
    except Exception as ex:
        notes.append(f"could not set PRAGMA query_only ({_err(ex)}); crawl issues SELECTs only")

    deadline = [None]
    if statement_timeout_s:
        # SQLite has no statement_timeout; a progress handler aborting past a
        # per-query deadline is the equivalent. Only armed around data queries.
        con.set_progress_handler(lambda: 1 if deadline[0] and time.monotonic() > deadline[0] else 0, 1000)
        notes.append(f"per-query deadline {statement_timeout_s}s applied (progress handler)")

    def run(sql):
        deadline[0] = time.monotonic() + statement_timeout_s if statement_timeout_s else None
        try:
            return con.execute(sql).fetchall()
        finally:
            deadline[0] = None

    try:
        rel_rows = con.execute(
            "SELECT name, type FROM sqlite_master WHERE type IN ('table', 'view') "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
        info = {name: con.execute(f"PRAGMA table_info({_q(name)})").fetchall() for name, _ in rel_rows}
        tables = []
        for name, kind in rel_rows:
            cols = []
            for _cid, cname, typ, notnull, _dflt, pk in info[name]:
                cols.append({"name": cname, "type": typ or "TEXT", "nullable": not bool(notnull),
                             "primary_key": bool(pk), "foreign_key": None,
                             "_category": _sqlite_category(typ)})
            if kind == "table":
                by_name = {c["name"]: c for c in cols}
                # foreign_key_list: (id, seq, ref_table, from_col, to_col, ...) —
                # to_col is None when the FK implicitly targets the primary key.
                for _id, seq, ref, from_col, to_col, *_ in con.execute(f"PRAGMA foreign_key_list({_q(name)})"):
                    if to_col is None:
                        ref_pks = [r[1] for r in sorted((r for r in info.get(ref, []) if r[5]), key=lambda r: r[5])]
                        to_col = ref_pks[seq] if seq < len(ref_pks) else None
                    if from_col in by_name and to_col:
                        by_name[from_col]["foreign_key"] = {"table": ref, "column": to_col}
            table = {"name": name, "schema": None, "qualified_name": name,
                     "kind": "view" if kind == "view" else "table", "is_partition": False,
                     "row_count": None, "row_count_approx": False, "columns": cols}
            try:
                table["row_count"] = int(run(f"SELECT count(*) FROM {_q(name)}")[0][0])
            except Exception as ex:
                notes.append(f"{name}: exact row count failed ({_err(ex)}); row_count=None")
            tables.append(table)
        graph = {"dialect": "sqlite", "schemas": [], "tables": tables, "crawl_notes": notes}
        for table in tables:
            _profile_table(table, _q(table["name"]), run, include_samples, profile_cap_rows, notes)
        return _finish(graph)
    finally:
        if statement_timeout_s:
            con.set_progress_handler(None, 0)
        if prev_query_only is not None:
            try:
                con.execute(f"PRAGMA query_only = {int(prev_query_only)}")
            except Exception:
                pass


def crawl_connection(con, dialect, include_samples=False, schemas=None,
                     profile_cap_rows=1_000_000, exact_count_cap=100_000, statement_timeout_s=15):
    """Crawl + profile a database connection. See module docstring for the
    graph shape and the safety contract. `schemas` is a Postgres allowlist
    (None = all non-system schemas); caps and the statement timeout bound every
    data scan; failures land in crawl_notes / profile_skipped, never as crashes."""
    if dialect == "sqlite":
        return _crawl_sqlite(con, include_samples, schemas, profile_cap_rows, statement_timeout_s)
    if dialect == "postgres":
        return _crawl_postgres(con, include_samples, schemas, profile_cap_rows,
                               exact_count_cap, statement_timeout_s)
    raise ValueError(f"unsupported dialect {dialect!r} (postgres | sqlite)")
