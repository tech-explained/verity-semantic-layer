"""Workspace draft editing (Sprint 8) — the missing half of the pilot loop.

Before this, a workspace draft could be certified or rejected but not fixed:
adding the status filter every draft asks for meant hand-editing YAML on disk.
Edits are validated against the workspace's profiled schema graph:
- filters must be structured {column, op, values}; free-form SQL is rejected;
- filter columns must be profiled columns, and enum values must have been
  observed in that column;
- time_dimension must be a profiled date/timestamp column;
- dimensions_allowed must be dimensions known to this workspace.
Names, measures (agg/expr), and status are not editable here: changing what a
metric measures is a new draft, and only certification changes status.
"""
import json, pathlib
from packages.query.compile import check_structured_filters
from .certify import edit_draft, get_draft_object, _known_tables_and_dims

EDITABLE = {"label", "description", "synonyms", "ambiguous_phrases", "format",
            "filters", "time_dimension", "dimensions_allowed", "fanout_dimensions"}

def schema_columns(ws_dir):
    """{qualified column: column dict} from the workspace's crawled graph."""
    graph_path = pathlib.Path(ws_dir) / "schema_graph.json"
    if not graph_path.exists():
        return {}, {}
    graph = json.loads(graph_path.read_text())
    cols, tables = {}, {}
    for t in graph.get("tables", []):
        ref = t.get("qualified_name") or t["name"]
        tables[ref] = t
        for c in t["columns"]:
            cols[f"{ref}.{c['name']}"] = c
    return cols, tables

def object_detail(ws_dir, kind, name):
    ws = pathlib.Path(ws_dir)
    obj = get_draft_object(ws / "draft-pack", kind, name)
    detail = {"kind": kind, "name": name, "object": obj}
    if kind in ("metric", "entity"):
        cols, tables = schema_columns(ws)
        # A ratio's table is its parents' shared base table, recorded in
        # the structured derived block — measure.expr is display text.
        table = (obj.get("table") if kind == "entity"
                 else (obj.get("derived") or {}).get("base_table")
                 or str(obj["measure"]["expr"]).rsplit(".", 1)[0])
        detail["table"] = table
        t = tables.get(table) or {}
        detail["partitioning"] = t.get("partitioning")
        detail["clustering_fields"] = t.get("clustering_fields") or []
        detail["profile_basis"] = t.get("profile_basis")
        detail["profile_skipped"] = t.get("profile_skipped")
        overrides = pii_overrides(ws)
        def _col_view(q, c):
            prof = c.get("profile") or {}
            ov = overrides.get(q)
            return {"qualified": q, "name": c["name"], "type": c.get("type"),
                    "pii_suspected": (ov["pii_suspected"] if ov
                                      else bool(prof.get("pii_suspected"))),
                    "pii_reason": (f"overridden by {ov['by']}: {ov['reason']}"
                                   if ov else prof.get("pii_reason")),
                    "pii_override": ov,
                    "crawl_pii_suspected": bool(prof.get("pii_suspected")),
                    # Counts-only invariant: an override never resurrects
                    # values the crawl refused to fetch.
                    "observed_values": (None if prof.get("pii_suspected")
                                        else prof.get("observed_values")),
                    "distinct_count": prof.get("distinct_count")}
        detail["columns"] = [_col_view(q, c) for q, c in cols.items()
                             if q.rsplit(".", 1)[0] == table]
        if kind == "metric" and obj.get("derived"):
            from .derived import lineage as _lineage, load_certified_metrics, stale_reason
            certified = load_certified_metrics(ws / "pack")
            detail["derived_lineage"] = _lineage(obj, certified)
            detail["derived_stale_reason"] = stale_reason(obj, certified)
    return detail

