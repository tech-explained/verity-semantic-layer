"""Workspaces + connections (Sprint 7). A workspace is a folder:
workspaces/<id>/{connection.json, schema_graph.json, pack/, draft-pack/}
pack/ starts as an empty certified skeleton; drafts land in draft-pack/; nothing is
queryable until certified through the normal flow — same governance as the demo.
connection.json holds the connection spec. For Postgres it stores the DSN: workspaces/
is gitignored and local-only; production must replace this with a secret-manager
reference (see docs/known-gaps.md).

Sprint 9: BigQuery workspaces store NO credential, ever — billing/data project,
dataset allowlist, location and caps only (auth is ADC on the server). The crawl
is priced and approved before a workspace directory exists, so a refused crawl
leaves nothing behind and bills nothing."""
import json, os, pathlib, re, sqlite3, uuid
import yaml
from packages.pipelines.crawl import crawl_connection
from packages.pipelines.draft import run_draft

ROOT = pathlib.Path(__file__).resolve().parents[2]
WS_ROOT = pathlib.Path(os.environ.get("VERITY_WORKSPACES") or ROOT / "workspaces")

def _slug(name): return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "workspace"

def _empty_pack(pack_dir):
    for sub in ("entities", "metrics", "joins"): (pack_dir / sub).mkdir(parents=True, exist_ok=True)
    jp = pack_dir / "joins" / "joins.yml"
    if not jp.exists(): jp.write_text(yaml.safe_dump({"joins": []}))

def test_connection(conn_spec):
    """Returns {ok, can_write}. Sprint 8: can_write is read from actual privileges
    (superuser/createdb, or INSERT/UPDATE/DELETE/TRUNCATE on any user table). The
    old temp-table probe said "can write" for read-only roles too, since Postgres
    lets them create temp tables. A read-only role is the pilot requirement; we
    report, and warn, rather than block."""
    if conn_spec["type"] == "sqlite":
        con = sqlite3.connect(f"file:{conn_spec['path']}?mode=ro", uri=True)
        con.execute("SELECT 1"); con.close()
        return {"ok": True, "can_write": False, "note": "opened read-only"}
    if conn_spec["type"] == "postgres":
        try: import psycopg
        except ImportError: raise RuntimeError("psycopg not installed: pip install 'psycopg[binary]'")
        con = psycopg.connect(conn_spec["dsn"], connect_timeout=10)
        try:
            with con.cursor() as cur:
                cur.execute("SELECT 1")
                cur.execute("""SELECT COALESCE((SELECT rolsuper OR rolcreaterole OR rolcreatedb
                                                  FROM pg_roles WHERE rolname = current_user), false),
                                      EXISTS (SELECT 1 FROM pg_class c
                                              JOIN pg_namespace n ON n.oid = c.relnamespace
                                              WHERE c.relkind IN ('r','p','v','m')
                                                AND n.nspname NOT IN ('pg_catalog','information_schema')
                                                AND (has_table_privilege(c.oid,'INSERT')
                                                  OR has_table_privilege(c.oid,'UPDATE')
                                                  OR has_table_privilege(c.oid,'DELETE')
                                                  OR has_table_privilege(c.oid,'TRUNCATE')))""")
                privileged, writable = cur.fetchone()
            con.rollback()
        finally: con.close()
        can_write = bool(privileged or writable)
        return {"ok": True, "can_write": can_write, "note": "role CAN write — use a read-only role for pilots" if can_write else "role is read-only"}
    if conn_spec["type"] == "bigquery":
        from packages.connectors import bigquery as bq
        spec = bq.normalize_spec(conn_spec)
        client = bq.connect(spec["billing_project"], spec["location"])
        list(client.list_tables(f"{spec['data_project']}.{spec['datasets'][0]}"))  # free metadata
        return _bigquery_test()
    raise ValueError(f"unsupported connection type {conn_spec['type']} (postgres | sqlite | bigquery)")

def _bigquery_test():
    # Write access is NOT probed: probing means attempting a write in someone's
    # warehouse, and IAM introspection needs permissions a read-only identity
    # should not have. Unknown, said plainly, with the identity to use instead.
    return {"ok": True, "can_write": None,
            "note": "BigQuery via Application Default Credentials; write access not "
                    "probed (Verity only ever issues compiler SELECTs and metadata reads) "
                    "— use bigquery.jobUser on the billing project + dataViewer on the "
                    "allowlisted datasets, nothing wider"}

