"""Derived metrics, narrow v1 (Sprint 10): the ratio of two CERTIFIED metrics.

The whole scope, stated so refusals can name it: same base table, same time
dimension, dimensions = the intersection of the parents' allowed sets,
fan-out = the union (the stricter parent wins), filters may differ
(conditional aggregation in the compiler: conversion = completed / all).
References are metric name+version. If a parent is re-certified at a new
version the ratio is STALE and refuses until a human re-confirms it — no
silent drift, which is the governance story, not a nicety.

Explicitly not, and refused in plain words rather than approximated:
cross-table ratios, derived-of-derived, arithmetic expressions,
multi-metric questions, and question-time "X per Y" invention. Those are a
compiler project of their own; half-building them here would be worse
than refusing.

YAML shape (the structured `derived` block is the authority; measure.expr
is display text and is never parsed for SQL):

    measure: {agg: derived, expr: "<numerator> / <denominator>", filters: []}
    derived:
      kind: ratio
      numerator:   {name: ..., version: 2}
      denominator: {name: ..., version: 1}
      base_table: schema.table
      zero_denominator: null
      proposal: true        # only on drafter proposals whose parents are
                            # not certified yet (versions null, inert)
"""
import pathlib, re
import yaml

LIMIT = ("derived v1 is the ratio of two certified metrics on the same base "
         "table with the same time dimension — cross-table ratios, "
         "derived-of-derived, arithmetic expressions and multi-metric "
         "questions are not compiled, and are refused rather than approximated")


def _table_of(expr):
    return str(expr).rsplit(".", 1)[0]


def is_derived(m):
    return (m.get("measure") or {}).get("agg") == "derived" and bool(m.get("derived"))


def load_certified_metrics(certified_pack):
    out = {}
    for f in sorted((pathlib.Path(certified_pack) / "metrics").glob("*.yml")):
        m = yaml.safe_load(f.read_text()) or {}
        if m.get("status") == "certified":
            out[m["name"]] = m
    return out


def check_parents(num_name, den_name, certified):
    """(numerator, denominator) certified definitions, or ValueError naming
    the exact limit that was hit. `certified` is {name: definition} and
    must contain certified objects only — a draft parent is an
    uncertified parent, however reasonable it looks."""
    if num_name == den_name:
        raise ValueError("a ratio of a metric to itself is always 1; "
                         "pick two different certified metrics")
    parents = []
    for role, name in (("numerator", num_name), ("denominator", den_name)):
        m = certified.get(name)
        if m is None:
            raise ValueError(
                f"{role} {name!r} is not a certified metric in this workspace "
                f"— a ratio binds certified definitions only (certified: "
                f"{', '.join(sorted(certified)) or 'none yet'}). Certify the "
                "parents first, then the ratio")
        if (m.get("measure") or {}).get("agg") == "derived":
            raise ValueError(f"{role} {name} is itself derived: {LIMIT}")
        parents.append(m)
    num, den = parents
    nt, dt = _table_of(num["measure"]["expr"]), _table_of(den["measure"]["expr"])
    if nt != dt:
        raise ValueError(
            f"cross-table ratio refused: {num_name} is on {nt} and "
            f"{den_name} is on {dt}. {LIMIT}. A human can model the "
            "cross-table quantity as its own certified metric first if the "
            "warehouse supports it")
    if (num.get("time_dimension") or None) != (den.get("time_dimension") or None):
        raise ValueError(
            f"parents disagree on time: {num_name} uses "
            f"{num.get('time_dimension')}, {den_name} uses "
            f"{den.get('time_dimension')} — a ratio grouped by a month must "
            f"mean the same month in both halves. {LIMIT}")
    return num, den


