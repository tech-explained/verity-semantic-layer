"""Governed Ask orchestration (spec §7.3): retrieve -> plan -> validate -> compile ->
execute (read-only) -> grounded answer. Every answer carries definitions (name+version),
SQL, and lineage. Refusals and clarifications are first-class results.

Sprint 8: no warehouse is known to this file. The time anchor for relative
periods ("last month") is observed from the actual data — max(time_dimension)
of the metric the question retrieved — falling back to today. Value formatting
comes from each metric's certified `format`. A caller may pass an
`extra_compiler` for pack-specific metric shapes the generic compiler refuses
(the demo pack does this; see packages/demo); workspaces never do.

Sprint 9: a BigQuery answer shows its price. The anchor probe and the answer
query run through ONE capped executor (packages/connectors/bigquery.py), so the
cost object on the result is every query the question actually caused — and an
over-cap question is a first-class `cost_refusal`, refused before billing with
the estimate shown, never a 500 and never a silent trim. A cost refusal from
the anchor probe propagates too: falling back to "today" would answer a
different period than the data holds.
"""
import datetime, decimal, pathlib, re, sqlite3, uuid
from .semantic import load_pack
from .plan import plan as make_plan, MONTHS
from .retrieve import retrieve
from .validate import validate
from .compile import quote_bq_ident, quote_ident
from .generic_compile import (compile_generic, compile_metric_detailed,
                              cost_warnings, extract_ratio_notes)
from packages.connectors.bigquery import BigQueryCostRefusal, summarize_costs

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
    if isinstance(v, (datetime.date, datetime.datetime, datetime.time)): return v.isoformat()
    if isinstance(v, (bytes, bytearray)): return "<binary>"
    return v

def bigquery_executor(conn_spec):
    """One executor per request, so its history is that request's whole bill."""
    from packages.connectors import bigquery as bq
    return bq.executor_for_spec(conn_spec)

def execute_readonly(sql, conn_spec, timeout_s=30, row_cap=10000, executor=None, purpose="query"):
    """Run read-only with a statement budget. Returns (cols, rows, truncated).
    BigQuery has no read-only transaction to hide in: the SQL here is compiler
    output only (no endpoint accepts raw SQL), and it runs priced and capped
    through the executor — there is no other BigQuery door in the product."""
    if conn_spec and conn_spec.get("type") == "bigquery":
        executor = executor or bigquery_executor(conn_spec)
        cols, rows, truncated, _cost = executor.execute(
            sql, purpose=purpose, timeout_s=timeout_s, row_cap=row_cap)
        return cols, rows, truncated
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

