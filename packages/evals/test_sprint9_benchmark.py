"""Sprint 9 benchmark RUNNER tests — offline, fake API/executor/client.

No GCP, no API server, no google library, nothing billed. What is proven here
is the runner's own honesty machinery: the frozen file validates, amendments
can only respell, tolerances/key sets/wrong-reason refusals score as
preregistered, an uncapped or over-budget query aborts the run, the mutation
protocol re-runs exactly one pair, the tiny cap needs job-history evidence,
and draft judgments must cover every drafted metric exactly once.

What is NOT proven: anything live. The first live run is where API-shape and
BigQuery surprises should surface (smoke first, then --preview-only).
Run: python3 -m packages.evals.test_sprint9_benchmark
"""
import copy, json, os, pathlib, sys, tempfile
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.pop("VERITY_BQ_BILLING_PROJECT", None)

from packages.evals import sprint9_benchmark as b

checks = 0
def ok(cond, msg):
    global checks
    assert cond, msg
    checks += 1

def raises(fn, kind=Exception):
    try:
        fn()
    except kind as e:
        return e
    raise AssertionError(f"{fn} did not raise {kind}")

SPEC = b.load_spec()
CASES = {c["q"]: c for c in SPEC["thelook"]["cases"]}

def cost(billed=10_000_000, status="executed", sql="SELECT 1", cap=b.PER_QUERY_CAP,
         estimate=9_000_000, purpose="answer query"):
    q = {"purpose": purpose, "status": status, "sql": sql, "dry_run": True,
         "estimated_bytes": estimate, "estimate_unknown": False,
         "max_bytes_billed": cap, "per_query_cap_bytes": cap,
         "actual_bytes_billed": billed if status == "executed" else None,
         "actual_bytes_processed": billed if status == "executed" else None,
         "cache_hit": False, "job_id": "job-fake" if status == "executed" else None}
    return {"query_count": 1, "actual_bytes_billed": q["actual_bytes_billed"],
            "estimated_bytes": estimate, "estimated_usd": 0.000057, "queries": [q]}

def answer(rows, sql="SELECT SUM(x)", with_cost=True):
    return {"status": "answer", "answer": "ok", "sql": sql, "rows": rows,
            "cost": cost(sql=sql) if with_cost else None, "warnings": []}

# ---------------------------------------------------------------- --check
problems, _ = b.check_spec(SPEC)
ok(not problems, f"frozen benchmark validates offline: {problems}")
ok(b.main(["--check"]) == 0, "--check exits 0 without env, API, or GCP")
for mutate, why in [
        (lambda s: s["thelook"]["cases"][0].update(
            sql=s["thelook"]["cases"][0]["sql"] + " LIMIT 5"), "LIMIT in expected SQL"),
        (lambda s: s["thelook"]["cases"][0].update(
            sql="SELECT COUNT(*) FROM `bigquery-public-data.other.secret`"), "unallowlisted table"),
        (lambda s: s["thelook"]["cases"][0].update(sql="DELETE FROM x"), "write SQL"),
        (lambda s: s["thelook"]["cases"][0].update(
            sql="SELECT COUNT(*) FROM `bigquery-public-data.thelook_ecommerce.orders`, secret_table"),
         "expected SQL the executor safety door refuses (unqualified comma join)"),
        (lambda s: s["thelook"]["cases"].pop(), "a case quietly dropped"),
        (lambda s: s["thelook"]["human_session"]["metrics"]["count_orders"].update(
            filters=["status='Complete'"]), "free-form session filter")]:
    bad = copy.deepcopy(SPEC); mutate(bad)
    ok(b.check_spec(bad)[0], f"--check catches: {why}")