def derived_fields(num, den):
    """The fields the parents decide, never the request: dimensions are
    the intersection, fan-out the union, grains the intersection. A caller
    asking for a wider dimension set gets the intersection and the reason
    is in the YAML."""
    grains = [g for g in (num.get("grains") or [])
              if g in (den.get("grains") or [])] or \
        list(num.get("grains") or ["day", "week", "month", "quarter", "year"])
    fields = {
        "derived": {"kind": "ratio",
                    "numerator": {"name": num["name"], "version": num["version"]},
                    "denominator": {"name": den["name"], "version": den["version"]},
                    "base_table": _table_of(num["measure"]["expr"]),
                    "zero_denominator": "null"},
        "measure": {"agg": "derived",
                    "expr": f"{num['name']} / {den['name']}", "filters": []},
        "time_dimension": num.get("time_dimension"),
        "grains": grains,
        "dimensions_allowed": sorted(set(num.get("dimensions_allowed") or [])
                                     & set(den.get("dimensions_allowed") or [])),
        "fanout_dimensions": sorted(set(num.get("fanout_dimensions") or [])
                                    | set(den.get("fanout_dimensions") or [])),
    }
    for k in ("time_dimension_type", "partition_column", "partition_require_filter"):
        if num.get(k) is not None:
            fields[k] = num[k]
    if num.get("warnings"):
        fields["warnings"] = list(num["warnings"])
    return fields


def stale_reason(m, certified):
    """Why this ratio may not run against the current certified pack, or
    None when both parents are certified at exactly the bound versions."""
    d = m.get("derived") or {}
    for role in ("numerator", "denominator"):
        ref = d.get(role) or {}
        parent = certified.get(ref.get("name"))
        if parent is None:
            return (f"{role} {ref.get('name')} is not certified in this "
                    "workspace — the ratio is inert until both parents are "
                    "certified and a human re-confirms it")
        if ref.get("version") is None:
            return (f"this ratio was proposed before {ref.get('name')} was "
                    "certified, so it binds no certified version — "
                    "re-confirm it to bind the current parents")
        if parent.get("version") != ref.get("version"):
            return (f"STALE: {role} {ref['name']} was re-certified at "
                    f"v{parent.get('version')} after this ratio bound "
                    f"v{ref['version']}. The ratio refuses until a human "
                    "re-confirms it against the new definition — no silent drift")
    return None


_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


def build_ratio_draft(name, label, description, numerator, denominator,
                      certified, created_by="unknown", synonyms=None,
                      format=None):
    if not _NAME.match(str(name or "")):
        raise ValueError("metric name must be lowercase snake_case "
                         "([a-z][a-z0-9_]*) — it becomes a YAML file and a "
                         "SQL alias")
    if not (label and description):
        raise ValueError("label and description are required: a ratio "
                         "nobody has described is a number nobody can defend")
    num, den = check_parents(numerator, denominator, certified)
    m = {"name": name, "label": label, "description": description,
         "synonyms": [" ".join(str(s).lower().split()) for s in (synonyms or [])
                      if str(s).strip()],
         **derived_fields(num, den),
         "suggested_filters": [],
         "tier": "review",
         "tier_reason": (f"human-created ratio of certified {num['name']} "
                         f"v{num['version']} / {den['name']} v{den['version']} "
                         "on the same base table. Review tier: preview it, "
                         "then certify it one-by-one like everything else"),
         "confidence": 0.6,
         "evidence": [{"type": "human",
                       "ref": f"ratio created by {created_by} from certified "
                              f"{num['name']} v{num['version']} and "
                              f"{den['name']} v{den['version']}"}],
         "status": "draft", "version": 0,
         "produced_by": f"human ratio builder ({created_by})"}
    if format:
        m["format"] = format
    elif num.get("format") == "money" and den["measure"]["agg"] in ("count", "count_distinct"):
        m["format"] = "money"
    return m


def lineage(m, certified, fragments=None):
    """Both parents, their versions, definitions and (when the compiler
    supplies them) the exact SQL fragments each half contributed."""
    d = m.get("derived") or {}
    out = {"kind": "ratio", "base_table": d.get("base_table"),
           "zero_denominator": "null (shown with its reason, never 0)"}
    for role in ("numerator", "denominator"):
        ref = d.get(role) or {}
        p = certified.get(ref.get("name")) or {}
        out[role] = {"name": ref.get("name"), "bound_version": ref.get("version"),
                     "certified_version": p.get("version"),
                     "label": p.get("label"), "description": p.get("description"),
                     "measure": p.get("measure"),
                     "time_dimension": p.get("time_dimension"),
                     "sql_fragment": (fragments or {}).get(role)}
    return out


