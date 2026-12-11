"""Workspaces + connections (Sprint 7). A workspace is a folder:
workspaces/<id>/{connection.json, schema_graph.json, pack/, draft-pack/}
pack/ starts as an empty certified skeleton; drafts land in draft-pack/; nothing is
queryable until certified through the normal flow — same governance as the demo.
connection.json holds the connection spec. For Postgres it stores the DSN: workspaces/
is gitignored and local-only; production must replace this with a secret-manager
reference (see docs/known-gaps.md)."""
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
    raise ValueError(f"unsupported connection type {conn_spec['type']} (postgres | sqlite; bigquery via packages.connectors.bigquery)")

def create_workspace(name, conn_spec, include_samples=False, schemas=None):
    test = test_connection(conn_spec)
    wid = f"{_slug(name)}-{uuid.uuid4().hex[:6]}"
    ws = WS_ROOT / wid
    (ws).mkdir(parents=True, exist_ok=True)
    _empty_pack(ws / "pack")
    if conn_spec["type"] == "sqlite":
        con = sqlite3.connect(f"file:{conn_spec['path']}?mode=ro", uri=True)
        graph = crawl_connection(con, "sqlite", include_samples); con.close()
    else:
        import psycopg
        con = psycopg.connect(conn_spec["dsn"], connect_timeout=10)
        graph = crawl_connection(con, "postgres", include_samples, schemas=schemas); con.close()
    (ws / "schema_graph.json").write_text(json.dumps(graph, indent=2, default=str))
    report = run_draft(graph, ws / "draft-pack")
    meta = {"id": wid, "name": name, "connection": conn_spec, "connection_test": test,
            "schemas": graph.get("schemas"), "crawl_notes": graph.get("crawl_notes", []),
            "tables": [t.get("qualified_name") or t["name"] for t in graph["tables"]]}
    cred = ws / "connection.json"
    cred.write_text(json.dumps(meta, indent=2))
    os.chmod(cred, 0o600)  # holds the DSN: owner-only, and no endpoint returns it
    return {**meta, "draft_counts": report["counts"], "avg_confidence": report["avg_confidence"],
            "review_queue_count": len(report["review_queue_lowest_confidence_first"])}

def get_workspace(wid):
    p = WS_ROOT / wid / "connection.json"
    if not p.exists(): raise KeyError(f"workspace {wid} not found")
    return json.loads(p.read_text())

def list_workspaces():
    if not WS_ROOT.exists(): return []
    return [json.loads(p.read_text()) for p in sorted(WS_ROOT.glob("*/connection.json"))]