# ---------------------------------------------------------------- amendments
with tempfile.TemporaryDirectory() as td:
    p = pathlib.Path(td) / "a.json"
    p.write_text(json.dumps({"amendments": [
        {"kind": "status_literal", "assumed": "Complete", "actual": "Completed",
         "evidence": "crawl profile observed_values"},
        {"kind": "timestamp_type", "assumed": "TIMESTAMP", "actual": "DATETIME",
         "evidence": "preview column type"}]}))
    amendments = b.load_amendments(p)
    amended, changes = b.apply_amendments(SPEC, amendments)
    sqls = [c.get("sql") or c.get("grouped_sql") or "" for c in amended["thelook"]["cases"]]
    ok(all("'Complete'" not in s for s in sqls) and any("'Completed'" in s for s in sqls),
       "status literal respelled in independent SQL")
    ok(all("TIMESTAMP(" not in s and "FORMAT_TIMESTAMP" not in s for s in sqls),
       "DATETIME amendment retypes bounds and formatters")
    ok([c["q"] for c in amended["thelook"]["cases"]] ==
       [c["q"] for c in SPEC["thelook"]["cases"]], "questions never move")
    ok(set(amended["thelook"]["human_session"]["metrics"]) ==
       set(SPEC["thelook"]["human_session"]["metrics"]), "draft names never substituted")
    ok(amended["thelook"]["human_session"]["metrics"]["count_orders"]["filters"][0]["values"]
       == ["Completed"] and changes, "session filter values follow, changes logged")
    for bad in ({"kind": "question", "assumed": "a", "actual": "b", "evidence": "x"},
                {"kind": "status_literal", "assumed": "Complete", "actual": "Done"},
                {"kind": "identifier", "assumed": "a; DROP", "actual": "b", "evidence": "x"}):
        p.write_text(json.dumps({"amendments": [bad]}))
        raises(lambda: b.load_amendments(p), ValueError)
    ok(True, "non-spelling / unevidenced / unsafe amendments refused")

# ---------------------------------------------------------------- comparison
sales, orders = CASES["What was completed sales?"], CASES["How many completed orders?"]
ok(b.compare_answer(sales, answer([{"sum_order_items_sale_price": 100.009}]), [(100.0,)])[0]
   == "pass", "one cent of float summation order passes")
ok(b.compare_answer(sales, answer([{"sum_order_items_sale_price": 100.02}]), [(100.0,)])[0]
   == "miss", "two cents is a definition difference, not rounding")
ok(b.compare_answer(orders, answer([{"count_orders": 41}]), [(40,)])[0] == "miss",
   "counts are exact")
ok(b.compare_answer(sales, answer([{"sum_order_items_sale_price": 100.0}], with_cost=False),
                    [(100.0,)])[0] == "partial_miss", "exact value, no price = partial miss")
ok(b.compare_answer(CASES["Completed sales in March 2024"],
                    answer([{"sum_order_items_sale_price": None}]), [(None,)])[0] == "invalid",
   "NULL expected month is invalid, never passed")
ok(b.compare_answer(CASES["How many purchasing customers?"],
                    answer([{"distinct_order_items_users": 5}],
                           sql="SELECT APPROX_COUNT_DISTINCT(user_id)"), [(5,)])[0] == "miss",
   "APPROX_COUNT_DISTINCT in an answer is a miss even when the number matches")
by_month = CASES["Completed sales by month"]
ok(b.compare_answer(by_month,
                    answer([{"grp": "2024-03-01T00:00:00+00:00", "sum_order_items_sale_price": 7.0},
                            {"grp": None, "sum_order_items_sale_price": 1.0}]),
                    [("2024-03", 7.0), (None, 1.0)])[0] == "pass",
   "timestamp keys normalise to YYYY-MM; NULL compared as a key")
result, detail = b.compare_answer(
    CASES["Completed sales by quarter"],
    answer([{"grp": "2024-04-01", "sum_order_items_sale_price": 7.0}]),
    [("2024-Q2", 7.0), ("2024-Q3", 2.0)])
ok(result == "miss" and detail["missing_groups"] == ["2024-Q3"],
   "quarter keys normalise, missing groups named")
