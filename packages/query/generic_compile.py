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

Sprint 9: BigQuery dialect. Tables are one backticked qualified name
(`data-project.dataset.table`) under an alias, and every column is rendered
through that alias — a four-part column path is something BigQuery would have
to guess at, and a filter naming a table the query does not read refuses
instead of compiling into a cross join. Time filters are typed literals
against the bare column (see compile._time) so partition pruning happens.
"""
from .compile import _where, _time, grain_expr, quote_bq_ident, quote_ident, render_filters
from .plan import GRAINS

AGG = {"sum": "SUM", "count": "COUNT", "count_distinct": "COUNT(DISTINCT %s)",
       "avg": "AVG", "min": "MIN", "max": "MAX"}

def _table_of(expr):
    return str(expr).rsplit(".", 1)[0]

def _join_tables(on):
    sides = [s.strip() for s in str(on).split("=", 1)]
    return {_table_of(s) for s in sides} if len(sides) == 2 else set()

def cost_warnings(m, time_range=None):
    """Warnings a person should see BEFORE the bytes: a metric on a partitioned
    table whose compiled query carries no partition filter scans every
    partition. A time range only counts if the time dimension IS the partition
    column — filtering some other date prunes nothing."""
    part = m.get("partition_column")
    if not part:
        return []
    filters = [f for f in (m.get("measure") or {}).get("filters") or [] if isinstance(f, dict)]
    if (time_range and m.get("time_dimension") == part) or \
            any(f.get("column") == part for f in filters):
        return []
    required = (" This table REQUIRES a partition filter, so BigQuery will reject "
                "the query outright." if m.get("partition_require_filter") else "")
    return [f"cost warning: {_table_of(part)} is partitioned on {part.rsplit('.', 1)[-1]} "
            f"and this query has no filter on it, so it scans every partition "
            f"(still priced and capped before it runs).{required}"]

def compile_metric(name, m, pack, dimension=None, time_range=None, dialect="sqlite"):
    """Compile one metric definition. Used for certified asks and for draft
    previews (the preview path passes the draft definition explicitly; nothing
    here can make a draft askable)."""
    agg, expr = m["measure"]["agg"], m["measure"]["expr"]
    if agg == "derived":
        raise ValueError(f"{name} is derived; the generic compiler does not compile derived "
                         f"metrics yet. Refused rather than approximated.")
    if agg not in AGG: raise ValueError(f"unsupported agg {agg}")
    base_table, td = _table_of(expr), m.get("time_dimension")
    # Resolve the grouping first, dialect-free: a grain, or a dimension column
    # plus the certified one-hop join that reaches it.
    dim_col = dim_table = join = None
    if dimension and dimension not in GRAINS:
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
    if dimension in GRAINS and not td:
        raise ValueError(f"{name} has no time_dimension to group by {dimension}")

    if dialect == "bigquery":
        aliases = {base_table: "t0"}
        if join: aliases[dim_table] = "t1"
        def column_sql(ref):
            table, _, col = str(ref).rpartition(".")
            if table not in aliases:
                raise ValueError(f"column {ref} is not on a table this query reads "
                                 f"({', '.join(sorted(aliases))}); refused rather than "
                                 f"inventing a join")
            return f"{aliases[table]}.{quote_bq_ident(col)}"
        conds = render_filters(m["measure"].get("filters"), dialect, column_sql=column_sql)
        if td:
            conds += _time(td, time_range, dialect, col_sql=column_sql(td),
                           col_type=m.get("time_dimension_type"))
        joins_sql = ""
        if join:
            lhs, rhs = [x.strip() for x in join["on"].split("=", 1)]
            joins_sql = (f" JOIN {quote_bq_ident(dim_table)} AS t1 "
                         f"ON {column_sql(lhs)} = {column_sql(rhs)}")
        group_expr = (grain_expr(dimension, td, dialect, col_sql=column_sql(td),
                                 col_type=m.get("time_dimension_type"))
                      if dimension in GRAINS else column_sql(dim_col) if dim_col else None)
        qexpr, from_sql, alias = column_sql(expr), f"{quote_bq_ident(base_table)} AS t0", quote_bq_ident(name)
    else:
        conds = render_filters(m["measure"].get("filters"), dialect)
        if td: conds += _time(td, time_range)
        joins_sql = ""
        if join:
            lhs, rhs = [x.strip() for x in join["on"].split("=", 1)]
            joins_sql = f" JOIN {quote_ident(dim_table)} ON {quote_ident(lhs)} = {quote_ident(rhs)}"
        group_expr = (grain_expr(dimension, td, dialect) if dimension in GRAINS
                      else quote_ident(dim_col) if dim_col else None)
        qexpr, from_sql, alias = quote_ident(expr), quote_ident(base_table), quote_ident(name)
    agg_sql = AGG[agg] % qexpr if "%s" in AGG[agg] else f"{AGG[agg]}({qexpr})"
    sel = (f"{group_expr} AS grp, " if group_expr else "") + f"{agg_sql} AS {alias}"
    sql = f"SELECT {sel} FROM {from_sql}{joins_sql}" + _where(conds)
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
