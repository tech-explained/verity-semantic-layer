"""Load a semantic pack. ONLY certified objects are exposed to the query path.

Sprint 8: this module knows nothing about any particular warehouse. Phrases that
mean a metric (synonyms), phrases a certifier recorded as ambiguous
(ambiguous_phrases), value formats, fan-out dimensions, and PII columns all live
in the pack's YAML — the query path reads them, it does not hard-code them.
"""
import pathlib, yaml
PACK = pathlib.Path(__file__).resolve().parents[2] / "semantic-demo" / "pack"

def load_pack(pack_dir=None):
    pack = pathlib.Path(pack_dir) if pack_dir else PACK
    metrics, entities = {}, {}
    for f in sorted((pack / "metrics").glob("*.yml")):
        m = yaml.safe_load(f.read_text())
        if m.get("status") == "certified":
            metrics[m["name"]] = m
    for f in sorted((pack / "entities").glob("*.yml")):
        e = yaml.safe_load(f.read_text())
        if e.get("status") == "certified":
            entities[e["name"]] = e
    joins_doc = yaml.safe_load((pack / "joins" / "joins.yml").read_text()) or {}
    for e in joins_doc.get("entities_extra", []) or []:
        if e.get("status") == "certified" and e["name"] not in entities:
            entities[e["name"]] = e
    joins = [j for j in joins_doc.get("joins", []) or []
             if j.get("status", "certified") == "certified"]
    return {"metrics": metrics, "entities": entities, "joins": joins, "pack_dir": str(pack)}