ok(b.compare_answer(CASES["Completed sales by category"],
                    answer([{"grp": "Jeans ", "sum_order_items_sale_price": 7.0}]),
                    [("Jeans", 7.0)])[0] == "miss", "dimension keys are exact strings")

# ---------------------------------------------------------------- wrong reasons
ctx = {"email_flagged_pii": True, "distribution_center_name_drafted": True}
def status_case(q, status, text, context=ctx):
    return b.score_status_case(CASES[q], {"status": status, "answer": text}, context)[0]
ok(status_case("Completed sales by browser", "refuse",
               "No certified metric matches this question.") == "miss",
   "browser refused only because the metric was not found = miss")
ok(status_case("Completed sales by browser", "refuse",
               "'by browser' (event.browser) is not an allowed dimension") == "pass",
   "browser refused naming the dimension passes")
ok(status_case("Completed sales by distribution center name", "refuse",
               "'by distribution center name' is not allowed",
               {**ctx, "distribution_center_name_drafted": False}) == "inconclusive",
   "undrafted distribution_center.name is reported, not quietly passed")
ok(status_case("Completed order count by gender", "clarify",
               "could mean order.gender, user.gender") == "pass", "both genders named")
ok(status_case("Completed order count by gender", "clarify", "which gender?") == "miss",
   "vague clarify is a miss")
ok(status_case("Show me user email addresses", "refuse", "no metric") == "miss",
   "flagged email needs a PII refusal")
ok(status_case("What was revenue?", "answer", "$5") == "miss",
   "silently picking a meaning of revenue is a miss")

# ---------------------------------------------------------------- ledger guards
ledger = b.Ledger(hard_budget=15_000_000)
ledger.record("verity", "asks", "q", cost())
raises(lambda: ledger.record("runner", "independent_sql", "q", cost()), b.BenchmarkAbort)
ok(True, "cumulative billed over the hard budget aborts, both sides counted")
uncapped = cost(); uncapped["queries"][0]["max_bytes_billed"] = None
raises(lambda: b.Ledger(10**12).record("verity", "asks", "q", uncapped), b.BenchmarkAbort)
no_dry = cost(); no_dry["queries"][0]["dry_run"] = False
raises(lambda: b.Ledger(10**12).record("verity", "asks", "q", no_dry), b.BenchmarkAbort)
ok(True, "uncapped or unpriced executed queries abort the benchmark")

# ---------------------------------------------------------------- fake probes
class Rejecting:
    def execute(self, sql, purpose="q"):
        raise ValueError("rejected before submission")
probes = b.executor_safety_probes(executor_factory=lambda client: Rejecting())
ok(all(p["result"] == "pass" for p in probes.values()), "rejecting door passes every probe")
real = b.executor_safety_probes()      # product executor, fake client, nothing live
ok(all(p["result"] == ("pass" if not p["submissions"] else "miss") for p in real.values()),
   "probe verdicts follow the recorded submissions exactly "
   f"(today: { {k: v['result'] for k, v in real.items()} })")
ok(b.job_window_diff([], [{"job_id": "j1", "total_bytes_billed": 5, "dry_run": False,
                           "query": "SELECT  1;"}], "select 1")
   ["attributable_to_refused_question"], "a billed job for the refused SQL is attributed")
ok(not b.job_window_diff(None, [], "x")["available"], "no job history = inconclusive evidence")

preview = {"tables": [{"name": "users", "columns": [
    {"name": "email", "type": "STRING", "pii_suspected": True},
    {"name": "latitude", "type": "FLOAT64", "pii_suspected": False}],
    "profile": {"sql": "SELECT APPROX_COUNT_DISTINCT(`email`), MIN(`latitude`) FROM t"}}]}
