"""One-way generator: certified YAML metrics -> Cube schema JS. Generated files are
build artifacts, never hand-edit. Usage: generate_cube.py <pack_dir> <out_dir>"""
import sys, pathlib, yaml, json
pack, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
metrics = [yaml.safe_load(f.read_text()) for f in sorted((pack/"metrics").glob("*.yml"))]
measures = {m["name"]: {"sql": m["measure"]["expr"], "type": "sum" if m["measure"]["agg"]=="sum" else "count", "description": m["description"]} for m in metrics if m["measure"]["agg"] != "derived"}
js = "// GENERATED from semantic YAML — do not edit\n" + "cube('Payments', { measures: " + json.dumps(measures, indent=2) + " });\n"
(out/"payments.js").write_text(js)
print(f"generated {out/'payments.js'} with {len(measures)} non-derived measures; derived metrics ({[m['name'] for m in metrics if m['measure']['agg']=='derived']}) compile in the query layer")