def edit_workspace_object(ws_dir, kind, name, updates, editor="unknown"):
    ws = pathlib.Path(ws_dir)
    bad = set(updates) - EDITABLE
    if bad:
        raise ValueError(f"fields not editable: {sorted(bad)} (names and measures never "
                         f"change through edit; status changes only by certification)")
    obj = get_draft_object(ws / "draft-pack", kind, name)
    cols, _ = schema_columns(ws)
    errors, clean = [], {}
    for f in ("label", "description", "format"):
        if f in updates:
            if updates[f] is not None and not isinstance(updates[f], str):
                errors.append(f"{f} must be a string")
            else:
                clean[f] = updates[f]
    for f in ("synonyms", "ambiguous_phrases"):
        if f in updates:
            v = updates[f]
            if not isinstance(v, list) or any(not isinstance(x, str) for x in v):
                errors.append(f"{f} must be a list of strings")
            else:
                clean[f] = [x.strip().lower() for x in v if x.strip()]
    if "time_dimension" in updates:
        td = updates["time_dimension"]
        if td is None:
            clean["time_dimension"] = None
            clean["time_dimension_type"] = None
        elif td not in cols:
            errors.append(f"time_dimension {td!r} is not a profiled column of this workspace")
        elif not any(k in (cols[td].get("type") or "").lower()
                     for k in ("date", "timestamp", "datetime")) \
                and not str(td).endswith(("_at", "_date", "_on")):
            errors.append(f"time_dimension {td} is type {cols[td].get('type')}, not a date/timestamp")
        else:
            clean["time_dimension"] = td
            # The type travels with the column (never user-supplied): it is what
            # lets the BigQuery compiler emit a typed literal that prunes
            # partitions instead of DATE(col), which bills the whole table.
            clean["time_dimension_type"] = cols[td].get("type")
    if "dimensions_allowed" in updates or "fanout_dimensions" in updates:
        _, dims = _known_tables_and_dims(ws / "pack", ws / "draft-pack")
        for f in ("dimensions_allowed", "fanout_dimensions"):
            if f in updates:
                unknown = [d for d in updates[f] or [] if d not in dims]
                if unknown:
                    errors.append(f"{f}: unknown dimension(s) {unknown} in this workspace")
                else:
                    clean[f] = list(updates[f] or [])
    if obj.get("derived") and ("filters" in updates or "time_dimension" in updates):
        errors.append("a ratio carries no filters or time dimension of its "
                      "own — both come from its certified parents; edit and "
                      "re-certify a parent, then re-confirm the ratio")
    if "filters" in updates and not obj.get("derived"):
        if kind != "metric":
            errors.append("only metrics carry filters")
        else:
            errors += check_structured_filters(updates["filters"], cols)
            if not errors:
                measure = dict(obj["measure"])
                measure["filters"] = updates["filters"] or []
                clean["measure"] = measure
    if errors:
        raise ValueError("; ".join(errors))
    result = edit_draft(ws / "draft-pack", kind, name, clean, editor=editor)
    return {**result, "object": get_draft_object(ws / "draft-pack", kind, name)}


# ------------------------------------------------- PII human override (Sprint 10)
def pii_overrides(ws_dir):
    """{qualified column: latest override} — the crawl's flags are
    heuristics, and a false positive must be fixable without code."""
    p = pathlib.Path(ws_dir) / "pii_overrides.json"
    if not p.exists():
        return {}
    try:
        entries = json.loads(p.read_text())
    except (ValueError, OSError):
        return {}
    return {e["column"]: e for e in entries if isinstance(e, dict) and e.get("column")}