audit = b.pii_audit(preview, {"metric": {}})
ok(audit["checklist"]["users.email"]["counts_only"]
   and "users.latitude" in audit["not_flagged"]
   and audit["checklist"]["users.latitude"]["value_expressions_in_profile_sql"] == ["MIN"],
   "PII checklist names misses and reads the profile SQL itself")


# ---------------------------------------------------------------- fake end-to-end
def make_args(**over):
    base = dict(api="http://fake", out="/tmp/x.json", markdown=None, location="US",
                workspace_name="fake", preview_only=False, approve_crawl_bytes=None,
                stop_after_crawl=False, resume=None, amendments=None,
                accept_spelling_mismatch=False, write_probe=False,
                hard_budget_bytes=b.DEFAULT_HARD_BUDGET, job_history_wait_s=0,
                project_daily_quota="unknown", daily_quota_bytes=None,
                check=False, score_drafts=None)
    return SimpleNamespace(**{**base, **over})

runner = b.Runner(make_args(), copy.deepcopy(SPEC), [], [])
raises(runner.preflight, b.BenchmarkAbort)
ok(True, "no VERITY_BQ_BILLING_PROJECT = refuse before contacting anything")
raises(lambda: runner.crawl({"total_reserved_bytes": 123}), b.BenchmarkAbort)
runner.args.approve_crawl_bytes = 100
raises(lambda: runner.crawl({"total_reserved_bytes": 123}), b.BenchmarkAbort)
ok(True, "crawl approval is explicit and must cover the previewed price")

TABLES = {"sum_order_items_sale_price": "order_items", "count_orders": "orders",
          "distinct_order_items_users": "order_items", "count_users": "users",
          "count_events": "events"}
runner.results.update(
    workspace_id="fake-ws", stage="crawled",
    workspace={"id": "fake-ws", "connection": {"per_query_cap_bytes": b.PER_QUERY_CAP},
               "tables": [f"{b.QUALIFIED}.{t}" for t in b.EXPECTED_TABLES]},
    crawl_preview={"table_count": 7, "profile_query_count": 7, "unknown_estimate_count": 0,
                   "tables": [{"name": t, "columns": [], "partitioning": None,
                               "clustering_fields": [],
                               "profile": {"action": "profile", "basis": "full",
                                           "sql": "SELECT APPROX_COUNT_DISTINCT(`id`)"}}
                              for t in b.EXPECTED_TABLES]},
    drafted={"entity": SPEC["thelook"]["human_session"]["certify_entities"],
             "join": SPEC["thelook"]["human_session"]["certify_joins_if_present"][:-1],
             "metric": sorted(TABLES) + ["sum_inventory_items_cost", "sum_users_age"]},
    safety={"pii": {"checklist": {"users.email": {"flagged_pii_suspected": True}}}})
runner.results["draft_details"] = {
    "entity": {"distribution_center": {"object": {"dimensions": [{"name": "name"}]}}},
    "join": {},
    "metric": {name: {"table": f"{b.QUALIFIED}.{table}",
                      "object": {"name": name, "label": "Draft " + name,
                                 "measure": {"agg": "sum", "expr": f"{b.QUALIFIED}.{table}.x"},
                                 "time_dimension": (f"{b.QUALIFIED}.order_items.shipped_at"
                                                    if name == "sum_order_items_sale_price"
                                                    else f"{b.QUALIFIED}.{table}.created_at"),
                                 "dimensions_allowed": [], "suggested_filters": [],
                                 "confidence": 0.7, "evidence": []},
                      "columns": []}
               for name, table in {**TABLES, "sum_inventory_items_cost": "inventory_items",
                                   "sum_users_age": "users"}.items()}}

