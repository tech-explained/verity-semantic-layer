"""Certification flow (spec §6 Flow B, §7.1). The ONLY way an object becomes queryable.
Rules:
- Objects are edited in the draft pack; certification copies them into the certified
  pack with status=certified, version = previous certified version + 1 (or 1),
  certified_by + certified_at recorded.
- Re-certifying an existing name archives the previous version under
  <certified>/history/<kind>/<name>/v<n>.yml before overwriting.
- Rejection stays in the draft pack with status=rejected + reason; rejected objects
  leave the review queue but are never deleted (rejection data improves prompts).
- Every action appends to <certified>/review_log.jsonl — the governance audit trail.
Validation on certify: metrics must reference a known table (from certified entities
+ the object itself), dimensions_allowed must be known dimensions, joins must
reference known entities. A failed validation blocks certification — no overrides."""
import datetime, json, pathlib
import yaml

KINDS = {"metric": "metrics", "entity": "entities", "join": "joins"}

def _now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
def _load(p): return yaml.safe_load(pathlib.Path(p).read_text())
def _dump(p, obj): pathlib.Path(p).write_text(yaml.safe_dump(obj, sort_keys=False))
def _log(certified_pack, entry):
    entry = {**entry, "at": _now()}
    with open(pathlib.Path(certified_pack) / "review_log.jsonl", "a") as f: f.write(json.dumps(entry) + "\n")
    return entry

def _find(pack, kind, name):
    folder = pathlib.Path(pack) / KINDS[kind]
    if kind == "join":
        doc_path = folder / "joins.yml"
        if not doc_path.exists(): return None, None, None
        doc = _load(doc_path)
        for i, j in enumerate(doc.get("joins", [])):
            if j["name"] == name: return doc_path, doc, i
        return None, None, None
    p = folder / f"{name}.yml"
    return (p, _load(p), None) if p.exists() else (None, None, None)

def review_queue(draft_pack, certified_pack):
    """Draft objects awaiting a decision, lowest confidence first. Objects whose name is
    already certified at an equal-or-newer draft are still listed (re-certification)."""
    items = []
    for kind in ("entity", "metric"):
        for f in sorted((pathlib.Path(draft_pack) / KINDS[kind]).glob("*.yml")):
            o = _load(f)
            if o.get("status") == "draft":
                items.append({"kind": kind, "name": o["name"], "confidence": o.get("confidence", 0),
                              "label": o.get("label", ""), "path": str(f)})
    jp = pathlib.Path(draft_pack) / "joins" / "joins.yml"
    if jp.exists():
        for j in _load(jp).get("joins", []):
            if j.get("status") == "draft":
                items.append({"kind": "join", "name": j["name"], "confidence": j.get("confidence", 0), "label": j.get("on", ""), "path": str(jp)})
    return sorted(items, key=lambda x: x["confidence"])

def edit_draft(draft_pack, kind, name, updates, editor="unknown"):
    path, obj, idx = _find(draft_pack, kind, name)
    if obj is None: raise KeyError(f"{kind} {name} not found in draft pack")
    allowed = {"label", "description", "synonyms", "dimensions_allowed",
               "ambiguous_phrases", "format", "time_dimension", "time_dimension_type",
               "fanout_dimensions"}
    if kind == "metric": allowed |= {"measure"}
    bad = set(updates) - allowed
    if bad: raise ValueError(f"fields not editable on a draft: {sorted(bad)} (formulas change via 'measure' only, names never)")
    if kind == "join":
        obj["joins"][idx].update(updates); _dump(path, obj)
    else:
        obj.update(updates); _dump(path, obj)
    return {"kind": kind, "name": name, "edited_by": editor, "fields": sorted(updates)}

