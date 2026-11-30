"""CLI: python3 -m packages.pipelines.draft_cli --graph semantic-demo/schema_graph.json --out semantic-demo/draft-pack"""
import argparse, json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from packages.pipelines.draft import run_draft
from packages.pipelines.llm import get_client
ap = argparse.ArgumentParser(); ap.add_argument("--graph", required=True); ap.add_argument("--out", required=True)
a = ap.parse_args()
graph = json.loads(pathlib.Path(a.graph).read_text())
client = get_client()
report = run_draft(graph, a.out, llm_client=client)
print(json.dumps(report["counts"], indent=2)); print("avg confidence:", report["avg_confidence"])
print("review queue (lowest first):", [(x["kind"], x["name"], x["confidence"]) for x in report["review_queue_lowest_confidence_first"][:5]], "...")
for line in report["log"]: print(" -", line)
