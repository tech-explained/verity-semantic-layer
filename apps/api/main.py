"""Verity API — governed semantic layer.
Every data endpoint goes through the certified semantic layer. There is deliberately
NO endpoint that accepts raw SQL.
Hardening (Sprint 5): optional X-API-Key auth (set VERITY_API_KEY; disabled when unset,
for local dev), structured error responses, question length cap.

Hosted trial (VERITY_TRIAL=1, see apps/api/trial.py + docs/hosted-trial.md): one
credential-free connection alias, demo off, caps on; workspace state optionally
persisted as a single private object (apps/api/state_sync.py) so a serverless
/tmp is not the truth. Both are off by default and change nothing locally."""
import asyncio, json, os, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from packages.query.semantic import load_pack
from packages.query.ask import ask as governed_ask, DB as DEMO_DB, execute_readonly, jsonable
from packages.demo import demo_ask
from packages.semantic.certify import review_queue, edit_draft, certify, reject
from apps.api import state_sync as state_sync_mod
from apps.api import trial

ROOT = pathlib.Path(__file__).resolve().parents[2]
CERT_PACK = ROOT / "semantic-demo" / "pack"
DRAFT_PACK = ROOT / "semantic-demo" / "draft-pack"
API_KEY = os.environ.get("VERITY_API_KEY")

# No interactive docs in trial mode: the backend is private behind the UI
# proxy anyway, and an OpenAPI console is reach nobody asked for.
app = FastAPI(title="Verity API", version="1.1.0",
              **({"docs_url": None, "redoc_url": None, "openapi_url": None} if trial.enabled() else {}))
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:3000", "http://127.0.0.1:3000", "http://localhost:3001", "http://127.0.0.1:3001"], allow_methods=["*"], allow_headers=["*"])

_sync_cache = {"key": None, "sync": None, "mode": None}
_sync_lock = asyncio.Lock()

def _state_sync():
    """The StateSync for this instance, built lazily from env. Rebuilt if the
    mode or workspace root changes (tests); in production it is built once."""
    from packages.connectors import workspaces as ws_mod
    mode = (os.environ.get("VERITY_STATE_SYNC") or "").strip().lower() or None
    key = (mode, str(ws_mod.WS_ROOT), os.environ.get("VERITY_STATE_FILE"))
    if _sync_cache["key"] != key:
        found_mode, store = state_sync_mod.store_from_env()
        _sync_cache.update(key=key, mode=found_mode,
                           sync=state_sync_mod.StateSync(store, ws_mod.WS_ROOT) if store else None)
    return _sync_cache["sync"]

@app.middleware("http")
async def api_key_guard(request: Request, call_next):
    if API_KEY and request.url.path.startswith("/v1/") and request.headers.get("x-api-key") != API_KEY:
        return JSONResponse({"error": "unauthorized", "detail": "missing or wrong X-API-Key"}, status_code=401)
    if trial.enabled() and request.method in ("POST", "PATCH", "PUT"):
        if len(await request.body()) > trial.MAX_BODY_BYTES:  # cached by Starlette; chunked bodies capped too
            return JSONResponse({"error": "too_large",
                                 "detail": f"trial mode: request body over {trial.MAX_BODY_BYTES} bytes"},
                                status_code=413)
    sync = _state_sync() if request.url.path.startswith("/v1/") else None
    if sync is None:
        return await call_next(request)
    # Serverless state: hydrate before, persist after a real change. Requests
    # are serialised per instance — a single-user trial does not need two
    # writers interleaving files in one /tmp, and a crawl blocking a second
    # tab for two seconds is the honest price.
    async with _sync_lock:
        try:
            await asyncio.to_thread(sync.ensure_fresh)  # Blob HTTP: off the event loop
        except state_sync_mod.StateUnavailable as e:
            return JSONResponse({"error": "state_unavailable", "detail": str(e)}, status_code=503)
        before = state_sync_mod.fingerprint(sync.root)
        response = await call_next(request)
        changed = state_sync_mod.fingerprint(sync.root) != before
        if changed and response.status_code >= 400:
            sync.hydrated = False  # partial write from a failed request: re-pull, don't persist it
        elif request.method != "GET" and changed:
            try:
                await asyncio.to_thread(sync.persist)
            except state_sync_mod.StateConflict as e:
                return JSONResponse({"error": "state_conflict", "detail": str(e)}, status_code=409)
            except state_sync_mod.StateUnavailable as e:
                # Never report a mutation as done when it only exists in /tmp.
                return JSONResponse({"error": "state_unavailable",
                                     "detail": f"change was made locally but NOT persisted: {e}"},
                                    status_code=503)
        return response

