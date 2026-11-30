"""Governed Ask orchestration (spec §7.3): retrieve -> plan -> validate -> compile ->
execute (read-only) -> grounded answer. Every answer carries definitions (name+version),
SQL, and lineage. Refusals and clarifications are first-class results.
Sprint 7: execution is connector-based — conn_spec {"type": "sqlite", "path": ...} or
{"type": "postgres", "dsn": ...} — and compilation falls back to the generic YAML
compiler for certified metrics outside the demo registry."""
import sqlite3, uuid, pathlib
from .semantic import load_pack
from .plan import plan as make_plan
from .validate import validate
from .compile import compile_plan, REGISTRY
from .generic_compile import compile_generic
from .build_demo_db import build as build_demo_db

ROOT = pathlib.Path(__file__).resolve().parents[2]
DB = ROOT / "semantic-demo" / "demo.db"
AUDIT = ROOT / "semantic-demo" / "audit_log.jsonl"

def _audit(entry):
    try:
        import datetime, json as _json
        entry = {**entry, "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
        with open(AUDIT, "a") as f: f.write(_json.dumps(entry) + "\n")
    except Exception:
        pass  # audit must never break answering

MONEY = {"net_revenue", "gross_revenue", "refund_amount", "average_order_value", "gross_margin"}

def _fmt(metric, v):
    if v is None: return "no data"
    if metric == "refund_rate": return f"{float(v)*100:.2f}%"
    if metric in MONEY: return f"${float(v):,.2f}"
    return f"{float(v):,.0f}" if float(v) == int(v) else f"{float(v):,.2f}"

def _execute(sql, conn_spec):
    """Run read-only, return (cols, rows, truncated). Raises on budget/connection errors."""
    if conn_spec and conn_spec.get("type") == "postgres":
        try: import psycopg
        except ImportError: raise RuntimeError("psycopg not installed: pip install 'psycopg[binary]'")
        con = psycopg.connect(conn_spec["dsn"], connect_timeout=10)
        try:
            con.read_only = True
            with con.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '30s'")
                cur.execute(sql)
                cols = [d[0] for d in cur.description]
                fetched = cur.fetchmany(10001)
            return cols, fetched, len(fetched) > 10000
        finally: con.close()
    # sqlite (default demo path)
    db_path = pathlib.Path(conn_spec["path"]) if conn_spec and conn_spec.get("path") else DB
    if not db_path.exists() and db_path == DB: build_demo_db(db_path)
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.execute("PRAGMA query_only = ON")
    ops = {"n": 0}
    def _budget():
        ops["n"] += 1
        return 1 if ops["n"] > 3_000_000 else 0
    con.set_progress_handler(_budget, 10000)
    try:
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description]
        fetched = cur.fetchmany(10001)
    finally: con.close()
    return cols, fetched, len(fetched) > 10000

def _ask_inner(question, db_path=None, pack=None, conn_spec=None):
    pack = pack or load_pack()
    if conn_spec is None and db_path is not None: conn_spec = {"type": "sqlite", "path": str(db_path)}
    dialect = "postgres" if (conn_spec or {}).get("type") == "postgres" else "sqlite"
    qid = str(uuid.uuid4())[:8]
    p = make_plan(question, pack=pack)
    base = {"query_id": qid, "status": p.status, "question": question}
    if p.status in ("refuse", "clarify"):
        return {**base, "answer": p.reason, "definitions": [], "sql": None, "chart": None, "rows": []}
    errors = validate(p, pack)
    if errors:
        return {**base, "status": "refuse", "answer": "Refused by governance validation: " + "; ".join(errors), "definitions": [], "sql": None, "chart": None, "rows": []}
    try:
        if all(m in REGISTRY for m in p.metrics):
            sql, out_metrics = compile_plan(p, dialect=dialect)
        else:
            sql, out_metrics = compile_generic(p, pack, dialect=dialect)
    except ValueError as e:
        return {**base, "status": "refuse", "answer": f"Refused: {e}", "definitions": [], "sql": None, "chart": None, "rows": []}
    try:
        cols, fetched, truncated = _execute(sql, conn_spec)
    except Exception as e:
        return {**base, "status": "refuse", "answer": f"Refused: execution failed or exceeded its budget ({type(e).__name__}). Narrow the question and retry.", "definitions": [], "sql": sql, "chart": None, "rows": []}
    rows = [dict(zip(cols, r)) for r in fetched[:10000]]
    definitions = [{"name": n, "version": pack["metrics"][n]["version"], "label": pack["metrics"][n]["label"],
                    "description": pack["metrics"][n]["description"]} for n in p.metrics]
    if len(rows) == 1 and "grp" not in rows[0]:
        parts = [f"{pack['metrics'][m]['label']} was {_fmt(m, rows[0].get(m))}" for m in out_metrics]
        answer = "; ".join(parts) + (f" ({p.time_range['label']})" if p.time_range else " (all time)") + "."
        chart = {"type": "stat", "data": rows}
    else:
        answer = f"{', '.join(pack['metrics'][m]['label'] for m in out_metrics)} by {p.dimensions[0] if p.dimensions else 'group'}" + (f", {p.time_range['label']}" if p.time_range else "") + f" — {len(rows)} groups returned. See the table/chart; every value is computed from the certified definitions below."
        chart = {"type": "bar", "data": rows}
    lineage = {"metrics": [f"{n} v{pack['metrics'][n]['version']}" for n in p.metrics],
               "dimensions": p.dimensions, "time_range": p.time_range, "row_count": len(rows), "dialect": dialect}
    return {**base, "answer": answer, "definitions": definitions, "sql": sql, "chart": chart, "rows": rows, "lineage": lineage, "truncated": truncated}

def ask(question, db_path=None, pack=None, conn_spec=None):
    result = _ask_inner(question, db_path=db_path, pack=pack, conn_spec=conn_spec)
    _audit({"query_id": result.get("query_id"), "question": question, "status": result.get("status"),
            "definitions": [f"{d['name']} v{d['version']}" for d in result.get("definitions", [])],
            "sql": result.get("sql")})
    return result
