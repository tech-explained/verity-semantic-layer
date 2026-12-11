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
    if kind == "metric":
        cols, tables = schema_columns(ws)
        table = str(obj["measure"]["expr"]).rsplit(".", 1)[0]
        detail["table"] = table
        t = tables.get(table) or {}
        detail["partitioning"] = t.get("partitioning")
        detail["clustering_fields"] = t.get("clustering_fields") or []
        detail["profile_basis"] = t.get("profile_basis")
        detail["profile_skipped"] = t.get("profile_skipped")
        detail["columns"] = [
            {"qualified": q, "name": c["name"], "type": c.get("type"),
             "pii_suspected": bool((c.get("profile") or {}).get("pii_suspected")),
             "observed_values": (c.get("profile") or {}).get("observed_values"),
             "distinct_count": (c.get("profile") or {}).get("distinct_count")}
            for q, c in cols.items() if q.rsplit(".", 1)[0] == table]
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
    if "filters" in updates:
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