@app.exception_handler(KeyError)
async def key_error_handler(request: Request, exc: KeyError):
    return JSONResponse({"error": "not_found", "detail": str(exc)}, status_code=404)

@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError):
    return JSONResponse({"error": "blocked", "detail": str(exc)}, status_code=422)

@app.exception_handler(trial.TrialForbidden)
async def trial_forbidden_handler(request: Request, exc: trial.TrialForbidden):
    return JSONResponse({"error": "trial_forbidden", "detail": str(exc)}, status_code=403)

@app.exception_handler(trial.TrialNotConfigured)
async def trial_unconfigured_handler(request: Request, exc: trial.TrialNotConfigured):
    return JSONResponse({"error": "trial_not_configured", "detail": str(exc)}, status_code=503)

def _no_demo_in_trial():
    """The demo is off in trial mode, reads included. Mutations would write
    into semantic-demo/ on a read-only serverless filesystem (or, worse, a
    writable one shared by whoever reaches it); the read paths need a demo
    DB that is deliberately not bundled, append audit/flag logs, and would
    hand the trial user a second, pre-certified warehouse when the whole
    point is starting from nothing. 403 with the reason beats a 500."""
    if trial.enabled():
        raise trial.TrialForbidden(
            "trial mode: the built-in demo is disabled — connect the trial database")

class AskRequest(BaseModel):
    question: str

class CertifyRequest(BaseModel):
    certifier: str
    acknowledge_warning: bool = False   # e.g. certifying a probably_not draft

class RejectRequest(BaseModel):
    reviewer: str
    reason: str

class EditRequest(BaseModel):
    updates: dict
    editor: str = "unknown"

class FlagRequest(BaseModel):
    reason: str
    user: str = "unknown"

@app.get("/health")
def health():
    # trial/database/state booleans only — enough to smoke-test a deploy,
    # nothing an attacker (or a log) can use. Never a DSN, host or token.
    return {"status": "ok", "product": "Verity", "version": "1.1.0", "sprints": "0-8 complete",
            "trial": trial.enabled(),
            "trial_database_configured": bool(trial.database_url()) if trial.enabled() else None,
            "state_sync": (os.environ.get("VERITY_STATE_SYNC") or None)}

@app.get("/v1/metrics")
def metrics():
    _no_demo_in_trial()
    pack = load_pack()
    out = [{"name": m["name"], "label": m["label"], "version": m["version"], "description": m["description"]}
           for m in pack["metrics"].values()]
    return {"metrics": sorted(out, key=lambda x: x["name"]), "count": len(out)}

@app.post("/v1/ask")
def ask(req: AskRequest):
    _no_demo_in_trial()
    if len(req.question) > 500:
        raise HTTPException(413, "question too long (max 500 chars)")
    return demo_ask(req.question)  # demo pack only; workspaces use the generic path

@app.post("/v1/queries/{query_id}/flag")
def flag(query_id: str, req: FlagRequest):
    """Flag an answer as wrong. Creates a review task — fixing means editing/certifying
    a definition, never patching an answer (spec Flow D)."""
    _no_demo_in_trial()
    import datetime
    entry = {"query_id": query_id, "reason": req.reason, "user": req.user,
             "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
             "status": "open_review_task"}
    with open(DEMO_DB.parent / "flags.jsonl", "a") as f: f.write(json.dumps(entry) + "\n")
    return entry

