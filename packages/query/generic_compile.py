"""Generic compiler (Sprint 7): builds SQL for ONE certified metric directly from its
YAML — agg + expr + filters + time_dimension — plus an optional grouping by month or by
a dimension reachable through ONE certified join. This is what makes a freshly certified
draft (count_*, sum_*, distinct_*) answerable with no registry entry.
Multi-metric questions and multi-hop dimensions still refuse, honestly.
Filters come from certified YAML only (trusted, human-reviewed) — never from the question."""
from .compile import _where, _time, _group_expr

AGG = {"sum": "SUM", "count": "COUNT", "count_distinct": "COUNT(DISTINCT %s)", "avg": "AVG"}

def compile_generic(p, pack, dialect="sqlite"):
    if len(p.metrics) != 1:
        raise ValueError("generic compiler handles one metric at a time; split the question")
    name = p.metrics[0]
    m = pack["metrics"][name]
    agg, expr = m["measure"]["agg"], m["measure"]["expr"]
    if agg == "derived":
        raise ValueError(f"{name} is derived and has no generic compilation; it needs a registry entry")
    if agg not in AGG: raise ValueError(f"unsupported agg {agg}")
    agg_sql = AGG[agg] % expr if "%s" in AGG[agg] else f"{AGG[agg]}({expr})"
    base_table = expr.split(".")[0]
    conds = [f for f in (m["measure"].get("filters") or []) if isinstance(f, str)]
    td = m.get("time_dimension")
    if td: conds += _time(td, p.time_range)
    joins_sql, group_expr = "", None
    if p.dimensions:
        dim = p.dimensions[0]
        if dim == "month":
            if not td: raise ValueError(f"{name} has no time_dimension to group by month")
            group_expr = _group_expr("month", td, dialect)
        else:
            ent_name, col = dim.split(".", 1)
            ent = pack["entities"].get(ent_name)
            if not ent: raise ValueError(f"dimension entity {ent_name} is not certified")
            dim_table = ent["table"]
            if dim_table == base_table:
                group_expr = dim.replace(".", ".", 1)
            else:
                join = next((j for j in pack["joins"] if {j["on"].split("=")[0].strip().split(".")[0], j["on"].split("=")[1].strip().split(".")[0]} == {base_table, dim_table}), None)
                if not join: raise ValueError(f"no certified one-hop join from {base_table} to {dim_table}")
                joins_sql = f" JOIN {dim_table} ON {join['on']}"
                group_expr = f"{dim_table}.{col}"
    sel = (f"{group_expr} AS grp, " if group_expr else "") + f"{agg_sql} AS {name}"
    sql = f"SELECT {sel} FROM {base_table}{joins_sql}" + _where(conds)
    if group_expr: sql += " GROUP BY grp ORDER BY grp"
    return sql, [name]