# ------------------------------------------------------- workspace operations
def create_ratio_draft(ws_dir, name, label, description, numerator, denominator,
                       created_by="unknown", synonyms=None, format=None):
    """Create a ratio DRAFT from certified parents. It previews and
    certifies through the ordinary one-by-one flow; creating it certifies
    nothing."""
    ws = pathlib.Path(ws_dir)
    if (ws / "draft-pack" / "metrics" / f"{name}.yml").exists() or \
            (ws / "pack" / "metrics" / f"{name}.yml").exists():
        raise ValueError(f"metric {name} already exists in this workspace — "
                         "names never silently change meaning; pick a new name")
    certified = load_certified_metrics(ws / "pack")
    m = build_ratio_draft(name, label, description, numerator, denominator,
                          certified, created_by=created_by, synonyms=synonyms,
                          format=format)
    (ws / "draft-pack" / "metrics").mkdir(parents=True, exist_ok=True)
    (ws / "draft-pack" / "metrics" / f"{name}.yml").write_text(
        yaml.safe_dump(m, sort_keys=False))
    from .certify import _log
    _log(ws / "pack", {"action": "derived_draft_created", "name": name,
                       "by": created_by, "derived": m["derived"]})
    return {"object": m, "derived_lineage": lineage(m, certified),
            "note": "draft only — preview it, then certify it one-by-one"}


def reconfirm_ratio(ws_dir, name, by):
    """Bind a ratio to its parents' CURRENT certified versions.

    Two honest cases, one human action:
    - a drafter proposal (or unbound draft): binds the now-certified
      parents and STAYS a draft for preview + one-by-one certification;
    - a certified ratio gone stale: recomputes the parent-decided fields
      (intersection dimensions, union fan-out), then re-certifies at a new
      version under the human who re-confirmed it. Nothing here runs on a
      schedule and nothing drifts silently."""
    from .certify import _dump, _log, certify
    ws = pathlib.Path(ws_dir)
    draft_path = ws / "draft-pack" / "metrics" / f"{name}.yml"
    cert_path = ws / "pack" / "metrics" / f"{name}.yml"
    if not draft_path.exists() and not cert_path.exists():
        raise KeyError(f"metric {name} not found in this workspace")
    certified = load_certified_metrics(ws / "pack")
    was_certified = cert_path.exists() and \
        (yaml.safe_load(cert_path.read_text()) or {}).get("status") == "certified"
    # The certified copy is the truth for label/description when it exists.
    obj = yaml.safe_load((cert_path if was_certified else draft_path).read_text())
    if not obj.get("derived"):
        raise ValueError(f"{name} is not a derived ratio")
    d = obj["derived"]
    num, den = check_parents(d["numerator"]["name"], d["denominator"]["name"],
                             certified)
    before = {"numerator": d["numerator"], "denominator": d["denominator"]}
    obj.update(derived_fields(num, den))
    obj["tier"] = "review"
    obj["tier_reason"] = (f"ratio of certified {num['name']} v{num['version']} / "
                          f"{den['name']} v{den['version']}, re-confirmed by {by}")
    obj.setdefault("evidence", []).append(
        {"type": "human",
         "ref": f"re-confirmed by {by} against {num['name']} v{num['version']} "
                f"and {den['name']} v{den['version']} (was {before})"})
    obj["status"] = "draft"
    draft_path.parent.mkdir(parents=True, exist_ok=True)
    _dump(draft_path, obj)
    _log(ws / "pack", {"action": "derived_reconfirmed", "name": name, "by": by,
                       "before": before, "derived": obj["derived"],
                       "was_certified": was_certified})
    if was_certified:
        result = certify(ws / "draft-pack", ws / "pack", "metric", name,
                         certifier=by)
        return {"status": "certified", "version": result["version"],
                "object": result["object"],
                "derived_lineage": lineage(result["object"], certified),
                "note": "stale ratio re-confirmed and re-certified at a new "
                        "version under your name"}
    return {"status": "draft", "object": obj,
            "derived_lineage": lineage(obj, certified),
            "note": "parents bound at their certified versions; still a "
                    "draft — preview it, then certify it"}