def override_pii(ws_dir, entity_name, column, pii_suspected, reason, editor):
    """Override one column's PII flag at edit time, recorded and audited.

    Unflagging restores the column as a dimension candidate on the draft
    entity (its values were never profiled — counts-only at crawl — so a
    human certifying it should know the profile is thin); flagging removes
    it from dimensions. The crawl graph is NOT rewritten: what the
    heuristic said stays on record next to what the human decided, in
    pii_overrides.json and the review log. If the entity is already
    certified, the response says re-certification is required — an edit
    never silently changes a certified definition."""
    import datetime
    import yaml as _yaml
    from .certify import _dump, _find, _log
    ws = pathlib.Path(ws_dir)
    if not (editor and str(reason or "").strip()):
        raise ValueError("a PII override needs an editor and a reason — "
                         "'not PII, trust me' is not an audit trail")
    if not isinstance(pii_suspected, bool):
        raise ValueError("pii_suspected must be true or false")
    entity = get_draft_object(ws / "draft-pack", "entity", entity_name)
    cols, _ = schema_columns(ws)
    if column not in cols:
        raise ValueError(f"{column!r} is not a profiled column of this workspace")
    if column.rsplit(".", 1)[0] != entity.get("table"):
        raise ValueError(f"{column} is not on {entity_name}'s table "
                         f"({entity.get('table')})")
    col = cols[column]
    was = bool((col.get("profile") or {}).get("pii_suspected"))
    entry = {"column": column, "entity": entity_name,
             "pii_suspected": pii_suspected, "crawl_flagged": was,
             "crawl_reason": (col.get("profile") or {}).get("pii_reason"),
             "reason": reason, "by": editor,
             "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
    path = ws / "pii_overrides.json"
    entries = []
    if path.exists():
        try:
            entries = json.loads(path.read_text())
        except (ValueError, OSError):
            entries = []
    entries.append(entry)
    path.write_text(json.dumps(entries, indent=2))
    # The draft entity follows the human: PII list, reasons, dimensions.
    epath, obj, _idx = _find(ws / "draft-pack", "entity", entity_name)
    bare = column.rsplit(".", 1)[-1]
    obj["pii_columns"] = [c for c in obj.get("pii_columns") or [] if c != column]
    reasons = dict(obj.get("pii_column_reasons") or {})
    reasons.pop(column, None)
    dims = [d for d in obj.get("dimensions") or [] if d.get("name") != bare]
    if pii_suspected:
        obj["pii_columns"].append(column)
        reasons[column] = f"flagged by {editor}: {reason}"
    elif not col.get("primary_key") and not col.get("foreign_key") \
            and not col.get("nested") and not col.get("repeated"):
        dims.append({"name": bare, "column": column})
    obj["pii_column_reasons"] = reasons
    obj["dimensions"] = sorted(dims, key=lambda d: d["name"])
    obj["pii_overrides"] = list(obj.get("pii_overrides") or []) + [entry]
    _dump(epath, obj)
    _log(ws / "pack", {"action": "pii_override", **entry})
    certified = (ws / "pack" / "entities" / f"{entity_name}.yml").exists()
    return {**entry, "entity_object": obj,
            "recertify_required": certified,
            "note": ("the certified entity still carries the old flag until "
                     "a human re-certifies it" if certified else
                     "draft entity updated; the crawl heuristic's original "
                     "call stays on record beside yours")}

def clone_metric_draft(ws_dir, name, new_name, created_by="unknown"):
    """Clone a metric as a new DRAFT (Sprint 10, found by the derived lane).

    Conversion = completed orders / all orders needs two certified counts
    on one table with different filters, and the drafter proposes one
    count per table. Without a clone path the ratio v1's headline case is
    unbuildable except by hand-editing YAML. The clone is a draft with the
    same measure, no certification carried over, and its origin in the
    evidence — filters, label and synonyms are then edited and certified
    one-by-one like any other draft."""
    import copy
    import yaml as _yaml
    from .certify import _log
    from .derived import _NAME
    ws = pathlib.Path(ws_dir)
    if not _NAME.match(str(new_name or "")):
        raise ValueError("metric name must be lowercase snake_case ([a-z][a-z0-9_]*)")
    if (ws / "draft-pack" / "metrics" / f"{new_name}.yml").exists() or \
            (ws / "pack" / "metrics" / f"{new_name}.yml").exists():
        raise ValueError(f"metric {new_name} already exists in this workspace")
    src = get_draft_object(ws / "draft-pack", "metric", name)
    if src.get("derived"):
        raise ValueError("a ratio is not cloned — create the ratio you mean "
                         "from its certified parents")
    m = copy.deepcopy(src)
    m.update({"name": new_name, "status": "draft", "version": 0,
              "tier": "review",
              "tier_reason": (f"human clone of {name} by {created_by}, usually "
                              "to carry different filters (completed vs all). "
                              "Review tier: edit, preview, certify one-by-one"),
              "produced_by": f"human clone of {name} ({created_by})"})
    for k in ("certified_by", "certified_at", "rejected_by", "rejection_reason"):
        m.pop(k, None)
    m.setdefault("evidence", []).append(
        {"type": "human", "ref": f"cloned from {name} by {created_by}"})
    (ws / "draft-pack" / "metrics" / f"{new_name}.yml").write_text(
        _yaml.safe_dump(m, sort_keys=False))
    _log(ws / "pack", {"action": "metric_cloned", "from": name,
                       "name": new_name, "by": created_by})
    return {"object": m, "note": "draft clone — no certification carried over"}