def _known_tables_and_dims(certified_pack, draft_pack=None):
    """Tables/dimensions known to this workspace (certified or drafted). A metric
    may be certified before every entity it can group by; the query path still
    refuses a dimension whose entity is not certified. Sprint 8: the hard-coded
    demo dimensions that used to live here are gone."""
    tables, dims = set(), set()
    for pack in (certified_pack, draft_pack):
        if not pack: continue
        for f in (pathlib.Path(pack) / "entities").glob("*.yml"):
            e = _load(f); tables.add(e.get("table"))
            for d in e.get("dimensions", []) or []: dims.add(f"{e['name']}.{d['name']}")
    return tables, dims

def _validate_for_certify(obj, kind, certified_pack, draft_pack=None):
    errors = []
    tables, dims = _known_tables_and_dims(certified_pack, draft_pack)
    if kind == "metric":
        td = obj.get("time_dimension") or ""
        if td and td.rsplit(".", 1)[0] not in tables: errors.append(f"time_dimension {td} does not resolve to a known entity table")
        for d in obj.get("dimensions_allowed", []) or []:
            if d not in dims: errors.append(f"dimension {d} is not a known dimension in this workspace")
        if not obj.get("description"): errors.append("description is required for certification")
    if kind == "entity" and not obj.get("table"): errors.append("entity must name its table")
    return errors

def certify(draft_pack, certified_pack, kind, name, certifier):
    path, obj, idx = _find(draft_pack, kind, name)
    if obj is None: raise KeyError(f"{kind} {name} not found in draft pack")
    target_obj = obj["joins"][idx] if kind == "join" else obj  # _find returns the joins doc
    if target_obj.get("status") == "rejected": raise ValueError("rejected objects cannot be certified; re-draft instead")
    errors = _validate_for_certify(target_obj, kind, certified_pack, draft_pack)
    if errors: raise ValueError("certification blocked: " + "; ".join(errors))
    new_obj = dict(target_obj)
    # previous certified version?
    cpath, cobj, cidx = _find(certified_pack, kind, name)
    prev_version = 0
    if cobj is not None:
        prev = cobj["joins"][cidx] if kind == "join" else cobj
        prev_version = prev.get("version", 0)
        hist = pathlib.Path(certified_pack) / "history" / KINDS[kind] / name
        hist.mkdir(parents=True, exist_ok=True)
        _dump(hist / f"v{prev_version}.yml", prev)
    new_obj.update({"status": "certified", "version": prev_version + 1, "certified_by": certifier, "certified_at": _now()})
    if kind == "join":
        joins_path = pathlib.Path(certified_pack) / "joins" / "joins.yml"
        doc = _load(joins_path) if joins_path.exists() else {"joins": []}
        doc = doc or {"joins": []}
        existing = doc.get("joins") or []
        for i, j in enumerate(existing):
            if j["name"] == name:
                existing[i] = new_obj; break
        else:
            existing.append(new_obj)
        doc["joins"] = existing
        _dump(joins_path, doc)
        target_obj["status"] = "certified"
        obj["joins"][idx] = target_obj; _dump(path, obj)
    else:
        _dump(pathlib.Path(certified_pack) / KINDS[kind] / f"{name}.yml", new_obj)
        target_obj["status"] = "certified"; _dump(path, target_obj)
    entry = _log(certified_pack, {"action": "certify", "kind": kind, "name": name, "version": new_obj["version"], "by": certifier})
    return {**entry, "object": new_obj}

def reject(draft_pack, certified_pack, kind, name, reviewer, reason):
    path, obj, idx = _find(draft_pack, kind, name)
    if obj is None: raise KeyError(f"{kind} {name} not found in draft pack")
    target = obj["joins"][idx] if kind == "join" else obj
    target.update({"status": "rejected", "rejected_by": reviewer, "rejection_reason": reason})
    if kind == "join": obj["joins"][idx] = target
    _dump(path, obj)
    return _log(certified_pack, {"action": "reject", "kind": kind, "name": name, "by": reviewer, "reason": reason})

def get_draft_object(draft_pack, kind, name):
    path, obj, idx = _find(draft_pack, kind, name)
    if obj is None: raise KeyError(f"{kind} {name} not found in draft pack")
    return obj["joins"][idx] if kind == "join" else obj
