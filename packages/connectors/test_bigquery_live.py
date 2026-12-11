"""Live BigQuery smoke — SKIPPED unless a human points it at their own project.

This is the only file that talks to real GCP, and it does nothing by default:
no env, no auth attempt, no network. It never logs in, never reads a
credential, and every query it can run goes through the same priced/capped
executor as the product.

    VERITY_BQ_BILLING_PROJECT=my-proj VERITY_BQ_DATASET=some_dataset \
      python3 -m packages.connectors.test_bigquery_live

That alone is free: API metadata + dry-run crawl preview, printed with the
price. To actually crawl (still capped, still inside what you approve):

    VERITY_BQ_LIVE_APPROVE_BYTES=500000000 ...   # must cover total_reserved_bytes

Optional: VERITY_BQ_DATA_PROJECT (default: the billing project; set it to
query public data in place), VERITY_BQ_LOCATION (default US),
VERITY_BQ_PER_QUERY_CAP_BYTES, VERITY_BQ_CRAWL_BUDGET_BYTES.
Auth is Application Default Credentials, set up by the project owner
(`gcloud auth application-default login`). Personal project, public or own
data only — no employer infrastructure, ever, without written clearance.
"""
import json, os, pathlib, sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

billing = os.environ.get("VERITY_BQ_BILLING_PROJECT")
dataset = os.environ.get("VERITY_BQ_DATASET")
if not billing or not dataset:
    print("BIGQUERY LIVE SMOKE SKIPPED: set VERITY_BQ_BILLING_PROJECT and "
          "VERITY_BQ_DATASET (your own project, ADC set up by you) to run it. "
          "No auth was attempted.")
    raise SystemExit(0)

from packages.connectors import bigquery as bq

def _int_env(name):
    v = os.environ.get(name)
    return int(v) if v else None

spec = {"type": "bigquery", "billing_project": billing,
        "data_project": os.environ.get("VERITY_BQ_DATA_PROJECT") or billing,
        "datasets": [d.strip() for d in dataset.split(",") if d.strip()],
        "location": os.environ.get("VERITY_BQ_LOCATION") or "US",
        "per_query_cap_bytes": _int_env("VERITY_BQ_PER_QUERY_CAP_BYTES"),
        "crawl_budget_bytes": _int_env("VERITY_BQ_CRAWL_BUDGET_BYTES")}
spec = {k: v for k, v in spec.items() if v is not None}

preview = bq.preview_connection(spec)
print(f"preview: {preview['table_count']} tables, {preview['profile_query_count']} profile "
      f"queries, up to {preview['total_reserved_bytes']:,} bytes "
      f"(~${preview['estimated_usd']} list price; {preview['pricing_basis']})")
for t in preview["tables"]:
    p = t["profile"]
    print(f"  {t['qualified_name']} [{t['kind']}] rows={t['row_count']} "
          f"profile={p['action']}/{p['basis']} est={p['estimated_bytes']} "
          f"{p['skip_reason'] or ''}")

approved = _int_env("VERITY_BQ_LIVE_APPROVE_BYTES")
if approved is None:
    print("dry runs only — nothing billed. Set VERITY_BQ_LIVE_APPROVE_BYTES to crawl "
          "inside that ceiling.")
    raise SystemExit(0)

try:
    graph = bq.crawl_bigquery(spec, approved_crawl_budget_bytes=approved)
except bq.CrawlBudgetError as e:
    print(f"REFUSED ({e.kind}): {e.detail}")
    raise SystemExit(1)
cost = graph["cost"]
print(f"crawled {len(graph['tables'])} tables; actual_bytes_billed="
      f"{cost['actual_bytes_billed']:,} across {cost['query_count']} capped queries "
      f"(~${cost['estimated_usd']} list price)")
assert cost["actual_bytes_billed"] <= approved, "the ceiling is a ceiling"
assert all(q["dry_run"] and q["max_bytes_billed"] for q in cost["queries"])
out = os.environ.get("VERITY_BQ_LIVE_GRAPH_OUT")
if out:
    pathlib.Path(out).write_text(json.dumps(graph, indent=2, default=str))
    print(f"schema graph written to {out}")
print("BIGQUERY LIVE SMOKE PASSED")
