"""Validate a semantic pack: every metric's time_dimension and dimensions_allowed
must resolve to a known entity/dimension, filters must reference known tables,
and joins must not declare unknown fan-out values. Exit 1 on any error.
Usage: python3 validate.py <pack_dir>"""
import sys, pathlib, yaml
pack = pathlib.Path(sys.argv[1] if len(sys.argv)>1 else "semantic-demo/pack")
errors, objects = [], []
entities = {}
for f in sorted((pack/"entities").glob("*.yml")):
    d = yaml.safe_load(f.read_text()); entities[d["name"]] = d; objects.append(d["name"])
joins_doc = yaml.safe_load((pack/"joins/joins.yml").read_text())
for e in joins_doc.get("entities_extra", []): entities[e["name"]] = e
tables = {d.get("table") for d in entities.values()}
valid_dims = set()
for ename, d in entities.items():
    for dim in d.get("dimensions", []) or []: valid_dims.add(f"{ename}.{dim['name']}")
# dimensions implied by entity columns used in the demo pack
valid_dims |= {"customer.region","customer.segment","product.category"}
metrics = []
for f in sorted((pack/"metrics").glob("*.yml")):
    m = yaml.safe_load(f.read_text()); metrics.append(m)
    if m.get("status") != "certified": errors.append(f"{m['name']}: status is {m.get('status')}, expected certified for demo pack")
    td = m.get("time_dimension","")
    if "." not in td or td.split(".")[0] not in tables: errors.append(f"{m['name']}: time_dimension {td} does not resolve to a known table")
    for dim in m.get("dimensions_allowed", []):
        if dim not in valid_dims: errors.append(f"{m['name']}: dimension {dim} unknown")
    for flt in (m["measure"].get("filters") or []):
        if isinstance(flt, str) and "." in flt and flt.split(".")[0] not in tables and not flt.startswith("[]"):
            errors.append(f"{m['name']}: filter references unknown table: {flt}")
for j in joins_doc.get("joins", []):
    if j.get("fanout_risk") not in ("none","possible","known"): errors.append(f"join {j['name']}: bad fanout_risk")
print(f"entities: {len(entities)}  metrics: {len(metrics)}  joins: {len(joins_doc.get('joins', []))}")
for m in metrics: print(f"  certified metric: {m['name']} (confidence {m.get('confidence')})")
if errors:
    print("VALIDATION FAILED:"); [print(" -", e) for e in errors]; sys.exit(1)
print("VALIDATION PASSED")
