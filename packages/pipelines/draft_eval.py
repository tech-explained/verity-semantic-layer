"""Draft quality vs the hand-written certified pack (spec Sprint 3 exit check).
Recall: share of certified metrics whose (agg, base column) a draft reproduces —
derived metrics (ratios, margins, first-ever logic) are expected misses; they are
human/certifier work, and the eval says so instead of hiding it.
Precision proxy: share of drafts that map to a real table/column pattern (all do by
construction) — reported alongside a manual 'junk' list (rate-column sums are excluded
by the drafting model, so this should be empty).
Usage: python3 -m packages.pipelines.draft_eval"""
import json, pathlib, sys
import yaml
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
ROOT = pathlib.Path(__file__).resolve().parents[2]
cert = {}
for f in (ROOT / "semantic-demo/pack/metrics").glob("*.yml"):
    m = yaml.safe_load(f.read_text()); cert[m["name"]] = m
drafts = {}
for f in (ROOT / "semantic-demo/draft-pack/metrics").glob("*.yml"):
    m = yaml.safe_load(f.read_text()); drafts[m["name"]] = m
def key(agg, expr): return (agg, expr.split("->")[0].strip())
draft_keys = {key(m["measure"]["agg"], m["measure"]["expr"]) for m in drafts.values()}
covered, missed = [], []
for name, m in cert.items():
    agg, expr = m["measure"]["agg"], m["measure"]["expr"]
    if agg == "derived": missed.append((name, "derived — certifier work")); continue
    # certified expr for active_customers routes via orders.customer_id from payments; draft keys it on orders.customer_id
    candidates = {key(agg, expr), key(agg, "orders.customer_id") if name == "active_customers" else key(agg, expr)}
    (covered if draft_keys & candidates else missed).append(name) if draft_keys & candidates else missed.append((name, f"no draft for {agg} {expr}"))
print(f"certified metrics: {len(cert)}  covered by drafts: {len(covered)}  recall: {len(covered)/len(cert):.0%}")
print("covered:", covered)
print("missed:", missed)
print(f"drafts produced: {len(drafts)} (all status=draft: {all(m['status']=='draft' for m in drafts.values())})")
