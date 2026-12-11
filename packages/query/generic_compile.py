"""Generic compiler: builds SQL for ONE certified metric directly from its YAML —
agg + expr + filters + time_dimension — plus an optional grouping by a time grain
(day/week/month/quarter/year) or by a dimension reachable through ONE certified
join. This is what makes a freshly certified draft answerable with no code change,
on a warehouse Verity has never seen.

Sprint 8: schema-qualified tables, structured filters, quoted identifiers, and
dimension columns taken from the certified entity (not guessed from entity names).
Multi-metric questions, derived metrics, and multi-hop dimensions still refuse,
honestly. Filters come from certified YAML only — never from the question.
Suggested (unconfirmed) filters are not read here at all: a suggestion the human
ignored cannot change SQL, by construction.
"""
from .compile import _where, _time, grain_expr, quote_ident, render_filters
from .plan import GRAINS

AGG = {"sum": "SUM", "count": "COUNT", "count_distinct": "COUNT(DISTINCT %s)",
       "avg": "AVG", "min": "MIN", "max": "MAX"}

def _table_of(expr):
    return str(expr).rsplit(".", 1)[0]

def _join_tables(on):
    sides = [s.strip() for s in str(on).split("=", 1)]
    return {_table_of(s) for s in sides} if len(sides) == 2 else set()

def compile_metric(name, m, pack, dimension=None, time_range=None, dialect="sqlite"):
    """Compile one metric definition. Used for certified asks and for draft
    previews (the preview path passes the draft definition explicitly; nothing
    here can make a draft askable)."""
    agg, expr = m["measure"]["agg"], m["measure"]["expr"]
    if agg == "derived":
        raise ValueError(f"{name} is derived; the generic compiler does not compile derived "
                         f"metrics yet (Sprint 9 candidate). Refused rather than approximated.")
    if agg not in AGG: raise ValueError(f"unsupported agg {agg}")
    qexpr = quote_ident(expr)
    agg_sql = AGG[agg] % qexpr if "%s" in AGG[agg] else f"{AGG[agg]}({qexpr})"
    base_table = _table_of(expr)
    conds = render_filters(m["measure"].get("filters"), dialect)
    td = m.get("time_dimension")
    if td: conds += _time(td, time_range)
    joins_sql, group_expr = "", None
    if dimension:
        if dimension in GRAINS:
            if not td: raise ValueError(f"{name} has no time_dimension to group by {dimension}")
            group_expr = grain_expr(dimension, td, dialect)
        else:
            ent_name, dim_name = dimension.rsplit(".", 1)
            ent = pack["entities"].get(ent_name)
            if not ent: raise ValueError(f"dimension entity {ent_name} is not certified")
            dim = next((d for d in ent.get("dimensions", []) or [] if d["name"] == dim_name), None)
            if not dim: raise ValueError(f"{dimension} is not a dimension of certified entity {ent_name}")
            dim_col = dim.get("column") or f"{ent['table']}.{dim_name}"
            dim_table = _table_of(dim_col)
            if dim_table != base_table:
                join = next((j for j in pack["joins"]
                             if _join_tables(j["on"]) == {base_table, dim_table}), None)
                if not join:
                    raise ValueError(f"no certified one-hop join from {base_table} to {dim_table}")
                lhs, rhs = [s.strip() for s in join["on"].split("=", 1)]
                joins_sql = (f" JOIN {quote_ident(dim_table)} "
                             f"ON {quote_ident(lhs)} = {quote_ident(rhs)}")
            group_expr = quote_ident(dim_col)
    sel = (f"{group_expr} AS grp, " if group_expr else "") + f"{agg_sql} AS {quote_ident(name)}"
    sql = f"SELECT {sel} FROM {quote_ident(base_table)}{joins_sql}" + _where(conds)
    if group_expr: sql += " GROUP BY grp ORDER BY grp"
    return sql

def compile_generic(p, pack, dialect="sqlite"):
    if len(p.metrics) != 1:
        raise ValueError("the generic compiler handles one metric at a time; split the question")
    name = p.metrics[0]
    sql = compile_metric(name, pack["metrics"][name], pack,
                         dimension=p.dimensions[0] if p.dimensions else None,
                         time_range=p.time_range, dialect=dialect)
    return sql, [name]
