"""Shared SQL compilation helpers (Sprint 8). Generic only: identifier quoting,
time ranges, time grains, and rendering of *structured* certified filters.

A structured filter is {"column": "schema.table.col", "op": ..., "values": [...]}
— validated against the profiled schema at edit time, rendered here with quoted
identifiers and escaped literals. Legacy string filters in hand-authored certified
YAML still pass through (they are human-certified definitions, not user input);
the edit API refuses to create new ones. Nothing in a question ever reaches SQL.
"""
import re

def quote_ident(ident):
    """Quote a possibly schema-qualified identifier, part by part."""
    return ".".join('"' + part.replace('"', '""') + '"' for part in str(ident).split("."))

def _where(conds):
    return (" WHERE " + " AND ".join(conds)) if conds else ""

def _time(cond_col, tr):
    if not tr: return []
    c = quote_ident(cond_col)
    return [f"{c} >= '{tr['start']}'", f"{c} < '{tr['end']}'"]

def grain_expr(grain, time_col, dialect="sqlite"):
    c = quote_ident(time_col)
    if dialect == "postgres":
        fmt = {"month": "YYYY-MM", "quarter": 'YYYY-"Q"Q', "year": "YYYY",
               "day": "YYYY-MM-DD", "week": 'IYYY-"W"IW'}[grain]
        return f"to_char(date_trunc('{grain}', {c}), '{fmt}')"
    if grain == "month": return f"strftime('%Y-%m', {c})"
    if grain == "year": return f"strftime('%Y', {c})"
    if grain == "day": return f"date({c})"
    if grain == "week": return f"strftime('%Y-W%W', {c})"
    if grain == "quarter":
        return f"strftime('%Y', {c}) || '-Q' || ((CAST(strftime('%m', {c}) AS INTEGER) - 1) / 3 + 1)"
    raise ValueError(f"unsupported grain {grain}")

# Back-compat name for compilers that only ever group time by grain here.
def _group_expr(dim, time_col, dialect="sqlite"):
    return grain_expr(dim, time_col, dialect)

FILTER_OPS = {"in", "not_in", "eq", "neq", "is_null", "is_not_null",
              "gt", "gte", "lt", "lte"}
_CMP = {"eq": "=", "neq": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}

def _literal(v, dialect="sqlite"):
    if v is None: return "NULL"
    if isinstance(v, bool):
        return ("TRUE" if v else "FALSE") if dialect == "postgres" else ("1" if v else "0")
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"

def render_filter(f, dialect="sqlite"):
    """One certified filter -> SQL condition. Dicts are structured and safe by
    construction; strings are legacy certified YAML."""
    if isinstance(f, str):
        return f
    if not isinstance(f, dict) or "column" not in f or "op" not in f:
        raise ValueError(f"malformed certified filter: {f!r}")
    col, op, values = quote_ident(f["column"]), f["op"], list(f.get("values") or [])
    if op not in FILTER_OPS:
        raise ValueError(f"unsupported filter op {op!r}")
    if op == "is_null": return f"{col} IS NULL"
    if op == "is_not_null": return f"{col} IS NOT NULL"
    if not values:
        raise ValueError(f"filter on {f['column']} ({op}) has no values")
    if op in ("in", "not_in"):
        lits = ", ".join(_literal(v, dialect) for v in values)
        return f"{col} {'IN' if op == 'in' else 'NOT IN'} ({lits})"
    return f"{col} {_CMP[op]} {_literal(values[0], dialect)}"

def render_filters(filters, dialect="sqlite"):
    return [render_filter(f, dialect) for f in filters or [] if f not in ([], "", None)]

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_ ]*(\.[A-Za-z_][A-Za-z0-9_ ]*)*$")

def check_structured_filters(filters, known_columns):
    """Edit-time validation. known_columns: {qualified column: column profile dict}.
    Returns a list of errors; free-form SQL strings are always an error."""
    errors = []
    if filters is None:
        return errors
    if not isinstance(filters, list):
        return ["filters must be a list of structured filter objects"]
    for f in filters:
        if isinstance(f, str) or not isinstance(f, dict):
            errors.append("free-form SQL filters are rejected: send structured "
                          "{column, op, values} filters validated against the profiled schema")
            continue
        col, op, values = f.get("column"), f.get("op"), f.get("values") or []
        if col not in known_columns:
            errors.append(f"filter column {col!r} is not a profiled column of this workspace")
            continue
        if op not in FILTER_OPS:
            errors.append(f"unsupported filter op {op!r} (allowed: {sorted(FILTER_OPS)})")
            continue
        if op not in ("is_null", "is_not_null") and not values:
            errors.append(f"filter on {col} ({op}) needs values")
        if any(not isinstance(v, (str, int, float, bool)) for v in values):
            errors.append(f"filter on {col}: values must be scalars")
        prof = (known_columns[col] or {}).get("profile") or {}
        observed = prof.get("observed_values")
        if observed is not None and op in ("in", "not_in", "eq", "neq"):
            obs = {str(v).lower() if isinstance(v, bool) else str(v) for v in observed}
            bad = [v for v in values if (str(v).lower() if isinstance(v, bool) else str(v)) not in obs]
            if bad:
                errors.append(f"filter on {col}: value(s) {bad} were never observed in this "
                              f"column (observed: {observed})")
    return errors
