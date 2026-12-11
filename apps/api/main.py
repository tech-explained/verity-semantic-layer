"""Verity API — governed semantic layer.
Every data endpoint goes through the certified semantic layer. There is deliberately
NO endpoint that accepts raw SQL.
Hardening (Sprint 5): optional X-API-Key auth (set VERITY_API_KEY; disabled when unset,
for local dev), structured error responses, question length cap."""
import json, os, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from packages.query.semantic import load_pack
from packages.query.ask import ask as governed_ask, DB as DEMO_DB, execute_readonly, jsonable
from packages.demo import demo_ask
from packages.semantic.certify import review_queue, edit_draft, certify, reject

ROOT = pathlib.Path(__file__).resolve().parents[2]
CERT_PACK = ROOT / "semantic-demo" / "pack"
DRAFT_PACK = ROOT / "semantic-demo" / "draft-pack"
API_KEY = os.environ.get("VERITY_API_KEY")

app = FastAPI(title="Verity API", version="1.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:3000", "http://127.0.0.1:3000", "http://localhost:3001", "http://127.0.0.1:3001"], allow_methods=["*"], allow_headers=["*"])

@app.middleware("http")
async def api_key_guard(request: Request, call_next):
    if API_KEY and request.url.path.startswith("/v1/") and request.headers.get("x-api-key") != API_KEY:
        return JSONResponse({"error": "unauthorized", "detail": "missing or wrong X-API-Key"}, status_code=401)
    return await call_next(request)

@app.exception_handler(KeyError)
async def key_error_handler(request: Request, exc: KeyError):
    return JSONResponse({"error": "not_found", "detail": str(exc)}, status_code=404)

@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError):
    return JSONResponse({"error": "blocked", "detail": str(exc)}, status_code=422)

class AskRequest(BaseModel):
    question: str

class CertifyRequest(BaseModel):
    certifier: str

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
def health(): return {"status": "ok", "product": "Verity", "version": "1.1.0", "sprints": "0-8 complete"}

@app.get("/v1/metrics")
def metrics():
    pack = load_pack()
    out = [{"name": m["name"], "label": m["label"], "version": m["version"], "description": m["description"]}
           for m in pack["metrics"].values()]
    return {"metrics": sorted(out, key=lambda x: x["name"]), "count": len(out)}

@app.post("/v1/ask")
def ask(req: AskRequest):
    if len(req.question) > 500:
        raise HTTPException(413, "question too long (max 500 chars)")
    return demo_ask(req.question)  # demo pack only; workspaces use the generic path

@app.post("/v1/queries/{query_id}/flag")
def flag(query_id: str, req: FlagRequest):
    """Flag an answer as wrong. Creates a review task — fixing means editing/certifying
    a definition, never patching an answer (spec Flow D)."""
    import datetime
    entry = {"query_id": query_id, "reason": req.reason, "user": req.user,
             "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
             "status": "open_review_task"}
    with open(DEMO_DB.parent / "flags.jsonl", "a") as f: f.write(json.dumps(entry) + "\n")
    return entry

@app.get("/v1/review-queue")
def get_review_queue():
    q = review_queue(DRAFT_PACK, CERT_PACK)
    return {"queue": q, "count": len(q)}

@app.patch("/v1/objects/{kind}/{name}")
def patch_object(kind: str, name: str, req: EditRequest):
    return edit_draft(DRAFT_PACK, kind, name, req.updates, editor=req.editor)

@app.post("/v1/objects/{kind}/{name}/certify")
def certify_object(kind: str, name: str, req: CertifyRequest):
    return certify(DRAFT_PACK, CERT_PACK, kind, name, certifier=req.certifier)

@app.post("/v1/objects/{kind}/{name}/reject")
def reject_object(kind: str, name: str, req: RejectRequest):
    return reject(DRAFT_PACK, CERT_PACK, kind, name, reviewer=req.reviewer, reason=req.reason)