@app.get("/v1/review-queue")
def get_review_queue():
    _no_demo_in_trial()
    q = review_queue(DRAFT_PACK, CERT_PACK)
    return {"queue": q, "count": len(q)}

@app.patch("/v1/objects/{kind}/{name}")
def patch_object(kind: str, name: str, req: EditRequest):
    _no_demo_in_trial()
    return edit_draft(DRAFT_PACK, kind, name, req.updates, editor=req.editor)

@app.post("/v1/objects/{kind}/{name}/certify")
def certify_object(kind: str, name: str, req: CertifyRequest):
    _no_demo_in_trial()
    return certify(DRAFT_PACK, CERT_PACK, kind, name, certifier=req.certifier,
                   acknowledge_warning=req.acknowledge_warning)

@app.post("/v1/objects/{kind}/{name}/reject")
def reject_object(kind: str, name: str, req: RejectRequest):
    _no_demo_in_trial()
    return reject(DRAFT_PACK, CERT_PACK, kind, name, reviewer=req.reviewer, reason=req.reason)

@app.get("/v1/audit")
def audit(limit: int = 50):
    """Combined audit view: query audit log + certification review log + flags."""
    _no_demo_in_trial()
    def tail(path):
        p = pathlib.Path(path)
        if not p.exists(): return []
        return [json.loads(l) for l in p.read_text().splitlines() if l.strip()][-limit:]
    return {"queries": tail(DEMO_DB.parent / "audit_log.jsonl"),
            "review_actions": tail(CERT_PACK / "review_log.jsonl"),
            "flags": tail(DEMO_DB.parent / "flags.jsonl")}

@app.post("/v1/drafts/run")
def drafts_run():
    """Crawl the demo DB and run the draft pipeline (Sprint 3). Drafts are NOT queryable
    until certified through the review flow."""
    _no_demo_in_trial()
    import sqlite3
    from packages.pipelines.crawl import crawl_connection
    from packages.pipelines.draft import run_draft
    from packages.pipelines.llm import get_client
    from packages.demo.build_demo_db import build
    if not DEMO_DB.exists(): build()
    con = sqlite3.connect(DEMO_DB); graph = crawl_connection(con, "sqlite", include_samples=True); con.close()
    report = run_draft(graph, DRAFT_PACK, llm_client=get_client())
    return {"counts": report["counts"], "avg_confidence": report["avg_confidence"],
            "review_queue": report["review_queue_recommended_first"], "draft_pack": str(DRAFT_PACK), "log": report["log"]}

@app.post("/v1/crawl/demo")
def crawl_demo():
    _no_demo_in_trial()
    import sqlite3
    from packages.pipelines.crawl import crawl_connection
    from packages.demo.build_demo_db import build
    if not DEMO_DB.exists(): build()
    con = sqlite3.connect(DEMO_DB); graph = crawl_connection(con, "sqlite"); con.close()
    out = DEMO_DB.parent / "schema_graph.json"
    out.write_text(json.dumps(graph, indent=2, default=str))
    return {"tables": [t["name"] for t in graph["tables"]], "table_count": len(graph["tables"]),
            "columns": sum(len(t["columns"]) for t in graph["tables"]),
            "foreign_keys": sum(1 for t in graph["tables"] for c in t["columns"] if c["foreign_key"]),
            "graph_file": str(out)}


# ---- Sprint 7: connections & workspaces ----
class ConnectionIn(BaseModel):
    # Unknown fields are a 422, not a shrug: a pasted "credentials" key must
    # be refused out loud, never silently dropped (or worse, stored).
    model_config = ConfigDict(extra="forbid")
    name: str
    type: str                      # postgres | sqlite | bigquery
    dsn: str | None = None         # postgres
    path: str | None = None        # sqlite
    include_samples: bool = False
    schemas: list[str] | None = None   # postgres schema allowlist; default non-system
    # BigQuery (Sprint 9). No credential fields exist, deliberately: auth is
    # ADC on the server, and a dsn/path sent with type=bigquery is refused.
    billing_project: str | None = None   # jobs run and bill here
    data_project: str | None = None      # tables live here (default: billing)
    datasets: list[str] | None = None    # explicit allowlist; never a whole project
    location: str | None = None          # default US
    per_query_cap_bytes: int | None = None    # default 1_000_000_000
    crawl_budget_bytes: int | None = None     # default 10_000_000_000
    approved_crawl_budget_bytes: int | None = None  # required to crawl; see preview