def create_workspace(name, conn_spec, include_samples=False, schemas=None, stored_spec=None,
                     approved_crawl_budget_bytes=None):
    """`stored_spec` is what connection.json records when it must differ from
    the spec used to crawl — trial mode crawls with an env DSN and stores only
    a credential-free alias; a production secret-manager reference would use
    the same seam. Defaults to conn_spec (local behaviour, unchanged).
    BigQuery additionally requires `approved_crawl_budget_bytes`: the server
    re-prices the crawl and refuses (CrawlBudgetError, carrying the fresh
    preview) if it exceeds the approval or the workspace crawl budget."""
    notes = []
    if conn_spec.get("type") == "bigquery":
        from packages.connectors import bigquery as bq
        conn_spec = bq.normalize_spec({**conn_spec, "datasets": conn_spec.get("datasets") or schemas})
        stored_spec = conn_spec          # non-secret by construction; nothing to swap out
        if include_samples:
            notes.append("bigquery: sample values are never fetched (low-cardinality "
                         "observed values only, PII counts only), whatever the form asked for")
        graph = bq.crawl_bigquery(conn_spec,
                                  approved_crawl_budget_bytes=approved_crawl_budget_bytes)
        test = _bigquery_test()
    else:
        test = test_connection(conn_spec)
        if conn_spec["type"] == "sqlite":
            con = sqlite3.connect(f"file:{conn_spec['path']}?mode=ro", uri=True)
            graph = crawl_connection(con, "sqlite", include_samples); con.close()
        else:
            import psycopg
            con = psycopg.connect(conn_spec["dsn"], connect_timeout=10)
            graph = crawl_connection(con, "postgres", include_samples, schemas=schemas); con.close()
    # Directory only after a successful crawl: a refused/failed connection
    # leaves no half-workspace for the UI to explain.
    wid = f"{_slug(name)}-{uuid.uuid4().hex[:6]}"
    ws = WS_ROOT / wid
    (ws).mkdir(parents=True, exist_ok=True)
    _empty_pack(ws / "pack")
    (ws / "schema_graph.json").write_text(json.dumps(graph, indent=2, default=str))
    report = run_draft(graph, ws / "draft-pack")
    meta = {"id": wid, "name": name, "connection": stored_spec or conn_spec, "connection_test": test,
            "schemas": graph.get("schemas"), "crawl_notes": notes + graph.get("crawl_notes", []),
            "tables": [t.get("qualified_name") or t["name"] for t in graph["tables"]]}
    if graph.get("cost") is not None:
        meta["crawl_cost"] = graph["cost"]
    cred = ws / "connection.json"
    cred.write_text(json.dumps(meta, indent=2))
    os.chmod(cred, 0o600)  # may hold a DSN: owner-only, and no endpoint returns it raw
    return {**meta, "draft_counts": report["counts"], "avg_confidence": report["avg_confidence"],
            "review_queue_count": len(report["review_queue_lowest_confidence_first"])}

def get_workspace(wid):
    p = WS_ROOT / wid / "connection.json"
    if not p.exists(): raise KeyError(f"workspace {wid} not found")
    return json.loads(p.read_text())

def list_workspaces():
    if not WS_ROOT.exists(): return []
    return [json.loads(p.read_text()) for p in sorted(WS_ROOT.glob("*/connection.json"))]

def update_caps(wid, per_query_cap_bytes=None, crawl_budget_bytes=None, editor="unknown"):
    """Raise/lower a BigQuery workspace's caps, deliberately. This is the only
    way a budget moves: a question never raises its own, an over-cap refusal
    never retries itself bigger, and every change lands in the workspace audit
    log with the old and new numbers."""
    import datetime
    meta = get_workspace(wid)
    if (meta.get("connection") or {}).get("type") != "bigquery":
        raise ValueError("caps are a BigQuery workspace setting (Postgres/SQLite are "
                         "bounded by timeouts and row caps, not bytes)")
    updates = {k: v for k, v in (("per_query_cap_bytes", per_query_cap_bytes),
                                 ("crawl_budget_bytes", crawl_budget_bytes)) if v is not None}
    if not updates:
        raise ValueError("send per_query_cap_bytes and/or crawl_budget_bytes")
    for k, v in updates.items():
        if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
            raise ValueError(f"{k} must be a positive integer number of bytes")
    before = {k: meta["connection"].get(k) for k in updates}
    meta["connection"].update(updates)
    cred = WS_ROOT / wid / "connection.json"
    cred.write_text(json.dumps(meta, indent=2)); os.chmod(cred, 0o600)
    entry = {"action": "caps_changed", "by": editor, "before": before, "after": updates,
             "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
    with open(WS_ROOT / wid / "audit_log.jsonl", "a") as f:
        f.write(json.dumps(entry) + "\n")
    return {"workspace": wid, "connection": meta["connection"], **entry}