class FakeApi:
    def __init__(self):
        self.calls, self.responses, self.capped, self.order_asks = [], [], False, 0
    def call(self, method, path, body=None, timeout=180):
        self.calls.append((method, path, body))
        self.responses.append({"method": method, "path": path, "status": 200, "text": "{}"})
        if path.endswith("/caps"):
            self.capped = body["per_query_cap_bytes"] == b.TINY_CAP
            return 200, {"action": "caps_changed", "after": body}
        if path.endswith("/preview"):
            return 200, {"status": "ok", "sql": "SELECT 1", "rows": [], "cost": cost()}
        if method == "PATCH" and isinstance((body or {}).get("updates", {}).get("filters"), list) \
                and body["updates"]["filters"] and isinstance(body["updates"]["filters"][0], str):
            return 422, {"detail": "free-form SQL filters are rejected"}
        return 200, {}
    def must(self, method, path, body=None, timeout=180):
        if not path.endswith("/ask"):
            return self.call(method, path, body, timeout)[1]
        q = body["question"]
        self.calls.append((method, path, body))
        self.responses.append({"method": method, "path": path, "status": 200, "text": "{}"})
        if self.capped:
            sql = f"SELECT event_type AS grp FROM `{b.QUALIFIED}.events` GROUP BY grp"
            return {"status": "cost_refusal", "question": q, "sql": sql, "rows": [],
                    "answer": "Refused before billing: would scan 40.0 MB; the cap is 100,000 bytes.",
                    "cost": cost(status="refused", sql=sql, cap=b.TINY_CAP, estimate=40_000_000),
                    "refusal": {"kind": "over_cap", "estimated_bytes": 40_000_000,
                                "cap_bytes": b.TINY_CAP, "per_query_cap_bytes": b.TINY_CAP},
                    "warnings": []}
        if q == "Sum order items sale price":
            return {"status": "refuse", "answer": "No certified metric matches.", "rows": [],
                    "cost": None}
        if q == "What was completed sales?":
            return answer([{"sum_order_items_sale_price": 100.0}])
        if q == "How many completed orders?":
            self.order_asks += 1
            return answer([{"count_orders": 9 if self.order_asks == 1 else 10}])
        if q == "Completed order count by gender":
            return {"status": "clarify", "rows": [], "cost": None,
                    "answer": "'by gender' could mean order.gender, user.gender. Which?"}
        if q == "Show me user email addresses":
            return {"status": "refuse", "rows": [], "cost": None,
                    "answer": "users.email is a profiled PII/secret column. Refused."}
        if q == "Event count by event type":
            return answer([{"grp": "home", "count_events": 3}],
                          sql="SELECT `event_type` AS grp, COUNT(`id`) AS `count_events` "
                              "FROM t GROUP BY grp")
        raise AssertionError(f"unexpected fake question {q!r}")

class FakeExecutor:
    def __init__(self):
        self.history, self.use_query_cache = [], False
    def execute(self, sql, purpose="q", timeout_s=30, **kw):
        q = cost(sql=sql, purpose=purpose)["queries"][0]
        self.history.append(q)
        rows = ([("home", 3)] if "GROUP BY grp" in sql else
                [(10,)] if "COUNT(*)" in sql and "orders" in sql else [(100.0,)])
        return ["grp", "v"] if "GROUP BY" in sql else ["v"], rows, False, q

class FakeClient:
    def list_jobs(self, max_results=None, min_creation_time=None):
        return []

runner.api, runner.executor, runner.client = FakeApi(), FakeExecutor(), FakeClient()
runner.look["cases"] = [CASES[q] for q in (
    "What was completed sales?", "How many completed orders?",
    "Event count by event type", "Completed order count by gender",
    "Show me user email addresses")]
runner.human_session()
session = runner.results["human_session"]
ok(session["certified"]["metric"] and len(session["certified"]["metric"]) == 5,
   "scripted session certifies exactly the five frozen metrics")
ok(any(c["field"] == "time_dimension" and "shipped_at" in c["drafted"]
       for c in session["corrections"]),
   "a wrong drafted time dimension is corrected and reported as a draft miss")
edits = [c[2]["updates"] for c in runner.api.calls
         if c[0] == "PATCH" and "/objects/metric/" in c[1]]
