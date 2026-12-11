"""Deterministic plan validation (spec §7.3 step 3). Runs AFTER planning, BEFORE
compile. A plan that fails here is refused with a reason — never repaired by
guessing. Sprint 8: every rule reads the certified pack (dimensions_allowed,
fanout_dimensions recorded by the certifier, time_dimension); no warehouse is
known to this file."""
from .semantic import load_pack
from .plan import GRAINS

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
            if d in GRAINS:
                if not m.get("time_dimension"):
                    errors.append(f"{name} has no certified time dimension to group by {d}")
                continue
            if d in (m.get("fanout_dimensions") or []):
                errors.append(f"fan-out risk: {name} by {d} would double-count across a "
                              f"one-to-many join. Refused by the governance rule recorded "
                              f"on the certified definition.")
            elif d not in (m.get("dimensions_allowed") or []):
                errors.append(f"{d} is not an allowed dimension for {name}")
            elif d.rsplit(".", 1)[0] not in pack["entities"]:
                errors.append(f"dimension entity for {d} is not certified")
    return errors
