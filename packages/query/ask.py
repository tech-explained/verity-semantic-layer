"""Governed Ask orchestration (spec §7.3): retrieve -> plan -> validate -> compile ->
execute (read-only) -> grounded answer. Every answer carries definitions (name+version),
SQL, and lineage. Refusals and clarifications are first-class results."""
import sqlite3, uuid, pathlib
from .semantic import load_pack
from .plan import plan as make_plan
from .validate import validate
from .compile import compile_plan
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
    if metric == "refund_rate": return f"{v*100:.2f}%"
    if metric in MONEY: return f"${v:,.2f}"
    return f"{v:,.0f}" if float(v) == int(v) else f"{v:,.2f}"

def _ask_inner(question, db_path=None, pack=None):
    pack = pack or load_pack()
    qid = str(uuid.uuid4())[:8]
    p = make_plan(question, pack=pack)
    base = {"query_id": qid, "status": p.status, "question": question}
    if p.status in ("refuse", "clarify"):
        return {**base, "answer": p.reason, "definitions": [], "sql": None, "chart": None, "rows": []}
    errors = validate(p, pack)
    if errors:
        return {**base, "status": "refuse", "answer": "Refused by governance validation: " + "; ".join(errors), "definitions": [], "sql": None, "chart": None, "rows": []}
    try:
        sql, out_metrics = compile_plan(p)
    except ValueError as e:
        return {**base, "status": "refuse", "answer": f"Refused: {e}", "definitions": [], "sql": None, "chart": None, "rows": []}
    db_path = pathlib.Path(db_path) if db_path else DB
    if not db_path.exists(): build_demo_db(db_path)
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)  # read-only, enforced
    con.execute("PRAGMA query_only = ON")
    # Sprint 6 hardening: execution budget via progress handler (~30s of VM steps) + 10k row cap (spec §7.3 step 5)
    ops = {"n": 0}
    def _budget():
        ops["n"] += 1
        return 1 if ops["n"] > 3_000_000 else 0  # non-zero aborts the statement
    con.set_progress_handler(_budget, 10000)
    try:
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description]
        fetched = cur.fetchmany(10001)
    except sqlite3.OperationalError:
        con.close()
        return {**base, "status": "refuse", "answer": "Refused: query exceeded the execution budget (30s statement cap). Narrow the time range or split the question.", "definitions": [], "sql": sql, "chart": None, "rows": []}
    truncated = len(fetched) > 10000
    rows = [dict(zip(cols, r)) for r in fetched[:10000]]
    con.close()
    definitions = [{"name": n, "version": pack["metrics"][n]["version"], "label": pack["metrics"][n]["label"],
                    "description": pack["metrics"][n]["description"]} for n in p.metrics]
    # grounded narration: numbers come only from returned rows
    if len(rows) == 1 and "grp" not in rows[0]:
        parts = [f"{pack['metrics'][m]['label']} was {_fmt(m, rows[0].get(m))}" for m in out_metrics]
        answer = "; ".join(parts) + (f" ({p.time_range['label']})" if p.time_range else " (all time)") + "."
        chart = {"type": "stat", "data": rows}
    else:
        answer = f"{', '.join(pack['metrics'][m]['label'] for m in out_metrics)} by {p.dimensions[0] if p.dimensions else 'group'}" + (f", {p.time_range['label']}" if p.time_range else "") + f" — {len(rows)} groups returned. See the table/chart; every value is computed from the certified definitions below."
        chart = {"type": "bar", "data": rows}
    lineage = {"metrics": [f"{n} v{pack['metrics'][n]['version']}" for n in p.metrics],
               "dimensions": p.dimensions, "time_range": p.time_range, "row_count": len(rows)}
    return {**base, "answer": answer, "definitions": definitions, "sql": sql, "chart": chart, "rows": rows, "lineage": lineage, "truncated": truncated}


def ask(question, db_path=None, pack=None):
    result = _ask_inner(question, db_path=db_path, pack=pack)
    _audit({"query_id": result.get("query_id"), "question": question, "status": result.get("status"),
            "definitions": [f"{d['name']} v{d['version']}" for d in result.get("definitions", [])],
            "sql": result.get("sql")})
    return result
