"""Crawl + profiling (spec §7.2 steps 1-2). Deterministic, no LLM.
Dialects: 'postgres' (information_schema / pg_catalog) and 'sqlite' (PRAGMA) —
same graph output either way, so the draft pipeline never cares which produced it.
Graph: {tables: [{name, row_count, columns: [{name, type, nullable, primary_key,
foreign_key: {table, column} | None, profile: {...}}]}]}
Profiling samples are OFF by default; PII-suspected columns never return raw samples."""
import re
PII_HINTS = ("email", "phone", "name", "address", "ssn", "passport", "dob", "birth")

def _is_pii(col): return any(h in col.lower() for h in PII_HINTS)
def _is_numeric(t): return any(k in t.lower() for k in ("int", "numeric", "decimal", "real", "float", "double", "money"))

def crawl_sqlite(con):
    tables = []
    names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    for t in names:
        cols = []
        # PRAGMA foreign_key_list rows: (id, seq, ref_table, from_col, to_col, on_update, on_delete, match)
        fks = {r[3]: (r[2], r[4]) for r in con.execute(f"PRAGMA foreign_key_list({t})")}
        for cid, name, typ, notnull, dflt, pk in con.execute(f"PRAGMA table_info({t})"):
            fk = fks.get(name)
            cols.append({"name": name, "type": typ or "TEXT", "nullable": not bool(notnull), "primary_key": bool(pk),
                         "foreign_key": {"table": fk[0], "column": fk[1]} if fk else None})
        rc = con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
        tables.append({"name": t, "row_count": rc, "columns": cols})
    return {"dialect": "sqlite", "tables": tables}

def crawl_postgres(con):
    cur = con.cursor()
    cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY table_name")
    tables = []
    for (t,) in cur.fetchall():
        cur.execute("""SELECT c.column_name, c.data_type, c.is_nullable,
          (SELECT count(*) FROM information_schema.table_constraints tc
           JOIN information_schema.key_column_usage k ON tc.constraint_name=k.constraint_name
           WHERE tc.table_name=c.table_name AND tc.constraint_type='PRIMARY KEY' AND k.column_name=c.column_name)
          FROM information_schema.columns c WHERE c.table_name=%s ORDER BY c.ordinal_position""", (t,))
        cols = []
        for name, typ, nullable, is_pk in cur.fetchall():
            cur.execute("""SELECT ccu.table_name, ccu.column_name FROM information_schema.table_constraints tc
              JOIN information_schema.key_column_usage k ON tc.constraint_name=k.constraint_name
              JOIN information_schema.constraint_column_usage ccu ON tc.constraint_name=ccu.constraint_name
              WHERE tc.table_name=%s AND tc.constraint_type='FOREIGN KEY' AND k.column_name=%s""", (t, name))
            fk = cur.fetchone()
            cols.append({"name": name, "type": typ, "nullable": nullable == "YES", "primary_key": bool(is_pk),
                         "foreign_key": {"table": fk[0], "column": fk[1]} if fk else None})
        cur.execute(f'SELECT count(*) FROM "{t}"')
        tables.append({"name": t, "row_count": cur.fetchone()[0], "columns": cols})
    return {"dialect": "postgres", "tables": tables}

def profile(con, graph, include_samples=False):
    q = '"' if graph["dialect"] == "postgres" else ""
    for table in graph["tables"]:
        t = table["name"]
        for col in table["columns"]:
            c = col["name"]
            total = table["row_count"]
            distinct, nulls = con.execute(f"SELECT count(distinct {q}{c}{q}), sum(case when {q}{c}{q} is null then 1 else 0 end) FROM {q}{t}{q}").fetchone() if graph["dialect"] == "sqlite" else (None, None)
            if graph["dialect"] == "postgres":
                cur = con.cursor(); cur.execute(f'SELECT count(distinct "{c}"), count(*) - count("{c}") FROM "{t}"'); distinct, nulls = cur.fetchone()
            prof = {"distinct_count": distinct, "null_count": nulls or 0,
                    "null_rate": round((nulls or 0) / total, 4) if total else 0.0, "pii_suspected": _is_pii(c)}
            if _is_numeric(col["type"]):
                if graph["dialect"] == "sqlite":
                    mn, mx = con.execute(f"SELECT min({c}), max({c}) FROM {t}").fetchone()
                else:
                    cur = con.cursor(); cur.execute(f'SELECT min("{c}"), max("{c}") FROM "{t}"'); mn, mx = cur.fetchone()
                prof["min"], prof["max"] = mn, mx
            if include_samples and not prof["pii_suspected"]:
                if graph["dialect"] == "sqlite":
                    prof["samples"] = [r[0] for r in con.execute(f"SELECT distinct {c} FROM {t} WHERE {c} IS NOT NULL LIMIT 5")]
                else:
                    cur = con.cursor(); cur.execute(f'SELECT distinct "{c}" FROM "{t}" WHERE "{c}" IS NOT NULL LIMIT 5'); prof["samples"] = [r[0] for r in cur.fetchall()]
            elif include_samples and prof["pii_suspected"]:
                prof["samples"] = ["***masked***"]
            col["profile"] = prof
    return graph

def crawl_connection(con, dialect, include_samples=False):
    graph = crawl_sqlite(con) if dialect == "sqlite" else crawl_postgres(con)
    return profile(con, graph, include_samples=include_samples)
