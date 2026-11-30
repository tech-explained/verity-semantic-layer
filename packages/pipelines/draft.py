"""Draft pipeline (spec §7.2 steps 3-7). Explicit state machine — each step takes and
returns the state dict and appends to state['log']; a step may only advance on its
output artifact, mirroring Da's harness rule. Deterministic steps do the structural
work; the LLM (when configured) only enriches names/labels/synonyms/descriptions.
Every drafted object: status='draft' (NEVER certified), confidence, evidence[], and
the model+prompt version that produced it. Drafts are written to a SEPARATE pack
directory — the query path loads only the certified pack, so drafts cannot leak in."""
import json, pathlib, re
import yaml

PROMPT_VERSION = "v1"
ACTOR_FKS = ("customer_id", "user_id", "account_id", "member_id")
RATE_COLS = ("unit_price", "unit_cost", "price_per", "rate")

def _singular(table):
    if table.endswith("ies"): return table[:-3] + "y"
    if table.endswith("s"): return table[:-1]
    return table

def _label(name): return name.replace("_", " ").title()

# ---- step 1: entities ----
def draft_entities(state):
    entities = []
    for t in state["graph"]["tables"]:
        pk = next((c["name"] for c in t["columns"] if c["primary_key"]), None)
        dims = [c["name"] for c in t["columns"] if not c["primary_key"] and not c["foreign_key"] and c["type"].upper() in ("TEXT", "VARCHAR", "CHARACTER VARYING")]
        conf = 0.9 if pk else 0.65
        entities.append({"name": _singular(t["name"]), "label": _label(_singular(t["name"])),
            "description": f"Drafted from table {t['name']} ({t['row_count']} rows). Needs SME description.",
            "table": t["name"], "primary_key": f"{t['name']}.{pk}" if pk else None,
            "status": "draft", "version": 0, "confidence": conf,
            "dimensions": [{"name": d, "column": f"{t['name']}.{d}"} for d in dims],
            "evidence": [{"type": "schema", "ref": f"table {t['name']}, pk={pk}"}],
            "produced_by": state["producer"]})
    state["entities"] = entities
    state["log"].append(f"entities: {len(entities)} drafted")
    return state

# ---- step 2: joins (FK-backed deterministic; name-inferred marked low confidence) ----
def draft_joins(state):
    tables = {t["name"]: t for t in state["graph"]["tables"]}
    joins, seen = [], set()
    for t in state["graph"]["tables"]:
        for c in t["columns"]:
            if c["foreign_key"]:
                key = (t["name"], c["name"])
                seen.add(key)
                joins.append({"name": f"{_singular(t['name'])}_{_singular(c['foreign_key']['table'])}",
                    "from": _singular(t["name"]), "to": _singular(c["foreign_key"]["table"]),
                    "on": f"{t['name']}.{c['name']} = {c['foreign_key']['table']}.{c['foreign_key']['column']}",
                    "relationship": "many_to_one", "fanout_risk": "none", "status": "draft",
                    "confidence": 0.95, "evidence": [{"type": "schema", "ref": f"FK {t['name']}.{c['name']} (declared constraint)"}],
                    "produced_by": state["producer"]})
    # name-inferred: <x>_id columns with no FK but a table <x>s exists
    for t in state["graph"]["tables"]:
        for c in t["columns"]:
            if not c["foreign_key"] and c["name"].endswith("_id"):
                target = c["name"][:-3] + "s"
                if target in tables and (t["name"], c["name"]) not in seen:
                    joins.append({"name": f"{_singular(t['name'])}_{_singular(target)}",
                        "from": _singular(t["name"]), "to": _singular(target),
                        "on": f"{t['name']}.{c['name']} = {target}.id", "relationship": "many_to_one",
                        "fanout_risk": "possible", "status": "draft", "confidence": 0.55,
                        "evidence": [{"type": "schema", "ref": f"naming convention only: {t['name']}.{c['name']} — NO declared FK"}],
                        "produced_by": state["producer"]})
    state["joins"] = joins
    state["log"].append(f"joins: {len(joins)} drafted ({sum(1 for j in joins if j['confidence']>=0.9)} FK-backed)")
    return state

