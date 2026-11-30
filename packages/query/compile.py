"""Compiler (spec §7.3 step 4): QueryPlan -> SQL (SQLite dialect for the demo DB;
the same plan compiles to Postgres/Cube in production — the plan is the contract).
Derived metrics expand to their certified components. No LLM SQL anywhere in this file."""
import datetime

def _where(conds):
    return (" WHERE " + " AND ".join(conds)) if conds else ""

def _time(cond_col, tr):
    if not tr: return []
    return [f"{cond_col} >= '{tr['start']}'", f"{cond_col} < '{tr['end']}'"]

def _group_expr(dim, time_col):
    if dim == "month": return f"strftime('%Y-%m', {time_col})"
    return {"customer.region": "c.region", "customer.segment": "c.segment", "product.category": "pr.category"}[dim]

PAY = {"net_revenue": ("SUM(p.amount)", ["p.status='succeeded'", "p.refunded=0"]),
       "gross_revenue": ("SUM(p.amount)", ["p.status='succeeded'"]),
       "refund_amount": ("SUM(p.amount)", ["p.status='succeeded'", "p.refunded=1"])}
EXPAND = {"refund_rate": ["refund_amount", "gross_revenue"], "average_order_value": ["net_revenue", "total_orders"]}

def compile_plan(p):
    metrics = list(p.metrics)
    for m in list(metrics):
        if m in EXPAND:
            for base in EXPAND[m]:
                if base not in metrics: metrics.append(base)
    dims = p.dimensions
    group = dims[0] if dims else None

    # --- gross_margin: item-grain, EXISTS paid payment (no fan-out) ---
    if metrics == ["gross_margin"] or (set(metrics) == {"gross_margin"}):
        g = _group_expr(group, "o.ordered_at") if group else None
        sel = (f"{g} AS grp, " if g else "") + "SUM(oi.quantity * (oi.unit_price - pr.unit_cost)) AS gross_margin"
        conds = ["o.status='completed'", "EXISTS (SELECT 1 FROM payments p WHERE p.order_id=o.id AND p.status='succeeded' AND p.refunded=0)"] + _time("o.ordered_at", p.time_range)
        cust_join = " JOIN customers c ON o.customer_id=c.id" if group in ("customer.region", "customer.segment") else ""
        sql = f"SELECT {sel} FROM order_items oi JOIN orders o ON oi.order_id=o.id JOIN products pr ON oi.product_id=pr.id{cust_join}" + _where(conds)
        if g: sql += f" GROUP BY grp ORDER BY grp"
        return sql, ["gross_margin"]

    # --- average_order_value: grouped numerator/denominator subqueries joined on grp ---
    if "average_order_value" in p.metrics:
        def sub(kind, gexpr, tcol):
            if kind == "rev":
                conds = ["p.status='succeeded'", "p.refunded=0"] + _time("p.paid_at", p.time_range)
                base = "FROM payments p JOIN orders o ON p.order_id=o.id"
                agg = "SUM(p.amount) AS v"
            else:
                conds = ["o.status='completed'"] + _time("o.ordered_at", p.time_range)
                base = "FROM orders o"
                agg = "COUNT(o.id) AS v"
            join_c = " JOIN customers c ON o.customer_id=c.id" if group in ("customer.region", "customer.segment") else ""
            if gexpr: return f"SELECT {gexpr} AS grp, {agg} {base}{join_c}" + _where(conds) + " GROUP BY grp"
            return f"SELECT {agg} {base}{join_c}" + _where(conds)
        if group:
            g_rev = _group_expr(group, "p.paid_at"); g_ord = _group_expr(group, "o.ordered_at")
            sql = f"SELECT r.grp AS grp, r.v / NULLIF(o.v,0) AS average_order_value FROM ({sub('rev', g_rev, 'p.paid_at')}) r JOIN ({sub('ord', g_ord, 'o.ordered_at')}) o ON r.grp=o.grp ORDER BY grp"
        else:
            sql = f"SELECT ({sub('rev', None, 'p.paid_at')}) / NULLIF(({sub('ord', None, 'o.ordered_at')}),0) AS average_order_value"
        return sql, ["average_order_value"]

    # --- payments family ---
    if all(m in PAY or m in ("active_customers", "refund_rate") for m in metrics):
        aggs, conds_all = [], set()
        for m in metrics:
            if m in PAY:
                expr, conds = PAY[m]
                aggs.append(f"CASE WHEN {' AND '.join(conds)} THEN p.amount END")
                # per-metric CASE keeps one scan honest for mixed filters; sum each separately below
        selects, out_metrics = [], []
        for m in p.metrics:
            if m == "refund_rate":
                selects.append("SUM(CASE WHEN p.status='succeeded' AND p.refunded=1 THEN p.amount END) / NULLIF(SUM(CASE WHEN p.status='succeeded' THEN p.amount END),0) AS refund_rate"); out_metrics.append(m)
            elif m == "active_customers":
                selects.append("COUNT(DISTINCT CASE WHEN p.status='succeeded' AND p.refunded=0 THEN o.customer_id END) AS active_customers"); out_metrics.append(m)
            elif m in PAY:
                expr, conds = PAY[m]
                selects.append(f"SUM(CASE WHEN {' AND '.join(conds)} THEN p.amount END) AS {m}"); out_metrics.append(m)
        joins = "FROM payments p JOIN orders o ON p.order_id=o.id"
        if group in ("customer.region", "customer.segment"): joins += " JOIN customers c ON o.customer_id=c.id"
        g = _group_expr(group, "p.paid_at") if group else None
        sel = (f"{g} AS grp, " if g else "") + ", ".join(selects)
        sql = f"SELECT {sel} {joins}" + _where(_time("p.paid_at", p.time_range))
        if g: sql += " GROUP BY grp ORDER BY grp"
        return sql, out_metrics

    # --- orders family ---
    if all(m in ("total_orders", "units_sold", "new_customers") for m in metrics):
        selects, out = [], []
        for m in p.metrics:
            if m == "total_orders": selects.append("COUNT(DISTINCT o.id) AS total_orders")
            elif m == "units_sold": selects.append("SUM(oi.quantity) AS units_sold")
            elif m == "new_customers": selects.append("COUNT(DISTINCT CASE WHEN o.ordered_at = (SELECT MIN(o2.ordered_at) FROM orders o2 WHERE o2.customer_id=o.customer_id AND o2.status='completed') THEN o.customer_id END) AS new_customers")
            out.append(m)
        joins = "FROM orders o"
        if "units_sold" in p.metrics or group == "product.category": joins += " JOIN order_items oi ON oi.order_id=o.id JOIN products pr ON oi.product_id=pr.id"
        if group in ("customer.region", "customer.segment"): joins += " JOIN customers c ON o.customer_id=c.id"
        conds = ["o.status='completed'"] + _time("o.ordered_at", p.time_range)
        g = _group_expr(group, "o.ordered_at") if group else None
        sel = (f"{g} AS grp, " if g else "") + ", ".join(selects)
        sql = f"SELECT {sel} {joins}" + _where(conds)
        if g: sql += " GROUP BY grp ORDER BY grp"
        return sql, out

    raise ValueError(f"Unsupported metric combination for Sprint 1 compiler: {p.metrics}")
