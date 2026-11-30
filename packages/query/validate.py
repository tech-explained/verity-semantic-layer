"""Deterministic plan validation (spec §7.3 step 3). Runs AFTER planning, BEFORE compile.
A plan that fails here is refused with a reason — never repaired by guessing."""
from .semantic import load_pack

FANOUT = {  # grouping a payments-amount metric by category would multiply amounts across order items
    ("net_revenue", "product.category"), ("gross_revenue", "product.category"),
    ("refund_amount", "product.category"), ("active_customers", "product.category"),
}

def validate(p, pack=None):
    pack = pack or load_pack()
    errors = []
    if len(p.metrics) > 3:
        errors.append(f"cost guard: {len(p.metrics)} metrics in one question exceeds the pilot cap of 3 — split the question")
    for name in p.metrics:
        m = pack["metrics"].get(name)
        if not m:
            errors.append(f"{name} is not certified"); continue
        for d in p.dimensions:
            if d == "month": continue
            if d not in m.get("dimensions_allowed", []):
                errors.append(f"{d} is not an allowed dimension for {name}")
            if (name, d) in FANOUT:
                errors.append(f"fan-out risk: {name} by {d} would double-count (payments join order_items). Refused by governance rule.")
    families = set()
    for name in p.metrics:
        families.add("derived" if pack["metrics"][name]["measure"]["agg"] == "derived" else name)
    return errors