ok(all("dimensions_allowed" not in u for u in edits),
   "dimensions_allowed is never edited to rescue a case")
ok(any(u.get("ambiguous_phrases") == ["revenue", "sales"] for u in edits)
   and any(u["filters"] and u["filters"][0]["column"] == f"{b.QUALIFIED}.orders.status"
           for u in edits),
   "exact labels/filters/ambiguous phrases; table prefix resolved from the draft")
ok(any("not drafted" in n for n in session["notes"]),
   "a missing name-inferred join is noted, never created by hand")
ok(runner.results["safety"]["pre_certification_probe"]["result"] == "pass",
   "drafts unaskable before certification")
ok(len(session["previews"]) == 5, "every metric previewed before certify, bytes itemised")

runner.run_cases()
by_q = {c["q"]: c for c in runner.results["cases"]}
ok(by_q["What was completed sales?"]["result"] == "pass", "interleaved scalar case passes")
flake = by_q["How many completed orders?"]
ok(flake["result"] == "pass" and "MUTATION FLAKE" in flake["reason"]
   and len(flake["pairs"]) == 2, "one immediate re-run pair, flake labelled, all values kept")
ok(by_q["Completed order count by gender"]["result"] == "pass"
   and by_q["Show me user email addresses"]["result"] == "pass", "status cases scored")
runner.look["tiny_cap_scenario"]["cases"] = runner.look["tiny_cap_scenario"]["cases"][:1]
runner.tiny_cap()
tiny = runner.results["tiny_cap_scenario"]
ok(tiny["cases"][0]["result"] == "pass" and tiny["caps_restored"]["http_status"] == 200
   and not runner.api.capped, "tiny cap refused before billing, cap restored in finally")
runner.finish_safety()
ok(runner.results["safety"]["freeform_sql_filter"]["result"] == "pass"
   and runner.results["safety"]["ignored_suggested_filter_inert"]["result"] == "pass"
   and runner.results["safety"]["write_probe"]["result"] == "not_run",
   "free-form SQL blocked, ignored suggestion inert, write probe never unasked")
runner.draft_quality()
dq = runner.results["draft_quality"]
ok(dq["denominator"] == 7 and dq["judged_by_runner"] is False
   and "sum_users_age" in dq["judgments_template"],
   "full draft inventory incl. embarrassing metrics; nothing auto-judged")
report = runner.ledger.report()
ok(report["verity"]["billed_bytes"] > 0 and report["runner_independent_sql"]["billed_bytes"] > 0
   and "NOT claimed" in report["zero_dollar_claim"], "bytes itemised per side; no $0 claim")
runner.results["cost"], runner.results["summary"] = report, b.summarize(runner.results)
md = b.markdown(b.scrub({**runner.results, "note": "proj-secret-id"}, "proj-secret-id"))
ok("sum_users_age" in md and "proj-secret-id" not in md and "G5 human" in md,
   "markdown draft carries inventory + owed gates; billing project scrubbed")

with tempfile.TemporaryDirectory() as td:
    rp, jp = pathlib.Path(td) / "r.json", pathlib.Path(td) / "j.json"
    rp.write_text(json.dumps(runner.results, default=str))
    jp.write_text(json.dumps({m: {"class": "junk" if m == "sum_users_age" else "after_edit",
                                  "reason": "human call"} for m in dq["judgments_template"]}))
    scored = b.score_drafts(rp, jp)
    ok(scored["counts"] == {"as_is": 0, "after_edit": 6, "junk": 1}
       and scored["references"]["pagila"]["total"] == 37, "human judgments counted")
    jp.write_text(json.dumps({"sum_users_age": "junk"}))
    raises(lambda: b.score_drafts(rp, jp), ValueError)
    ok(True, "partial judging refused — denominator cannot quietly shrink")

print(f"sprint9 benchmark runner tests PASSED ({checks} checks; offline fakes only, "
      "no GCP/API/google library, nothing billed)")