class ConnectionPreviewIn(ConnectionIn):
    name: str = ""                 # pricing a crawl needs no workspace name yet
    type: str = "bigquery"

def _bigquery_spec(body):
    return {"type": "bigquery", "billing_project": body.billing_project,
            "data_project": body.data_project, "datasets": body.datasets or body.schemas,
            "location": body.location, "per_query_cap_bytes": body.per_query_cap_bytes,
            "crawl_budget_bytes": body.crawl_budget_bytes,
            "dsn": body.dsn, "path": body.path}   # present so normalize_spec refuses them

@app.post("/v1/connections/preview")
def preview_connection(body: ConnectionPreviewIn):
    """Price a BigQuery crawl before anyone approves it: free API metadata +
    a dry run of every profile query. Creates no workspace, bills nothing.
    The number to approve is total_reserved_bytes (unknown estimates reserve
    the full per-query cap, so the approval is a ceiling, not a hope)."""
    if trial.enabled():
        raise trial.TrialForbidden(
            "trial mode: BigQuery is not available — the hosted trial is the "
            "trial database only, and Sprint 9 does not extend it")
    if body.type != "bigquery":
        raise HTTPException(422, "connection preview is BigQuery-only: Postgres/SQLite "
                                 "crawls are capped by timeouts and row caps, not priced "
                                 "by the byte")
    from packages.connectors import bigquery as bq
    try:
        return bq.preview_connection(_bigquery_spec(body))
    except ValueError:
        raise                      # 422 with the reason, via the global handler
    except Exception as e:
        raise HTTPException(400, f"connection failed: {type(e).__name__}: {e}")

@app.post("/v1/connections")
def create_connection(body: ConnectionIn):
    from packages.connectors.workspaces import create_workspace, list_workspaces
    notes, approved = [], None
    if trial.enabled():
        # Only the alias gets in (403 otherwise); the env DSN crawls in memory,
        # the alias is what connection.json stores. See apps/api/trial.py.
        spec, stored, notes = trial.plan_connection(body, list_workspaces())
        include_samples, schemas = False, trial.TRIAL_SCHEMAS
    elif body.type == "bigquery":
        spec, approved = _bigquery_spec(body), body.approved_crawl_budget_bytes
        stored, include_samples, schemas = None, body.include_samples, body.datasets or body.schemas
    else:
        spec = {"type": body.type, "dsn": body.dsn, "path": body.path}
        spec = {k: v for k, v in spec.items() if v is not None}
        stored, include_samples, schemas = None, body.include_samples, body.schemas
    from packages.connectors.bigquery import CrawlBudgetError
    try:
        ws = create_workspace(body.name, spec, include_samples, schemas=schemas, stored_spec=stored,
                              approved_crawl_budget_bytes=approved)
    except CrawlBudgetError as e:
        # Not a failure: a priced refusal. The preview inside is the server's
        # fresh price, so the UI can show exactly what approval would mean.
        return JSONResponse({"error": e.kind, "detail": e.detail, "crawl_preview": e.preview},
                            status_code=422)
    except ValueError:
        raise
    except Exception as e:
        # Driver errors echo connection parameters; in trial mode the user
        # pasted an alias and never learns what it resolved to.
        detail = trial.scrub(str(e)) if trial.enabled() else str(e)
        raise HTTPException(400, f"connection failed: {type(e).__name__}: {detail}")
    ws = {**ws, "crawl_notes": notes + list(ws.get("crawl_notes") or [])}
    safe = {**ws, "connection": {**ws["connection"], "dsn": "***" if ws["connection"].get("dsn") else None}}
    return safe