@app.get("/v1/audit")
def audit(limit: int = 50):
    """Combined audit view: query audit log + certification review log + flags."""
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
    import sqlite3
    from packages.pipelines.crawl import crawl_connection
    from packages.pipelines.draft import run_draft
    from packages.pipelines.llm import get_client
    from packages.demo.build_demo_db import build
    if not DEMO_DB.exists(): build()
    con = sqlite3.connect(DEMO_DB); graph = crawl_connection(con, "sqlite", include_samples=True); con.close()
    report = run_draft(graph, DRAFT_PACK, llm_client=get_client())
    return {"counts": report["counts"], "avg_confidence": report["avg_confidence"],
            "review_queue": report["review_queue_lowest_confidence_first"], "draft_pack": str(DRAFT_PACK), "log": report["log"]}

@app.post("/v1/crawl/demo")
def crawl_demo():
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
    name: str
    type: str                      # postgres | sqlite
    dsn: str | None = None         # postgres
    path: str | None = None        # sqlite
    include_samples: bool = False
    schemas: list[str] | None = None   # postgres schema allowlist; default non-system

@app.post("/v1/connections")
def create_connection(body: ConnectionIn):
    from packages.connectors.workspaces import create_workspace
    spec = {"type": body.type, "dsn": body.dsn, "path": body.path}
    spec = {k: v for k, v in spec.items() if v is not None}
    try:
        ws = create_workspace(body.name, spec, body.include_samples, schemas=body.schemas)
    except Exception as e:
        raise HTTPException(400, f"connection failed: {type(e).__name__}: {e}")
    safe = {**ws, "connection": {**ws["connection"], "dsn": "***" if ws["connection"].get("dsn") else None}}
    return safe

@app.get("/v1/workspaces")
def get_workspaces():
    from packages.connectors.workspaces import list_workspaces
    out = []
    for ws in list_workspaces():
        c = dict(ws["connection"]); c["dsn"] = "***" if c.get("dsn") else None
        out.append({**ws, "connection": c})
    return out

def _ws(wid):
    from packages.connectors.workspaces import get_workspace, WS_ROOT
    try: meta = get_workspace(wid)
    except KeyError: raise HTTPException(404, f"workspace {wid} not found")
    return meta, WS_ROOT / wid

@app.get("/v1/workspaces/{wid}/review-queue")
def ws_review_queue(wid: str):
    meta, ws = _ws(wid)
    return {"workspace": wid, "queue": review_queue(ws / "draft-pack", ws / "pack")}

@app.post("/v1/workspaces/{wid}/review-queue/{kind}/{name}/certify")
def ws_certify(wid: str, kind: str, name: str, body: CertifyRequest):
    meta, ws = _ws(wid)
    try: return certify(ws / "draft-pack", ws / "pack", kind, name, body.certifier)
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
            "entities": sorted(pack["entities"].keys()), "joins": len(pack["joins"])}

@app.post("/v1/workspaces/{wid}/ask")
def ws_ask(wid: str, body: AskRequest):
    meta, ws = _ws(wid)
    pack = load_pack(ws / "pack")
    if len(body.question) > 500:
        raise HTTPException(413, "question too long (max 500 chars)")
    return governed_ask(body.question, pack=pack, conn_spec=meta["connection"],
                        audit_path=ws / "audit_log.jsonl")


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
    from packages.query.generic_compile import compile_metric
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
    dialect = "postgres" if meta["connection"].get("type") == "postgres" else "sqlite"
    sql = compile_metric(name, draft, pack, dimension=body.dimension, dialect=dialect)
    try:
        cols, fetched, truncated = execute_readonly(sql, meta["connection"], timeout_s=10, row_cap=200)
    except Exception as e:
        raise HTTPException(422, f"preview execution failed ({type(e).__name__}: {e}); SQL was: {sql}")
    rows = [{k: jsonable(v) for k, v in zip(cols, r)} for r in fetched[:200]]
    return {"sql": sql, "rows": rows, "row_count": len(rows), "truncated": truncated,
            "note": "draft preview, read-only — not certified, not askable until you certify it"}