# ---- step 3: metrics (deterministic drafting model) ----
def draft_metrics(state):
    metrics = []
    for t in state["graph"]["tables"]:
        tname, sing = t["name"], _singular(t["name"])
        pk = next((c["name"] for c in t["columns"] if c["primary_key"]), "id")
        time_col = next((c["name"] for c in t["columns"] if c["name"].endswith("_at")), None)
        metrics.append({"name": f"count_{tname}", "label": f"Count of {_label(tname)}s" if False else f"{_label(sing)} Count",
            "description": f"Draft: count of rows in {tname}. Certifier must add business filters (e.g. status) before this means anything.",
            "synonyms": [], "measure": {"agg": "count", "expr": f"{tname}.{pk}", "filters": []},
            "time_dimension": f"{tname}.{time_col}" if time_col else None, "grains": ["day", "week", "month", "quarter"],
            "dimensions_allowed": [], "status": "draft", "version": 0, "confidence": 0.8,
            "evidence": [{"type": "schema", "ref": f"row count pattern on {tname} ({t['row_count']} rows)"}],
            "produced_by": state["producer"]})
        for c in t["columns"]:
            cname, ctype = c["name"], c["type"].lower()
            is_numeric = any(k in ctype for k in ("int", "numeric", "decimal", "real", "float", "double"))
            if is_numeric and not c["primary_key"] and not c["foreign_key"]:
                if any(r in cname for r in RATE_COLS):
                    state["log"].append(f"metrics: skipped sum for rate column {tname}.{cname} (per-row rate, not additive)")
                    continue
                bonus = 0.1 if cname in ("amount", "quantity", "total", "revenue", "sales") else 0.0
                metrics.append({"name": f"sum_{tname}_{cname}", "label": f"Total {_label(cname)} ({_label(sing)})",
                    "description": f"Draft: sum of {tname}.{cname}. Certifier must add status/filter rules and a business name.",
                    "synonyms": [], "measure": {"agg": "sum", "expr": f"{tname}.{cname}", "filters": []},
                    "time_dimension": f"{tname}.{time_col}" if time_col else None, "grains": ["day", "week", "month", "quarter"],
                    "dimensions_allowed": [], "status": "draft", "version": 0, "confidence": round(0.75 + bonus, 2),
                    "evidence": [{"type": "schema", "ref": f"additive numeric column {tname}.{cname}, distinct={c.get('profile',{}).get('distinct_count')}"}],
                    "produced_by": state["producer"]})
            if c["foreign_key"] and cname in ACTOR_FKS:
                metrics.append({"name": f"distinct_{tname}_{cname.replace('_id','')}s", "label": f"Distinct {_label(cname.replace('_id',''))}s ({_label(sing)})",
                    "description": f"Draft: distinct {cname} seen in {tname}. Certifier must define what 'active' means (filters) before use.",
                    "synonyms": [], "measure": {"agg": "count_distinct", "expr": f"{tname}.{cname}", "filters": []},
                    "time_dimension": f"{tname}.{time_col}" if time_col else None, "grains": ["day", "week", "month", "quarter"],
                    "dimensions_allowed": [], "status": "draft", "version": 0, "confidence": 0.7,
                    "evidence": [{"type": "schema", "ref": f"actor FK {tname}.{cname} -> {c['foreign_key']['table']}"}],
                    "produced_by": state["producer"]})
    state["metrics"] = metrics
    state["log"].append(f"metrics: {len(metrics)} drafted")
    return state

# ---- step 4: optional LLM enrichment (names/labels/synonyms only — never formulas) ----
ENRICH_SCHEMA = '{"metrics": [{"name": str, "label": str, "synonyms": [str], "description": str}]}'
def enrich_with_llm(state, client):
    if client is None:
        state["log"].append("enrich: no LLM configured — deterministic drafts kept")
        return state
    try:
        prompt_path = pathlib.Path(__file__).resolve().parents[2] / "prompts" / "metric_draft" / "v1.md"
        template = prompt_path.read_text()
        payload = json.dumps([{"name": m["name"], "expr": m["measure"]["expr"], "agg": m["measure"]["agg"]} for m in state["metrics"]])
        result = client.complete_json(template.replace("{{METRICS}}", payload), ENRICH_SCHEMA)
        by_name = {m["name"]: m for m in result.get("metrics", [])}
        applied = 0
        for m in state["metrics"]:
            e = by_name.get(m["name"])
            if e:
                m["label"] = e.get("label", m["label"]); m["synonyms"] = e.get("synonyms", [])
                m["description"] = e.get("description", m["description"]); applied += 1
                m["evidence"].append({"type": "llm_enrichment", "ref": f"{client.provider}:{client.model} prompt {PROMPT_VERSION}"})
        state["log"].append(f"enrich: LLM relabeled {applied} metrics ({client.provider}:{client.model})")
    except Exception as ex:
        state["log"].append(f"enrich: LLM failed ({type(ex).__name__}) — deterministic drafts kept")
    return state

# ---- step 5: write draft pack + review queue ----
def write_draft_pack(state, out_dir):
    out = pathlib.Path(out_dir)
    for sub in ("entities", "metrics", "joins"): (out / sub).mkdir(parents=True, exist_ok=True)
    for e in state["entities"]:
        (out / "entities" / f"{e['name']}.yml").write_text(yaml.safe_dump(e, sort_keys=False))
    for m in state["metrics"]:
        (out / "metrics" / f"{m['name']}.yml").write_text(yaml.safe_dump(m, sort_keys=False))
    (out / "joins" / "joins.yml").write_text(yaml.safe_dump({"joins": state["joins"]}, sort_keys=False))
    queue = sorted(
        [{"kind": "entity", "name": e["name"], "confidence": e["confidence"]} for e in state["entities"]] +
        [{"kind": "join", "name": j["name"], "confidence": j["confidence"]} for j in state["joins"]] +
        [{"kind": "metric", "name": m["name"], "confidence": m["confidence"]} for m in state["metrics"]],
        key=lambda x: x["confidence"])
    all_conf = [x["confidence"] for x in queue]
    report = {"counts": {"entities": len(state["entities"]), "joins": len(state["joins"]), "metrics": len(state["metrics"])},
              "avg_confidence": round(sum(all_conf) / len(all_conf), 3) if all_conf else 0,
              "review_queue_lowest_confidence_first": queue, "log": state["log"], "producer": state["producer"]}
    (out / "draft_report.json").write_text(json.dumps(report, indent=2))
    return report

def run_draft(graph, out_dir, llm_client=None):
    producer = f"deterministic-draft-model prompt {PROMPT_VERSION}" if llm_client is None else f"{llm_client.provider}:{llm_client.model} prompt {PROMPT_VERSION}"
    state = {"graph": graph, "log": [], "producer": producer}
    for step in (draft_entities, draft_joins, draft_metrics):
        state = step(state)
    state = enrich_with_llm(state, llm_client)
    report = write_draft_pack(state, out_dir)
    state["log"].append(f"wrote draft pack to {out_dir}")
    return report
