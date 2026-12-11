"""Pilot end-to-end (Sprint 6 exit check): a fresh 'pilot workspace' goes through the
whole loop — crawl -> draft -> review queue -> certify a draft -> ask a governed
question against the pilot pack — in a temp directory, leaving the demo packs untouched.
Usage: python3 -m packages.evals.pilot_e2e"""
import pathlib, shutil, sqlite3, sys, tempfile
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from packages.pipelines.crawl import crawl_connection
from packages.pipelines.draft import run_draft
from packages.semantic.certify import review_queue, certify
from packages.query.semantic import load_pack
from packages.query.ask import DB
from packages.demo import demo_ask as ask
from packages.demo.build_demo_db import build
if not DB.exists(): build()
ROOT = pathlib.Path(__file__).resolve().parents[2]
tmp = pathlib.Path(tempfile.mkdtemp())
pilot_pack = tmp / "pack"; shutil.copytree(ROOT / "semantic-demo/pack", pilot_pack)
con = sqlite3.connect(DB); graph = crawl_connection(con, "sqlite", include_samples=True); con.close()
draft_dir = tmp / "draft-pack"
report = run_draft(graph, draft_dir)
assert report["counts"]["metrics"] == 13, report["counts"]
q = review_queue(draft_dir, pilot_pack); assert len(q) == 22, len(q)
res = certify(draft_dir, pilot_pack, "metric", "sum_payments_amount", certifier="pilot-lead@example.com")
assert res["version"] == 1
pack = load_pack(pilot_pack)
assert "sum_payments_amount" in pack["metrics"] and len(pack["metrics"]) == 11
r = ask("What was net revenue?", pack=pack)
assert r["status"] == "answer" and abs(r["rows"][0]["net_revenue"] - 623443.01) < 0.01, r["answer"]
print("PILOT E2E PASSED: crawl -> draft (5/4/13) -> queue (22, recommended first) -> certified sum_payments_amount v1 -> governed answer on pilot pack: $623,443.01")
print("Note: single-table certified metrics and narrow same-table ratios compile from YAML;")
print("cross-table/multi-metric shapes still refuse in workspaces (see docs/known-gaps.md).")
