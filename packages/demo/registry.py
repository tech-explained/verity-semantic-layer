"""Demo-pack registry compiler — DELIBERATELY demo-specific, and quarantined here.

Sprint 8 moved this out of packages/query/: the product query path knows no
warehouse, and CI greps it for demo identifiers. The demo pack's rich shapes
(derived AOV/refund-rate, item-grain margin, first-order customers, multi-metric
questions) are exactly what the generic compiler still refuses, so the demo wires
this in through ask(extra_compiler=...). A real workspace never gets it: its
metrics compile from certified YAML or refuse. That asymmetry is a known gap
(docs/known-gaps.md), not a hidden demo trick.
"""
from packages.query.compile import _where, _time, grain_expr
from packages.query.plan import GRAINS

def _group_expr(dim, time_col, dialect="sqlite"):
    if dim in GRAINS:
        return grain_expr(dim, time_col, dialect)
    return {"customer.region": "c.region", "customer.segment": "c.segment",
            "product.category": "pr.category"}[dim]

EXPAND = {"refund_rate": ["refund_amount", "gross_revenue"], "average_order_value": ["net_revenue", "total_orders"]}
REGISTRY = {"net_revenue", "gross_revenue", "refund_amount", "refund_rate", "total_orders",
            "average_order_value", "units_sold", "active_customers", "gross_margin", "new_customers"}

def compile_plan(p, dialect="sqlite"):
    F, T = ("FALSE", "TRUE") if dialect == "postgres" else ("0", "1")
    PAY = {"net_revenue": ["p.status='succeeded'", f"p.refunded={F}"],
           "gross_revenue": ["p.status='succeeded'"],
           "refund_amount": ["p.status='succeeded'", f"p.refunded={T}"]}
    metrics = list(p.metrics)
    for m in list(metrics):
        if m in EXPAND:
            for base in EXPAND[m]:
                if base not in metrics: metrics.append(base)
    group = p.dimensions[0] if p.dimensions else None

    if set(metrics) == {"gross_margin"}:
        g = _group_expr(group, "o.ordered_at", dialect) if group else None
        sel = (f"{g} AS grp, " if g else "") + "SUM(oi.quantity * (oi.unit_price - pr.unit_cost)) AS gross_margin"
        conds = ["o.status='completed'", f"EXISTS (SELECT 1 FROM payments p WHERE p.order_id=o.id AND p.status='succeeded' AND p.refunded={F})"] + _time("o.ordered_at", p.time_range)
        cust_join = " JOIN customers c ON o.customer_id=c.id" if group in ("customer.region", "customer.segment") else ""
        sql = f"SELECT {sel} FROM order_items oi JOIN orders o ON oi.order_id=o.id JOIN products pr ON oi.product_id=pr.id{cust_join}" + _where(conds)
        if g: sql += " GROUP BY grp ORDER BY grp"
        return sql, ["gross_margin"]

    if "average_order_value" in p.metrics:
        def sub(kind, gexpr):
            if kind == "rev":
                conds = ["p.status='succeeded'", f"p.refunded={F}"] + _time("p.paid_at", p.time_range)
                base, agg = "FROM payments p JOIN orders o ON p.order_id=o.id", "SUM(p.amount) AS v"
            else:
                conds = ["o.status='completed'"] + _time("o.ordered_at", p.time_range)
                base, agg = "FROM orders o", "COUNT(o.id) AS v"
            join_c = " JOIN customers c ON o.customer_id=c.id" if group in ("customer.region", "customer.segment") else ""
            if gexpr: return f"SELECT {gexpr} AS grp, {agg} {base}{join_c}" + _where(conds) + " GROUP BY grp"
            return f"SELECT {agg} {base}{join_c}" + _where(conds)
        if group:
            sql = f"SELECT r.grp AS grp, r.v / NULLIF(o.v,0) AS average_order_value FROM ({sub('rev', _group_expr(group, 'p.paid_at', dialect))}) r JOIN ({sub('ord', _group_expr(group, 'o.ordered_at', dialect))}) o ON r.grp=o.grp ORDER BY grp"
        else:
            sql = f"SELECT ({sub('rev', None)}) / NULLIF(({sub('ord', None)}),0) AS average_order_value"
        return sql, ["average_order_value"]

    if all(m in PAY or m in ("active_customers", "refund_rate") for m in metrics):
        selects, out_metrics = [], []
        for m in p.metrics:
            if m == "refund_rate":
                selects.append(f"SUM(CASE WHEN p.status='succeeded' AND p.refunded={T} THEN p.amount END) / NULLIF(SUM(CASE WHEN p.status='succeeded' THEN p.amount END),0) AS refund_rate"); out_metrics.append(m)
            elif m == "active_customers":
                selects.append(f"COUNT(DISTINCT CASE WHEN p.status='succeeded' AND p.refunded={F} THEN o.customer_id END) AS active_customers"); out_metrics.append(m)
            elif m in PAY:
                selects.append(f"SUM(CASE WHEN {' AND '.join(PAY[m])} THEN p.amount END) AS {m}"); out_metrics.append(m)
        joins = "FROM payments p JOIN orders o ON p.order_id=o.id"
        if group in ("customer.region", "customer.segment"): joins += " JOIN customers c ON o.customer_id=c.id"
        g = _group_expr(group, "p.paid_at", dialect) if group else None
        sel = (f"{g} AS grp, " if g else "") + ", ".join(selects)
        sql = f"SELECT {sel} {joins}" + _where(_time("p.paid_at", p.time_range))
        if g: sql += " GROUP BY grp ORDER BY grp"
        return sql, out_metrics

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
        g = _group_expr(group, "o.ordered_at", dialect) if group else None
        sel = (f"{g} AS grp, " if g else "") + ", ".join(selects)
        sql = f"SELECT {sel} {joins}" + _where(conds)
        if g: sql += " GROUP BY grp ORDER BY grp"
        return sql, out

    raise ValueError(f"Unsupported metric combination for registry compiler: {p.metrics}")


def demo_compiler(p, pack, dialect="sqlite"):
    """extra_compiler hook: compile only when every metric is a demo registry
    metric; otherwise return None and let the generic compiler decide."""
    if p.metrics and all(m in REGISTRY for m in p.metrics):
        return compile_plan(p, dialect=dialect)
    return None
