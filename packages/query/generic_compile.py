"""Generic compiler: builds SQL for ONE certified metric directly from its YAML —
agg + expr + filters + time_dimension — plus an optional grouping by a time grain
(day/week/month/quarter/year) or by a dimension reachable through ONE certified
join. This is what makes a freshly certified draft answerable with no code change,
on a warehouse Verity has never seen.

Sprint 8: schema-qualified tables, structured filters, quoted identifiers, and
dimension columns taken from the certified entity (not guessed from entity names).
Multi-metric questions and multi-hop dimensions still refuse, honestly.

Sprint 10: derived narrow v1 — the ratio of two certified metrics on the same
base table, conditional aggregation when filters differ, SAFE_DIVIDE on
BigQuery and NULLIF elsewhere, stale-parent refusal, stricter-parent joins.
Cross-table and derived-of-derived refuse in plain words. Filters come from certified YAML only — never from the question.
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

def _compile_single(name, m, pack, dimension=None, time_range=None, dialect="sqlite"):
    """Compile one metric definition. Used for certified asks and for draft
    previews (the preview path passes the draft definition explicitly; nothing
    here can make a draft askable)."""
    agg, expr = m["measure"]["agg"], m["measure"]["expr"]
    if agg == "derived":
        raise ValueError(f"{name} is derived; compile it through compile_metric, "
                         f"which binds certified parents. Refused rather than approximated.")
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

# ------------------------------------------------------------ derived v1
DENOMINATOR_COL = "__verity_denominator"


def _resolve_grouping(name, pack, base_table, td, dimension):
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
    return dim_col, dim_table, join


def _compile_ratio(name, m, pack, dimension=None, time_range=None, dialect="sqlite"):
    """Ratio of two certified same-table metrics (Sprint 10 narrow v1).

    Filters may differ, so each parent becomes conditional aggregation
    over ONE scan of the shared base table (conversion = completed / all
    is COUNT(CASE WHEN status='completed' THEN id END) / COUNT(id)) — never
    two subqueries that could see different joins, and never a WHERE that
    would silently apply one parent's filter to the other. The parents are
    re-checked here, not trusted from the ratio's YAML: dimensions are
    recomputed as the intersection, fan-out as the union, versions must
    match the certified pack exactly or the ratio is stale and refuses.
    Zero denominator is NULL (SAFE_DIVIDE / NULLIF), and the denominator
    rides along in an internal column so the answer can say *why* a group
    is null instead of showing a bare blank."""
    from packages.semantic.derived import LIMIT, check_parents, stale_reason
    d = m.get("derived") or {}
    if d.get("kind") != "ratio":
        raise ValueError(f"{name} is derived without a structured ratio "
                         f"definition. {LIMIT}")
    certified = pack["metrics"]          # certified only, by construction
    stale = stale_reason(m, certified)
    if stale:
        raise ValueError(f"{name}: {stale}")
    num, den = check_parents(d["numerator"]["name"], d["denominator"]["name"],
                             certified)
    base_table, td = _table_of(num["measure"]["expr"]), num.get("time_dimension")
    if dimension and dimension not in GRAINS:
        allowed = set(num.get("dimensions_allowed") or []) & \
            set(den.get("dimensions_allowed") or [])
        fanout = set(num.get("fanout_dimensions") or []) | \
            set(den.get("fanout_dimensions") or [])
        if dimension in fanout:
            raise ValueError(
                f"fan-out risk: {dimension} is blocked by at least one parent "
                f"of {name} ({num['name']}, {den['name']}) — a join either "
                "parent blocks, blocks the ratio. Refused")
        if dimension not in allowed:
            raise ValueError(
                f"{dimension} is not allowed by BOTH parents of {name} "
                f"(intersection: {', '.join(sorted(allowed)) or 'none'}). "
                "Refused rather than widening a certified definition")
    dim_col, dim_table, join = _resolve_grouping(name, pack, base_table, td, dimension)
    tables_read = {base_table} | ({dim_table} if dim_table else set())
    for parent in (num, den):
        for f in parent["measure"].get("filters") or []:
            if isinstance(f, dict) and _table_of(f.get("column", "")) not in tables_read:
                raise ValueError(
                    f"{parent['name']} filters on {f.get('column')}, which is "
                    f"not on a table this ratio reads ({', '.join(sorted(tables_read))}); "
                    "refused rather than inventing a join")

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
        conds = _time(td, time_range, dialect, col_sql=column_sql(td),
                      col_type=m.get("time_dimension_type") or num.get("time_dimension_type")) if td else []
        joins_sql = ""
        if join:
            lhs, rhs = [x.strip() for x in join["on"].split("=", 1)]
            joins_sql = (f" JOIN {quote_bq_ident(dim_table)} AS t1 "
                         f"ON {column_sql(lhs)} = {column_sql(rhs)}")
        group_expr = (grain_expr(dimension, td, dialect, col_sql=column_sql(td),
                                 col_type=m.get("time_dimension_type") or num.get("time_dimension_type"))
                      if dimension in GRAINS else column_sql(dim_col) if dim_col else None)
        from_sql, alias = f"{quote_bq_ident(base_table)} AS t0", quote_bq_ident(name)
        den_alias, col_fn = quote_bq_ident(DENOMINATOR_COL), column_sql
    else:
        conds = _time(td, time_range) if td else []
        joins_sql = ""
        if join:
            lhs, rhs = [x.strip() for x in join["on"].split("=", 1)]
            joins_sql = f" JOIN {quote_ident(dim_table)} ON {quote_ident(lhs)} = {quote_ident(rhs)}"
        group_expr = (grain_expr(dimension, td, dialect) if dimension in GRAINS
                      else quote_ident(dim_col) if dim_col else None)
        from_sql, alias = quote_ident(base_table), quote_ident(name)
        den_alias, col_fn = quote_ident(DENOMINATOR_COL), None

    def fragment(parent):
        agg, expr = parent["measure"]["agg"], parent["measure"]["expr"]
        if agg not in AGG:
            raise ValueError(f"unsupported agg {agg} on parent {parent['name']}")
        qexpr = col_fn(expr) if col_fn else quote_ident(expr)
        filters = render_filters(parent["measure"].get("filters"), dialect,
                                 column_sql=col_fn)
        inner = (f"CASE WHEN {' AND '.join(f'({c})' for c in filters)} "
                 f"THEN {qexpr} END" if filters else qexpr)
        return AGG[agg] % inner if "%s" in AGG[agg] else f"{AGG[agg]}({inner})"

    num_sql, den_sql = fragment(num), fragment(den)
    if dialect == "bigquery":
        ratio = f"SAFE_DIVIDE({num_sql}, {den_sql})"
    else:
        # CAST first: count/count is integer division in both Postgres and
        # SQLite, and 1/3 answering 0 is exactly the wrong answer this
        # product exists to prevent.
        cast = "NUMERIC" if dialect == "postgres" else "REAL"
        ratio = f"CAST({num_sql} AS {cast}) / NULLIF({den_sql}, 0)"
    sel = (f"{group_expr} AS grp, " if group_expr else "") + \
        f"{ratio} AS {alias}, {den_sql} AS {den_alias}"
    sql = f"SELECT {sel} FROM {from_sql}{joins_sql}" + _where(conds)
    if group_expr: sql += " GROUP BY grp ORDER BY grp"
    meta = {"derived": True, "fragments": {"numerator": num_sql,
                                           "denominator": den_sql},
            "parents": {"numerator": num["name"], "denominator": den["name"]},
            "base_table": base_table}
    return sql, meta


def compile_metric_detailed(name, m, pack, dimension=None, time_range=None,
                            dialect="sqlite"):
    """(sql, meta) — meta carries ratio lineage fragments for derived
    metrics, None for ordinary ones."""
    if (m.get("measure") or {}).get("agg") == "derived":
        return _compile_ratio(name, m, pack, dimension, time_range, dialect)
    return _compile_single(name, m, pack, dimension, time_range, dialect), None


def extract_ratio_notes(rows, name):
    """Strip the internal denominator column and turn nulls into reasons.

    A null ratio with a zero/empty denominator is a fact about the data
    ("no denominator rows in this group"), never a 0 and never an error
    page. Returns (rows, notes)."""
    notes = []
    for r in rows:
        if DENOMINATOR_COL not in r:
            continue
        den = r.pop(DENOMINATOR_COL)
        if r.get(name) is None:
            where = f" for {r['grp']}" if r.get("grp") is not None else ""
            if den is None or den == 0:
                notes.append(f"{name} is null{where}: zero denominator "
                             f"({den if den is not None else 'no denominator rows'}) "
                             "— shown as null with its reason, never as 0")
            else:
                notes.append(f"{name} is null{where}: the numerator had no "
                             f"matching rows (denominator {den})")
    return rows, notes

def compile_metric(name, m, pack, dimension=None, time_range=None, dialect="sqlite"):
    """Compile one metric definition — ordinary or narrow-v1 ratio. Used for
    certified asks and for draft previews (the preview path passes the draft
    definition explicitly; a ratio preview still binds CERTIFIED parents
    from the pack, so nothing here can make a draft askable)."""
    return compile_metric_detailed(name, m, pack, dimension, time_range, dialect)[0]

def compile_generic(p, pack, dialect="sqlite"):
    if len(p.metrics) != 1:
        raise ValueError(
            "multi-metric questions are not compiled: Verity answers one "
            "certified metric at a time, and a ratio must be certified as "
            "its own derived metric first (two certified metrics, same base "
            "table) — it is never invented at question time. Split the "
            "question, or certify the ratio")
    name = p.metrics[0]
    sql = compile_metric(name, pack["metrics"][name], pack,
                         dimension=p.dimensions[0] if p.dimensions else None,
                         time_range=p.time_range, dialect=dialect)
    return sql, [name]
