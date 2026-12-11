"""Certification flow tests on COPIES of the packs. Run: python3 -m packages.semantic.test_certify"""
import pathlib, shutil, sys, tempfile
import yaml
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from packages.semantic.certify import review_queue, edit_draft, certify, reject
from packages.query.semantic import load_pack
ROOT = pathlib.Path(__file__).resolve().parents[2]
tmp = pathlib.Path(tempfile.mkdtemp())
draft, cert = tmp / "draft-pack", tmp / "pack"
shutil.copytree(ROOT / "semantic-demo/draft-pack", draft); shutil.copytree(ROOT / "semantic-demo/pack", cert)
q = review_queue(draft, cert)
from packages.pipelines.roles import TIER_ORDER
assert q and q == sorted(q, key=lambda x: (TIER_ORDER[x["tier"]], -x["confidence"], x["kind"], x["name"])), q
n0 = len(q)
# edit a draft metric's label + synonyms, then certify it
edit_draft(draft, "metric", "distinct_orders_customers", {"label": "Active Customers (draft-certified)", "synonyms": ["active customers"]}, editor="da")
# certification must BLOCK: this draft's expr is orders.customer_id while its time_dimension is orders.created_at? no —
# the draft has no dimensions_allowed entries and a resolvable time dimension, so it certifies.
res = certify(draft, cert, "metric", "distinct_orders_customers", certifier="da@example.com")
assert res["version"] == 1 and res["object"]["status"] == "certified" and res["object"]["certified_by"] == "da@example.com"
pack = load_pack(cert); assert "distinct_orders_customers" in pack["metrics"] and len(pack["metrics"]) == 11
# re-certify bumps version and archives v1
res2 = certify(draft, cert, "metric", "distinct_orders_customers", certifier="da@example.com")
assert res2["version"] == 2 and (cert / "history/metrics/distinct_orders_customers/v1.yml").exists()
# reject removes from queue, keeps the file with a reason
reject(draft, cert, "metric", "count_products", reviewer="da", reason="not a business metric")
q2 = review_queue(draft, cert); assert all(x["name"] != "count_products" for x in q2) and len(q2) == n0 - 2  # certified one also left the queue
rej = yaml.safe_load((draft / "metrics/count_products.yml").read_text()); assert rej["status"] == "rejected"
# audit trail written
log = (cert / "review_log.jsonl").read_text(); assert "certify" in log and "reject" in log
print("CERTIFY FLOW TESTS PASSED: queue", n0, "->", len(q2), "| certified v1 then v2 with archive | reject kept with reason")