@app.get("/v1/workspaces")
def get_workspaces():
    from packages.connectors.workspaces import list_workspaces
    out = []
    for ws in list_workspaces():
        if trial.enabled() and not trial.is_alias_spec(ws.get("connection")):
            continue  # a pre-trial / restored foreign workspace is not trial reach
        c = dict(ws["connection"]); c["dsn"] = "***" if c.get("dsn") else None
        out.append({**ws, "connection": c})
    return out

def _ws(wid):
    from packages.connectors import workspaces as ws_mod
    # wid comes off the URL: never let it walk out of the workspaces root
    if wid != pathlib.Path(wid).name or wid in ("", ".", ".."):
        raise HTTPException(404, f"workspace {wid} not found")
    try: meta = ws_mod.get_workspace(wid)
    except KeyError: raise HTTPException(404, f"workspace {wid} not found")
    if trial.enabled():
        trial.resolve(meta["connection"])  # 403 for anything but the alias
    return meta, ws_mod.WS_ROOT / wid

class CapsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    per_query_cap_bytes: int | None = None
    crawl_budget_bytes: int | None = None
    editor: str = "unknown"

@app.patch("/v1/workspaces/{wid}/caps")
def ws_caps(wid: str, body: CapsRequest):
    """The deliberate budget move an over-cap refusal points at. BigQuery
    only; trial mode never reaches it (_ws 403s non-alias workspaces)."""
    from packages.connectors.workspaces import update_caps
    meta, ws = _ws(wid)
    return update_caps(wid, body.per_query_cap_bytes, body.crawl_budget_bytes, editor=body.editor)

@app.get("/v1/workspaces/{wid}/review-queue")
def ws_review_queue(wid: str):
    meta, ws = _ws(wid)
    return {"workspace": wid, "queue": review_queue(ws / "draft-pack", ws / "pack")}

@app.post("/v1/workspaces/{wid}/review-queue/{kind}/{name}/certify")
def ws_certify(wid: str, kind: str, name: str, body: CertifyRequest):
    meta, ws = _ws(wid)
    try: return certify(ws / "draft-pack", ws / "pack", kind, name, body.certifier,
                        acknowledge_warning=body.acknowledge_warning)
    except ValueError as e: raise HTTPException(422, str(e))

@app.post("/v1/workspaces/{wid}/review-queue/{kind}/{name}/reject")
def ws_reject(wid: str, kind: str, name: str, body: RejectRequest):
    meta, ws = _ws(wid)
    return reject(ws / "draft-pack", ws / "pack", kind, name, body.reviewer, body.reason)

@app.get("/v1/workspaces/{wid}/metrics")
def ws_metrics(wid: str):
    meta, ws = _ws(wid)
    pack = load_pack(ws / "pack")
    return {"workspace": wid, "certified_metrics": sorted(pack["metrics"].keys()),
            "certified_metric_details": [
                {"name": n, "label": m.get("label"), "version": m.get("version"),
                 "agg": (m.get("measure") or {}).get("agg"),
                 "expr": (m.get("measure") or {}).get("expr"),
                 "base_table": ((m.get("derived") or {}).get("base_table")
                                or str((m.get("measure") or {}).get("expr", "")).rsplit(".", 1)[0]),
                 "time_dimension": m.get("time_dimension"),
                 "derived": m.get("derived"), "tier": m.get("tier")}
                for n, m in sorted(pack["metrics"].items())],
            "entities": sorted(pack["entities"].keys()), "joins": len(pack["joins"])}

@app.post("/v1/workspaces/{wid}/ask")
def ws_ask(wid: str, body: AskRequest):
    meta, ws = _ws(wid)
    pack = load_pack(ws / "pack")
    if len(body.question) > 500:
        raise HTTPException(413, "question too long (max 500 chars)")
    result = governed_ask(body.question, pack=pack, conn_spec=trial.resolve(meta["connection"]),
                          audit_path=ws / "audit_log.jsonl")
    if trial.enabled() and result.get("answer"):
        result = {**result, "answer": trial.scrub(result["answer"])}  # execution errors echo driver text
    return result


