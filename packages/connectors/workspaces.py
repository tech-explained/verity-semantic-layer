"""Workspaces + connections (Sprint 7). A workspace is a folder:
workspaces/<id>/{connection.json, schema_graph.json, pack/, draft-pack/}
pack/ starts as an empty certified skeleton; drafts land in draft-pack/; nothing is
queryable until certified through the normal flow — same governance as the demo.
connection.json holds the connection spec. For Postgres it stores the DSN: workspaces/
is gitignored and local-only; production must replace this with a secret-manager
reference (see docs/known-gaps.md)."""
import json, pathlib, re, sqlite3, uuid
import yaml
from packages.pipelines.crawl import crawl_connection
from packages.pipelines.draft import run_draft

ROOT = pathlib.Path(__file__).resolve().parents[2]
WS_ROOT = ROOT / "workspaces"

def _slug(name): return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "workspace"

def _empty_pack(pack_dir):
    for sub in ("entities", "metrics", "joins"): (pack_dir / sub).mkdir(parents=True, exist_ok=True)
    jp = pack_dir / "joins" / "joins.yml"
    if not jp.exists(): jp.write_text(yaml.safe_dump({"joins": []}))

def test_connection(conn_spec):
    """Returns {ok, can_write}. can_write is probed inside a rolled-back transaction —
    a read-only role is the pilot requirement; we report, and warn, rather than block."""
    if conn_spec["type"] == "sqlite":
        con = sqlite3.connect(f"file:{conn_spec['path']}?mode=ro", uri=True)
        con.execute("SELECT 1"); con.close()
        return {"ok": True, "can_write": False, "note": "opened read-only"}
    if conn_spec["type"] == "postgres":
        try: import psycopg
        except ImportError: raise RuntimeError("psycopg not installed: pip install 'psycopg[binary]'")
        con = psycopg.connect(conn_spec["dsn"], connect_timeout=10)
        can_write = False
        try:
            with con.cursor() as cur:
                cur.execute("SELECT 1")
                try:
                    cur.execute("CREATE TEMP TABLE verity_write_probe (x int)")
                    can_write = True
                except Exception: can_write = False
            con.rollback()
        finally: con.close()
        return {"ok": True, "can_write": can_write, "note": "role CAN write — use a read-only role for pilots" if can_write else "role is read-only"}
    raise ValueError(f"unsupported connection type {conn_spec['type']} (postgres | sqlite; bigquery via packages.connectors.bigquery)")

def create_workspace(name, conn_spec, include_samples=False):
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
        graph = crawl_connection(con, "postgres", include_samples); con.close()
    (ws / "schema_graph.json").write_text(json.dumps(graph, indent=2, default=str))
    report = run_draft(graph, ws / "draft-pack")
    meta = {"id": wid, "name": name, "connection": conn_spec, "connection_test": test,
            "tables": [t["name"] for t in graph["tables"]]}
    (ws / "connection.json").write_text(json.dumps(meta, indent=2))
    return {**meta, "draft_counts": report["counts"], "avg_confidence": report["avg_confidence"],
            "review_queue_count": len(report["review_queue_lowest_confidence_first"])}

def get_workspace(wid):
    p = WS_ROOT / wid / "connection.json"
    if not p.exists(): raise KeyError(f"workspace {wid} not found")
    return json.loads(p.read_text())

def list_workspaces():
    if not WS_ROOT.exists(): return []
    return [json.loads(p.read_text()) for p in sorted(WS_ROOT.glob("*/connection.json"))]
