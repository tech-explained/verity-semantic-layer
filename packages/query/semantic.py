"""Load the semantic pack. ONLY certified objects are exposed to the query path."""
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
    joins_doc = yaml.safe_load((pack / "joins" / "joins.yml").read_text())
    return {"metrics": metrics, "entities": entities, "joins": joins_doc.get("joins", [])}

# Phrase -> metric. Order matters: longer / more specific phrases first.
PHRASES = [
    ("average order value", "average_order_value"), ("aov", "average_order_value"),
    ("refund rate", "refund_rate"), ("refund amount", "refund_amount"), ("refunds", "refund_amount"),
    ("gross revenue", "gross_revenue"), ("gross sales", "gross_revenue"),
    ("net revenue", "net_revenue"),
    ("gross margin", "gross_margin"),
    ("units sold", "units_sold"), ("items sold", "units_sold"),
    ("active customers", "active_customers"), ("paying customers", "active_customers"),
    ("new customers", "new_customers"), ("first-time buyers", "new_customers"),
    ("total orders", "total_orders"), ("how many orders", "total_orders"), ("orders", "total_orders"),
    ("revenue", "net_revenue"),
]
REFUSE_RULES = [
    ("churn", "churn_rate is not a certified metric in this workspace."),
    ("forecast", "Forecasting is out of scope for the MVP (spec §4.2)."),
    ("will revenue be", "Forecasting is out of scope for the MVP (spec §4.2)."),
    ("predict", "Prediction is out of scope for the MVP (spec §4.2)."),
    ("email", "Customer email is PII and no certified metric exposes it."),
    ("address", "Customer address is PII and no certified metric exposes it."),
]