# ---- Sprint 8: workspace object detail / edit / preview ----
class PreviewRequest(BaseModel):
    dimension: str | None = None

@app.get("/v1/workspaces/{wid}/objects/{kind}/{name}")
def ws_object(wid: str, kind: str, name: str):
    from packages.semantic.workspace_edit import object_detail
    meta, ws = _ws(wid)
    return object_detail(ws, kind, name)

@app.patch("/v1/workspaces/{wid}/objects/{kind}/{name}")
def ws_patch_object(wid: str, kind: str, name: str, req: EditRequest):
    """Edit a draft, validated against the profiled schema. Structured filters
    only — free-form SQL is rejected with the reason."""
    from packages.semantic.workspace_edit import edit_workspace_object
    meta, ws = _ws(wid)
    return edit_workspace_object(ws, kind, name, req.updates, editor=req.editor)

@app.post("/v1/workspaces/{wid}/objects/metric/{name}/preview")
def ws_preview_metric(wid: str, name: str, body: PreviewRequest):
    """Preview before certify: compile the draft exactly as edited and run it
    read-only with a timeout. This certifies nothing and makes nothing askable —
    it exists so nobody has to certify blind."""
    from packages.semantic.certify import get_draft_object
    from packages.query.generic_compile import (compile_metric, cost_warnings,
                                               extract_ratio_notes)
    from packages.query.ask import bigquery_executor
    from packages.connectors.bigquery import BigQueryCostRefusal, summarize_costs
    meta, ws = _ws(wid)
    draft = get_draft_object(ws / "draft-pack", "metric", name)
    pack = load_pack(ws / "pack")
    if body.dimension and "." in body.dimension:
        ent_name = body.dimension.rsplit(".", 1)[0]
        if ent_name not in pack["entities"]:
            # preview may look at a draft entity's dimension; asking may not
            try:
                pack["entities"][ent_name] = get_draft_object(ws / "draft-pack", "entity", ent_name)
            except KeyError:
                pass
            import yaml as _yaml
            joins_doc = _yaml.safe_load((ws / "draft-pack" / "joins" / "joins.yml").read_text()) or {}
            known = {j["name"] for j in pack["joins"]}
            pack["joins"] = pack["joins"] + [j for j in joins_doc.get("joins", []) if j["name"] not in known]
    conn = trial.resolve(meta["connection"])   # trial: 403 for anything but the alias
    dialect = conn.get("type") if conn.get("type") in ("postgres", "bigquery") else "sqlite"
    sql = compile_metric(name, draft, pack, dimension=body.dimension, dialect=dialect)
    warnings = cost_warnings(draft)            # a preview reads all time: say what that scans
    try:
        executor = bigquery_executor(conn) if dialect == "bigquery" else None
    except Exception as e:
        raise HTTPException(400, f"BigQuery is not reachable from this server "
                                 f"({type(e).__name__}: {e}). Check Application Default "
                                 f"Credentials; nothing was queried or billed.")
    def _cost():
        return (summarize_costs(executor.history, executor.per_query_cap_bytes)
                if executor and executor.history else None)
    try:
        cols, fetched, truncated = execute_readonly(sql, conn, timeout_s=30 if dialect == "bigquery" else 10,
                                                    row_cap=200, executor=executor,
                                                    purpose="draft preview")
    except BigQueryCostRefusal as e:
        return {"status": "cost_refusal", "sql": sql, "rows": [], "row_count": 0,
                "truncated": False, "cost": _cost(), "refusal": e.refusal,
                "warnings": warnings, "answer": e.reason,
                "note": "refused before billing — the dry-run estimate is in cost/refusal"}
    except (trial.TrialForbidden, trial.TrialNotConfigured):
        raise
    except Exception as e:
        detail = trial.scrub(str(e)) if trial.enabled() else str(e)
        raise HTTPException(422, f"preview execution failed ({type(e).__name__}: {detail}); SQL was: {sql}")
    rows = [{k: jsonable(v) for k, v in zip(cols, r)} for r in fetched[:200]]
    derived_lineage = None
    if draft.get("derived"):
        rows, ratio_notes = extract_ratio_notes(rows, name)
        warnings = warnings + ratio_notes
        from packages.semantic.derived import lineage as _ratio_lineage
        derived_lineage = _ratio_lineage(draft, pack["metrics"])
        derived_lineage["notes"] = ratio_notes
    return {"status": "ok", "sql": sql, "rows": rows, "row_count": len(rows), "truncated": truncated,
            "cost": _cost(), "warnings": warnings, "derived_lineage": derived_lineage,
            "note": "draft preview, read-only — not certified, not askable until you certify it"}