def observe_anchor(question, pack, conn_spec, executor=None):
    """max(time_dimension) of the retrieved metric, in the real warehouse."""
    if not _needs_anchor(question.lower()):
        return None
    for h in retrieve(question, pack):
        name = h.get("metric") or (h.get("metrics") or [None])[0]
        td = (pack["metrics"].get(name) or {}).get("time_dimension") if name else None
        if not td:
            continue
        table, _, col = str(td).rpartition(".")
        sql = (f"SELECT MAX(t0.{quote_bq_ident(col)}) AS anchor FROM {quote_bq_ident(table)} AS t0"
               if (conn_spec or {}).get("type") == "bigquery"
               else f"SELECT max({quote_ident(td)}) FROM {quote_ident(table)}")
        try:
            _, rows, _ = execute_readonly(sql, conn_spec, row_cap=1,
                                          timeout_s=30 if (conn_spec or {}).get("type") == "bigquery" else 10,
                                          executor=executor, purpose="time anchor")
        except BigQueryCostRefusal:
            raise          # priced out: never guess a period the data may not hold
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
    dialect = (conn_spec or {}).get("type")
    dialect = dialect if dialect in ("postgres", "bigquery") else "sqlite"
    qid = str(uuid.uuid4())[:8]
    executor = None
    if dialect == "bigquery":
        try:
            executor = bigquery_executor(conn_spec)
        except Exception as e:
            return {"query_id": qid, "status": "refuse", "question": question,
                    "answer": f"Refused: BigQuery is not reachable from this server "
                              f"({type(e).__name__}: {e}). Check Application Default "
                              f"Credentials; nothing was queried or billed.",
                    "definitions": [], "sql": None, "chart": None, "rows": [],
                    "cost": None, "warnings": []}
    def _cost():
        return (summarize_costs(executor.history, executor.per_query_cap_bytes)
                if executor and executor.history else None)
    def _cost_refusal(e, sql=None, definitions=None, warnings=None):
        return {"query_id": qid, "status": "cost_refusal", "question": question,
                "answer": e.reason, "definitions": definitions or [],
                "sql": sql or e.cost.get("sql"), "chart": None, "rows": [],
                "cost": _cost(), "refusal": e.refusal, "warnings": warnings or []}
    try:
        anchor = observe_anchor(question, pack, conn_spec, executor=executor)
    except BigQueryCostRefusal as e:
        return _cost_refusal(e)
    p = make_plan(question, anchor=anchor, pack=pack)
    base = {"query_id": qid, "status": p.status, "question": question}
    if p.status in ("refuse", "clarify"):
        # cost included even here: an anchor probe may already have billed bytes
        return {**base, "answer": p.reason, "definitions": [], "sql": None, "chart": None,
                "rows": [], "cost": _cost(), "warnings": []}
    errors = validate(p, pack)
    if errors:
        return {**base, "status": "refuse", "answer": "Refused by governance validation: " + "; ".join(errors), "definitions": [], "sql": None, "chart": None, "rows": [], "cost": _cost(), "warnings": []}
    try:
        compiled = extra_compiler(p, pack, dialect) if extra_compiler else None
        sql, out_metrics = compiled if compiled else compile_generic(p, pack, dialect=dialect)
    except ValueError as e:
        return {**base, "status": "refuse", "answer": f"Refused: {e}", "definitions": [], "sql": None, "chart": None, "rows": [], "cost": _cost(), "warnings": []}
    definitions = [{"name": n, "version": pack["metrics"][n]["version"], "label": pack["metrics"][n]["label"],
                    "description": pack["metrics"][n]["description"]} for n in p.metrics]
    warnings = [w for n in p.metrics for w in cost_warnings(pack["metrics"][n], p.time_range)]
    try:
        cols, fetched, truncated = execute_readonly(sql, conn_spec, executor=executor,
                                                    purpose="answer query")
    except BigQueryCostRefusal as e:
        return _cost_refusal(e, sql=sql, definitions=definitions, warnings=warnings)
    except Exception as e:
        return {**base, "status": "refuse", "answer": f"Refused: execution failed or exceeded its budget ({type(e).__name__}: {e}). Narrow the question and retry.", "definitions": [], "sql": sql, "chart": None, "rows": [], "cost": _cost(), "warnings": warnings}
    rows = [{k: jsonable(v) for k, v in zip(cols, r)} for r in fetched[:10000]]
    # Sprint 10 ratio: the internal denominator column becomes reasons,
    # never a mystery column in the answer table; lineage carries both
    # parents with versions and the exact SQL fragments they contributed.
    derived_lineage = None
    if len(p.metrics) == 1 and (pack["metrics"][p.metrics[0]].get("derived")):
        _m = pack["metrics"][p.metrics[0]]
        rows, ratio_notes = extract_ratio_notes(rows, p.metrics[0])
        warnings = warnings + ratio_notes
        try:
            _sql, _meta = compile_metric_detailed(
                p.metrics[0], _m, pack,
                dimension=p.dimensions[0] if p.dimensions else None,
                time_range=p.time_range, dialect=dialect)
            from packages.semantic.derived import lineage as _ratio_lineage
            derived_lineage = _ratio_lineage(_m, pack["metrics"],
                                             (_meta or {}).get("fragments"))
            derived_lineage["notes"] = ratio_notes
        except Exception:
            derived_lineage = None   # the answer SQL above already compiled
    if len(rows) == 1 and "grp" not in rows[0]:
        parts = [f"{pack['metrics'][m]['label']} was {_fmt(pack['metrics'][m], rows[0].get(m))}" for m in out_metrics]
        answer = "; ".join(parts) + (f" ({p.time_range['label']})" if p.time_range else " (all time)") + "."
        chart = {"type": "stat", "data": rows}
    else:
        answer = f"{', '.join(pack['metrics'][m]['label'] for m in out_metrics)} by {p.dimensions[0] if p.dimensions else 'group'}" + (f", {p.time_range['label']}" if p.time_range else "") + f" — {len(rows)} groups returned. See the table/chart; every value is computed from the certified definitions below."
        chart = {"type": "bar", "data": rows}
    lineage = {"metrics": [f"{n} v{pack['metrics'][n]['version']}" for n in p.metrics],
               "dimensions": p.dimensions, "time_range": p.time_range, "row_count": len(rows),
               "dialect": dialect, "time_anchor": str(anchor) if anchor else None,
               **({"derived": derived_lineage} if derived_lineage else {})}
    return {**base, "answer": answer, "definitions": definitions, "sql": sql, "chart": chart,
            "rows": rows, "lineage": lineage, "truncated": truncated,
            "cost": _cost(), "warnings": warnings}

def ask(question, db_path=None, pack=None, conn_spec=None, extra_compiler=None, audit_path=None):
    result = _ask_inner(question, db_path=db_path, pack=pack, conn_spec=conn_spec,
                        extra_compiler=extra_compiler)
    _audit({"query_id": result.get("query_id"), "question": question, "status": result.get("status"),
            "definitions": [f"{d['name']} v{d['version']}" for d in result.get("definitions", [])],
            "sql": result.get("sql"), "cost": result.get("cost"),
            "refusal": result.get("refusal"), "warnings": result.get("warnings")},
           audit_path=audit_path)
    return result
