"""Governed Ask orchestration (spec §7.3): retrieve -> plan -> validate -> compile ->
execute (read-only) -> grounded answer. Every answer carries definitions (name+version),
SQL, and lineage. Refusals and clarifications are first-class results.

Sprint 8: no warehouse is known to this file. The time anchor for relative
periods ("last month") is observed from the actual data — max(time_dimension)
of the metric the question retrieved — falling back to today. Value formatting
comes from each metric's certified `format`. A caller may pass an
`extra_compiler` for pack-specific metric shapes the generic compiler refuses
(the demo pack does this; see packages/demo); workspaces never do.
"""
import datetime, decimal, pathlib, re, sqlite3, uuid
from .semantic import load_pack
from .plan import plan as make_plan, MONTHS
from .retrieve import retrieve
from .validate import validate
from .compile import quote_ident
from .generic_compile import compile_generic

ROOT = pathlib.Path(__file__).resolve().parents[2]
DB = ROOT / "semantic-demo" / "demo.db"
AUDIT = ROOT / "semantic-demo" / "audit_log.jsonl"

def _audit(entry, audit_path=None):
    try:
        import json as _json
        entry = {**entry, "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
        with open(audit_path or AUDIT, "a") as f: f.write(_json.dumps(entry, default=str) + "\n")
    except Exception:
        pass  # audit must never break answering

def _fmt(metric_def, v):
    if v is None: return "no data"
    fmt = (metric_def or {}).get("format")
    if fmt == "percent": return f"{float(v)*100:.2f}%"
    if fmt == "money": return f"${float(v):,.2f}"
    return f"{float(v):,.0f}" if float(v) == int(float(v)) else f"{float(v):,.2f}"

def jsonable(v):
    if isinstance(v, decimal.Decimal): return float(v)
    if isinstance(v, (datetime.date, datetime.datetime)): return v.isoformat()
    if isinstance(v, (bytes, bytearray)): return "<binary>"
    return v

def execute_readonly(sql, conn_spec, timeout_s=30, row_cap=10000):
    """Run read-only with a statement budget. Returns (cols, rows, truncated)."""
    if conn_spec and conn_spec.get("type") == "postgres":
        try: import psycopg
        except ImportError: raise RuntimeError("psycopg not installed: pip install 'psycopg[binary]'")
        con = psycopg.connect(conn_spec["dsn"], connect_timeout=10)
        try:
            con.read_only = True
            with con.cursor() as cur:
                cur.execute(f"SET LOCAL statement_timeout = '{int(timeout_s)}s'")
                cur.execute(sql)
                cols = [d[0] for d in cur.description]
                fetched = cur.fetchmany(row_cap + 1)
            con.rollback()
            return cols, fetched, len(fetched) > row_cap
        finally: con.close()
    db_path = pathlib.Path(conn_spec["path"]) if conn_spec and conn_spec.get("path") else DB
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
        fetched = cur.fetchmany(row_cap + 1)
    finally: con.close()
    return cols, fetched, len(fetched) > row_cap

def _needs_anchor(q):
    if re.search(r"\b(last|this)\s+(month|quarter|year|3 months)\b", q):
        return True
    return any(re.search(rf"\b{m}\b", q) for m in MONTHS) and not re.search(r"\b(19|20)\d\d\b", q)

def observe_anchor(question, pack, conn_spec):
    """max(time_dimension) of the retrieved metric, in the real warehouse."""
    if not _needs_anchor(question.lower()):
        return None
    for h in retrieve(question, pack):
        name = h.get("metric") or (h.get("metrics") or [None])[0]
        td = (pack["metrics"].get(name) or {}).get("time_dimension") if name else None
        if not td:
            continue
        table = str(td).rsplit(".", 1)[0]
        try:
            _, rows, _ = execute_readonly(
                f"SELECT max({quote_ident(td)}) FROM {quote_ident(table)}",
                conn_spec, timeout_s=10, row_cap=1)
        except Exception:
            return None
        v = rows[0][0] if rows else None
        if isinstance(v, datetime.datetime): return v.date()
        if isinstance(v, datetime.date): return v
        if v:
            try: return datetime.date.fromisoformat(str(v)[:10])
            except ValueError: return None
    return None

def _ask_inner(question, db_path=None, pack=None, conn_spec=None, extra_compiler=None):
    pack = pack or load_pack()
    if conn_spec is None and db_path is not None: conn_spec = {"type": "sqlite", "path": str(db_path)}
    dialect = "postgres" if (conn_spec or {}).get("type") == "postgres" else "sqlite"
    qid = str(uuid.uuid4())[:8]
    anchor = observe_anchor(question, pack, conn_spec)
    p = make_plan(question, anchor=anchor, pack=pack)
    base = {"query_id": qid, "status": p.status, "question": question}
    if p.status in ("refuse", "clarify"):
        return {**base, "answer": p.reason, "definitions": [], "sql": None, "chart": None, "rows": []}
    errors = validate(p, pack)
    if errors:
        return {**base, "status": "refuse", "answer": "Refused by governance validation: " + "; ".join(errors), "definitions": [], "sql": None, "chart": None, "rows": []}
    try:
        compiled = extra_compiler(p, pack, dialect) if extra_compiler else None
        sql, out_metrics = compiled if compiled else compile_generic(p, pack, dialect=dialect)
    except ValueError as e:
        return {**base, "status": "refuse", "answer": f"Refused: {e}", "definitions": [], "sql": None, "chart": None, "rows": []}
    try:
        cols, fetched, truncated = execute_readonly(sql, conn_spec)
    except Exception as e:
        return {**base, "status": "refuse", "answer": f"Refused: execution failed or exceeded its budget ({type(e).__name__}: {e}). Narrow the question and retry.", "definitions": [], "sql": sql, "chart": None, "rows": []}
    rows = [{k: jsonable(v) for k, v in zip(cols, r)} for r in fetched[:10000]]
    definitions = [{"name": n, "version": pack["metrics"][n]["version"], "label": pack["metrics"][n]["label"],
                    "description": pack["metrics"][n]["description"]} for n in p.metrics]
    if len(rows) == 1 and "grp" not in rows[0]:
        parts = [f"{pack['metrics'][m]['label']} was {_fmt(pack['metrics'][m], rows[0].get(m))}" for m in out_metrics]
        answer = "; ".join(parts) + (f" ({p.time_range['label']})" if p.time_range else " (all time)") + "."
        chart = {"type": "stat", "data": rows}
    else:
        answer = f"{', '.join(pack['metrics'][m]['label'] for m in out_metrics)} by {p.dimensions[0] if p.dimensions else 'group'}" + (f", {p.time_range['label']}" if p.time_range else "") + f" — {len(rows)} groups returned. See the table/chart; every value is computed from the certified definitions below."
        chart = {"type": "bar", "data": rows}
    lineage = {"metrics": [f"{n} v{pack['metrics'][n]['version']}" for n in p.metrics],
               "dimensions": p.dimensions, "time_range": p.time_range, "row_count": len(rows),
               "dialect": dialect, "time_anchor": str(anchor) if anchor else None}
    return {**base, "answer": answer, "definitions": definitions, "sql": sql, "chart": chart, "rows": rows, "lineage": lineage, "truncated": truncated}

def ask(question, db_path=None, pack=None, conn_spec=None, extra_compiler=None, audit_path=None):
    result = _ask_inner(question, db_path=db_path, pack=pack, conn_spec=conn_spec,
                        extra_compiler=extra_compiler)
    _audit({"query_id": result.get("query_id"), "question": question, "status": result.get("status"),
            "definitions": [f"{d['name']} v{d['version']}" for d in result.get("definitions", [])],
            "sql": result.get("sql")}, audit_path=audit_path)
    return result