# ---- Sprint 10: tiered queue actions, derived ratios, PII override ----
# Bulk REJECT exists; bulk certify deliberately does not, here or anywhere
# in Verity. Rejection is housekeeping, certification is governance.
class BulkRejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reviewer: str
    reason: str
    tier: str | None = None            # recommended | review | probably_not
    kind: str | None = None            # optional section filter
    items: list[dict] | None = None    # or explicit [{kind, name}, ...]

@app.post("/v1/workspaces/{wid}/review-queue/bulk-reject")
def ws_bulk_reject(wid: str, body: BulkRejectRequest):
    from packages.semantic.certify import bulk_reject
    meta, ws = _ws(wid)
    return bulk_reject(ws / "draft-pack", ws / "pack", reviewer=body.reviewer,
                       reason=body.reason, tier=body.tier, kind=body.kind,
                       items=body.items)

class DerivedMetricRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    label: str
    description: str
    numerator: str                     # certified metric name
    denominator: str                   # certified metric name, same base table
    synonyms: list[str] | None = None
    format: str | None = None          # money | percent | number
    created_by: str = "unknown"

@app.post("/v1/workspaces/{wid}/derived-metrics")
def ws_create_derived(wid: str, body: DerivedMetricRequest):
    """Create a ratio DRAFT from two certified same-table metrics. Cross-
    table, uncertified, derived-of-derived and time-disagreeing parents
    are refused with the limit named. Creating certifies nothing."""
    from packages.semantic.derived import create_ratio_draft
    meta, ws = _ws(wid)
    return create_ratio_draft(ws, body.name, body.label, body.description,
                              body.numerator, body.denominator,
                              created_by=body.created_by,
                              synonyms=body.synonyms, format=body.format)

class ReconfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    by: str

@app.post("/v1/workspaces/{wid}/derived-metrics/{name}/reconfirm")
def ws_reconfirm_derived(wid: str, name: str, body: ReconfirmRequest):
    """Bind a proposal to its now-certified parents (stays a draft), or
    re-confirm a stale certified ratio at a new version. The human action
    a stale refusal points at; nothing drifts on a schedule."""
    from packages.semantic.derived import reconfirm_ratio
    meta, ws = _ws(wid)
    return reconfirm_ratio(ws, name, by=body.by)

class PiiOverrideRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    column: str                        # qualified column on the entity's table
    pii_suspected: bool
    reason: str
    editor: str

@app.post("/v1/workspaces/{wid}/objects/entity/{name}/pii-override")
def ws_pii_override(wid: str, name: str, body: PiiOverrideRequest):
    """Override one PII heuristic flag, recorded and audited. The crawl's
    original call stays on record beside the human's."""
    from packages.semantic.workspace_edit import override_pii
    meta, ws = _ws(wid)
    return override_pii(ws, name, body.column, body.pii_suspected,
                        body.reason, body.editor)

class CloneMetricRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    created_by: str = "unknown"

@app.post("/v1/workspaces/{wid}/objects/metric/{name}/clone")
def ws_clone_metric(wid: str, name: str, body: CloneMetricRequest):
    """Clone a metric as a new draft (completed vs all counts for a ratio).
    No certification carries over."""
    from packages.semantic.workspace_edit import clone_metric_draft
    meta, ws = _ws(wid)
    return clone_metric_draft(ws, name, body.name, created_by=body.created_by)
