"""Draft pipeline tests. Run: python3 -m packages.pipelines.test_draft"""
import json, pathlib, sqlite3, sys
import yaml
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from packages.pipelines.crawl import crawl_connection
from packages.pipelines.draft import run_draft
from packages.pipelines.llm import LLMClient
from packages.query.ask import DB
from packages.demo.build_demo_db import build
from packages.query.semantic import load_pack
if not DB.exists(): build()
con = sqlite3.connect(DB); graph = crawl_connection(con, "sqlite", include_samples=True); con.close()
out = pathlib.Path(__file__).resolve().parents[2] / "semantic-demo" / "draft-pack"
report = run_draft(graph, out)
assert report["counts"] == {"entities": 5, "joins": 4, "metrics": 13}  # Sprint 10: +2 avg, +2 demoted rate sums kept, +1 ratio proposal, report["counts"]
assert all(j["confidence"] >= 0.9 for j in [yaml.safe_load((out/"joins/joins.yml").read_text())["joins"]][0]), "FK joins must be high confidence"
queue = report["review_queue_recommended_first"]
from packages.pipelines.roles import TIER_ORDER
assert queue == sorted(queue, key=lambda x: (TIER_ORDER[x["tier"]], -x["confidence"], x["kind"], x["name"])), "review queue must be recommended-first (Sprint 10), confidence-ranked inside tiers"
assert queue[0]["tier"] == "recommended" and queue[-1]["tier"] == "probably_not"
for f in (out / "metrics").glob("*.yml"):
    m = yaml.safe_load(f.read_text()); assert m["status"] == "draft" and m["confidence"] and m["evidence"], f
# governance: drafts must NOT leak into the queryable pack
pack = load_pack(); assert len(pack["metrics"]) == 10 and all(m["status"] == "certified" for m in pack["metrics"].values())
# LLM enrichment via fake transport: relabels, never touches formulas
class FakeTransport:
    def __call__(self, url, headers, payload):
        return {"choices": [{"message": {"content": json.dumps({"metrics": [{"name": "sum_payments_amount", "label": "Total Payments", "synonyms": ["payments total"], "description": "Sum of all payment amounts."}]})}}]}
client = LLMClient("openai", "test-key", transport=FakeTransport())
report2 = run_draft(graph, out, llm_client=client)
m = yaml.safe_load((out / "metrics/sum_payments_amount.yml").read_text())
assert m["label"] == "Total Payments" and m["measure"]["expr"] == "payments.amount", m
print("DRAFT PIPELINE TESTS PASSED:", report["counts"], "avg confidence", report["avg_confidence"])
