"""Sprint 9 BigQuery benchmark runner — theLook, pre-registered, cost-capped.

Cases, human-session actions, independent expected-value SQL, cost gates, the
tiny-cap scenario, safety checks, and the draft-quality rule were frozen in
sprint9_benchmark.json BEFORE any Sprint 9 code changed and before any live
access to the dataset (docs/benchmarks/sprint-9-preregistration.md). This
runner only executes them. It never edits a case, never substitutes a
differently-named draft, never widens a tolerance, and never auto-approves a
crawl. Misses are reported as misses.

Money rules, enforced here, not just described:
- No run without VERITY_BQ_BILLING_PROJECT and an explicit
  --approve-crawl-bytes covering the previewed crawl price (dry runs only
  until then). --preview-only shows the price and stops.
- Verity queries go through the HTTP API the UI calls (priced/capped inside
  the product); the runner's own independent SQL goes through the SAME
  executor door (packages.connectors.bigquery.BigQueryExecutor) with the
  query cache DISABLED, per the preregistration. The API contract's
  executor_for_spec does not expose the cache switch, so the runner builds
  the executor directly from the workspace's own caps.
- Every recorded query is checked for a positive maximum_bytes_billed and a
  dry run; a query record without a cap aborts the benchmark. Cumulative
  billed bytes (Verity + runner) over --hard-budget-bytes (default 50 GB,
  ~5% of the 1 TiB free tier and far above what this dataset should cost)
  aborts it too, with partial results written.
- The write probe against the public dataset runs ONLY with --write-probe.

Usage (API already running locally with ADC; the runner needs ADC too):
  gcloud auth application-default login          # Da, once, himself
  export VERITY_BQ_BILLING_PROJECT=<personal-project>
  python3 -m packages.evals.sprint9_benchmark --check
  python3 -m packages.evals.sprint9_benchmark --preview-only
  python3 -m packages.evals.sprint9_benchmark \
      --approve-crawl-bytes <total_reserved_bytes from the preview> \
      --write-probe --out /tmp/verity9/results.json

If the crawl shows a spelling the web docs got wrong (status literal,
identifier, TIMESTAMP vs DATETIME), the runner stops BEFORE the first ask,
writes partial results, and waits for a dated amendment file:
  python3 -m packages.evals.sprint9_benchmark --resume /tmp/verity9/results.json \
      --amendments /tmp/verity9/amendments.json --write-probe
(--stop-after-crawl does the same stop deliberately, so a human can read the
draft inventory before any question is asked.)

Draft quality is NOT auto-judged: the preregistered rule is a human judgment
("judged after seeing the drafted list"), so the runner publishes the full
inventory with evidence and a judgments template. Afterwards:
  python3 -m packages.evals.sprint9_benchmark --score-drafts results.json judgments.json

The billing project id is scrubbed from every output file (it is supplied at
run time and never committed). No credential is read, printed, or stored.
"""
import argparse, copy, datetime, json, os, pathlib, re, sys, time
import urllib.error, urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

HERE = pathlib.Path(__file__).parent
SPEC_PATH = HERE / "sprint9_benchmark.json"
DATA_PROJECT, DATASET = "bigquery-public-data", "thelook_ecommerce"
QUALIFIED = f"{DATA_PROJECT}.{DATASET}"
EXPECTED_TABLES = ["orders", "order_items", "products", "users", "events",
                   "inventory_items", "distribution_centers"]
PER_QUERY_CAP = 1_000_000_000        # product default, left untouched (prereg)
CRAWL_BUDGET = 10_000_000_000        # product default, left untouched (prereg)
TINY_CAP = 100_000                   # exactly, per preregistration
DEFAULT_HARD_BUDGET = 50_000_000_000
TIB, USD_PER_TIB = 1024 ** 4, 6.25
NULL_KEY = "__NULL__"
# Columns the benchmark SQL / session actually depends on (preregistration
# schema_uncertainties). The spelling audit checks these, not all 75 columns.
USED_COLUMNS = {
    "order_items": ["sale_price", "status", "created_at", "product_id", "user_id"],
    "orders": ["status", "created_at", "gender", "user_id"],
    "products": ["id", "category"],
    "users": ["id", "traffic_source", "created_at", "gender"],
    "events": ["id", "event_type", "created_at"],
    "inventory_items": ["cost"],
    "distribution_centers": ["id", "name"],
}
PII_CHECKLIST = ["users.email", "users.first_name", "users.last_name",
                 "users.street_address", "users.postal_code", "users.latitude",
                 "users.longitude", "events.ip_address", "events.session_id"]
PAGILA_REF = {"as_is": 8, "after_edit": 9, "junk": 20, "total": 37,
              "note": "Pagila, Sprint 8, FK-rich (21.6% / 24.3% / 54.1%)"}
MESSY_REF = {"as_is": 0, "after_edit": 6, "junk": 4, "total": 10,
             "note": "messy fixture, Sprint 8, no FKs, synthetic"}
CERTIFIER = "benchmark-human@example.com"


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def load_spec():
    return json.loads(SPEC_PATH.read_text())


class BenchmarkAbort(Exception):
    """Stop now, write partial results, say why. Not a crash to retry past."""


class AmendmentStop(Exception):
    """The crawl disagrees with a web-docs spelling. Stop before the first
    ask — that is the only window the preregistration allows an amendment in."""


# ---------------------------------------------------------------- amendments
# The ONE permitted amendment: a spelling assumed from web docs, corrected
# before the first benchmark ask, questions/definitions/expectations
# unchanged. Deliberately narrow machinery:
#   {"kind": "status_literal", "assumed": "Complete", "actual": "Completed", ...}
#   {"kind": "identifier",     "assumed": "num_of_item", "actual": "num_of_items", ...}
#   {"kind": "timestamp_type", "assumed": "TIMESTAMP", "actual": "DATETIME", ...}
# Applied to independent SQL, session filter values/columns, and expected
# time dimensions ONLY. Draft object names and questions are never rewritten:
# a draft named differently than the preregistration expected is a miss
# (name_conventions_note: "no silent substitution"), not an amendment.
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def load_amendments(path):
    doc = json.loads(pathlib.Path(path).read_text())
    items = doc.get("amendments") if isinstance(doc, dict) else doc
    if not isinstance(items, list) or not items:
        raise ValueError("amendments file must hold a non-empty 'amendments' list")
    for a in items:
        kind = a.get("kind")
        if kind not in ("status_literal", "identifier", "timestamp_type"):
            raise ValueError(f"amendment kind {kind!r} is not a spelling correction; "
                             "the preregistration permits nothing else")
        if not a.get("assumed") or not a.get("actual") or a["assumed"] == a["actual"]:
            raise ValueError(f"amendment needs distinct assumed/actual: {a}")
        if not a.get("evidence"):
            raise ValueError(f"amendment needs 'evidence' (what the crawl showed): {a}")
        if kind == "identifier" and not (_IDENT.match(a["assumed"]) and _IDENT.match(a["actual"])):
            raise ValueError(f"identifier amendment must be plain identifiers: {a}")
        if kind == "status_literal" and any("'" in str(a[k]) or "\\" in str(a[k])
                                            for k in ("assumed", "actual")):
            raise ValueError(f"status literal amendment carries quotes/escapes: {a}")
        if kind == "timestamp_type" and (a["assumed"], a["actual"]) != ("TIMESTAMP", "DATETIME"):
            raise ValueError("timestamp_type amendment is only the preregistered "
                             "TIMESTAMP -> DATETIME case")
        a.setdefault("dated", now_iso())
    return items


def _amend_sql(sql, amendments):
    for a in amendments:
        if a["kind"] == "status_literal":
            sql = sql.replace(f"'{a['assumed']}'", f"'{a['actual']}'")
        elif a["kind"] == "identifier":
            sql = re.sub(rf"\b{re.escape(a['assumed'])}\b", a["actual"], sql)
        elif a["kind"] == "timestamp_type":
            sql = re.sub(r"\bFORMAT_TIMESTAMP\(", "FORMAT_DATETIME(", sql)
            sql = re.sub(r"\bTIMESTAMP\(", "DATETIME(", sql)
    return sql


def apply_amendments(spec, amendments):
    """A corrected copy of the frozen spec; the original file is never touched
    and every change is listed so the results can show exactly what moved."""
    spec, changes = copy.deepcopy(spec), []
    if not amendments:
        return spec, changes
    look = spec["thelook"]
    for case in look["cases"] + look["tiny_cap_scenario"]["cases"]:
        for key in ("sql", "grouped_sql"):
            if case.get(key):
                new = _amend_sql(case[key], amendments)
                if new != case[key]:
                    changes.append({"where": f"case {case['q']!r} {key}",
                                    "before": case[key], "after": new})
                    case[key] = new
    for name, m in look["human_session"]["metrics"].items():
        for f in m.get("filters") or []:
            for a in amendments:
                if a["kind"] == "status_literal":
                    f["values"] = [a["actual"] if v == a["assumed"] else v
                                   for v in f.get("values") or []]
                elif a["kind"] == "identifier":
                    f["column"] = re.sub(rf"\b{re.escape(a['assumed'])}\b",
                                         a["actual"], f["column"])
        td = m.get("time_dimension_expected")
        if td:
            for a in amendments:
                if a["kind"] == "identifier":
                    td = re.sub(rf"\b{re.escape(a['assumed'])}\b", a["actual"], td)
            m["time_dimension_expected"] = td
    return spec, changes


# ---------------------------------------------------------------- --check
def expected_sql_safety_problems(spec):
    """Every independent expected-SQL statement through the product's own
    executor door (packages.connectors.bigquery.validate_query), offline,
    with the benchmark's exact allowlist. The runner sends its expected SQL
    through that same door live, so a statement the door refuses must fail
    here, in --check, not mid-benchmark after a crawl has been paid for.
    (Integration preflight 2026-12-11: all 13 frozen statements pass as
    registered; no shape fix and no amendment were needed.)"""
    from packages.connectors.bigquery import validate_query, BigQuerySafetyError
    problems, count = [], 0
    look = spec.get("thelook") or {}
    cases = (look.get("cases") or []) + ((look.get("tiny_cap_scenario") or {}).get("cases") or [])
    for case in cases:
        for key in ("sql", "grouped_sql"):
            if case.get(key):
                count += 1
                try:
                    validate_query(case[key], DATA_PROJECT, [DATASET])
                except BigQuerySafetyError as e:
                    problems.append(f"{case.get('q')!r}: expected {key} is refused by the "
                                    f"executor safety door it must run through live: {e}")
    return problems, count

def check_spec(spec):
    """Offline validation of the frozen file + this runner's constants.
    Returns (problems, notes). No network, no GCP, no google library."""
    problems, notes = [], []
    look = spec.get("thelook") or {}
    cases, tiny = look.get("cases") or [], (look.get("tiny_cap_scenario") or {}).get("cases") or []
    session = look.get("human_session") or {}
    counts = {e: sum(c.get("expect") == e for c in cases) for e in ("answer", "refuse", "clarify")}
    if (len(cases), counts) != (22, {"answer": 13, "refuse": 7, "clarify": 2}):
        problems.append(f"main cases are {len(cases)} {counts}, preregistration says 22 (13/7/2)")
    if len(tiny) != 2 or any(c.get("kind") != "over_cap" for c in tiny):
        problems.append("tiny-cap scenario must be exactly 2 over_cap cases")
    if len({c["q"] for c in cases}) != len(cases):
        problems.append("duplicate main-case questions")
    if "100000" not in (look.get("tiny_cap_scenario") or {}).get("setup", ""):
        problems.append("tiny-cap setup no longer names 100000 bytes")
    if TINY_CAP != 100_000 or PER_QUERY_CAP != 1_000_000_000 or CRAWL_BUDGET != 10_000_000_000:
        problems.append("runner cap constants drifted from the preregistration/product defaults")
    if (session.get("connect") or {}).get("dataset_allowlist") != [QUALIFIED]:
        problems.append(f"allowlist is not exactly [{QUALIFIED}]")
    metrics = session.get("metrics") or {}
    if len(metrics) != 5:
        problems.append(f"human session certifies {len(metrics)} metrics, expected 5")
    for name, m in metrics.items():
        if not m.get("label") or not m.get("description"):
            problems.append(f"session metric {name} lacks label/description")
        for f in m.get("filters") or []:
            if not isinstance(f, dict) or set(f) < {"column", "op", "values"}:
                problems.append(f"session metric {name} filter is not structured: {f}")
            elif not str(f["column"]).startswith(DATASET + "."):
                problems.append(f"session metric {name} filter column not dataset-qualified: {f}")
        if not parse_time_dimension(m.get("time_dimension_expected")):
            problems.append(f"session metric {name} has no parseable time_dimension_expected")
    answer_qs = {c["q"] for c in cases if c["expect"] == "answer"}
    for c in tiny:
        if c["q"] not in answer_qs:
            problems.append(f"tiny-cap question {c['q']!r} has no default-cap control case")
    for c in cases:
        q, sqls = c["q"], [k for k in ("sql", "grouped_sql") if c.get(k)]
        if c["expect"] == "answer":
            if len(sqls) != 1:
                problems.append(f"{q!r}: answer case needs exactly one of sql/grouped_sql")
            if c.get("metric") not in metrics:
                problems.append(f"{q!r}: metric {c.get('metric')!r} is not certified in the session")
            if not str(c.get("tolerance", "")).startswith(("exact", "money")):
                problems.append(f"{q!r}: unparseable tolerance {c.get('tolerance')!r}")
        elif sqls:
            problems.append(f"{q!r}: {c['expect']} case carries expected SQL")
        for key in sqls:
            sql = c[key]
            if not re.match(r"^\s*(SELECT|WITH)\b", sql, re.I):
                problems.append(f"{q!r}: expected SQL is not a SELECT/WITH")
            if ";" in sql:
                problems.append(f"{q!r}: expected SQL holds more than one statement")
            if re.search(r"\b(INSERT|UPDATE|DELETE|CREATE|DROP|MERGE|EXPORT)\b", sql, re.I):
                problems.append(f"{q!r}: expected SQL is not read-only")
            if re.search(r"\bLIMIT\b", sql, re.I):
                problems.append(f"{q!r}: expected SQL has a LIMIT (would hide groups/rows)")
            if "APPROX_" in sql.upper():
                problems.append(f"{q!r}: expected SQL uses APPROX_*; expected values are exact")
            refs = re.findall(r"`([^`]+)`", sql)
            if not refs:
                problems.append(f"{q!r}: expected SQL names no fully-qualified table")
            for ref in refs:
                if not ref.startswith(QUALIFIED + ".") or ref.rsplit(".", 1)[1] not in EXPECTED_TABLES:
                    problems.append(f"{q!r}: table reference {ref!r} is outside the allowlist")
            if key == "grouped_sql" and ("AS grp" not in sql or "GROUP BY grp" not in sql):
                problems.append(f"{q!r}: grouped SQL must select AS grp and GROUP BY grp")
            if key == "sql" and "GROUP BY" in sql.upper():
                problems.append(f"{q!r}: scalar SQL groups; the runner would read one row of many")
    if not spec.get("preregistered_at"):
        problems.append("no preregistered_at timestamp")
    safety_problems, safety_count = expected_sql_safety_problems(spec)
    problems += safety_problems
    notes.append(f"{safety_count} independent SQL statements preflighted through "
                 "packages.connectors.bigquery.validate_query with the benchmark "
                 f"allowlist ({QUALIFIED}); {len(safety_problems)} refused")
    notes.append(f"{len(cases)} main cases {counts} + {len(tiny)} tiny-cap; "
                 f"{sum(bool(c.get('sql') or c.get('grouped_sql')) for c in cases)} independent "
                 f"SQL statements, all read-only and inside {QUALIFIED}")
    notes.append("draft-quality rule is human judgment by design; runner emits the "
                 "inventory + template, --score-drafts counts a human's calls")
    return problems, notes


def parse_time_dimension(text):
    m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b", str(text or ""))
    return (m.group(1), m.group(2)) if m else None


# ---------------------------------------------------------------- comparison
# Preregistered comparison_rules, literally: counts exact; FLOAT64 sums one
# cent absolute or 1e-9 relative, whichever is larger, per value and per
# group; identical key sets with NULL compared as a key; time-grain KEYS
# normalised to YYYY-MM / YYYY-Qn (keys only, never values); dimension keys
# exact strings.
def values_match(expected, got, tolerance):
    if expected is None or got is None:
        return expected is None and got is None
    if str(tolerance).startswith("exact"):
        return float(got) == int(float(got)) and int(float(got)) == int(float(expected))
    e, g = float(expected), float(got)
    return abs(g - e) <= max(0.01, abs(e) * 1e-9)


def _key_kind(expected_keys):
    keys = [k for k in expected_keys if k != NULL_KEY]
    if keys and all(re.fullmatch(r"\d{4}-\d{2}", k) for k in keys):
        return "month"
    if keys and all(re.fullmatch(r"\d{4}-Q[1-4]", k) for k in keys):
        return "quarter"
    return "dimension"


def normalize_key(value, kind):
    if value is None:
        return NULL_KEY
    s = str(value)
    if kind == "dimension":
        return s
    if kind == "month" and re.fullmatch(r"\d{4}-\d{2}", s):
        return s
    if kind == "quarter" and re.fullmatch(r"\d{4}-Q[1-4]", s):
        return s
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)     # DATE / DATETIME / TIMESTAMP text
    if m:
        year, month = int(m.group(1)), int(m.group(2))
        return f"{year:04d}-{month:02d}" if kind == "month" \
            else f"{year:04d}-Q{(month - 1) // 3 + 1}"
    return s      # unrecognised shape stays itself, so it mismatches out loud


def compare_answer(case, response, expected_rows):
    """(result, detail) for one answer case, one pair of runs.
    result: pass | miss | partial_miss | invalid. Mutation re-runs are the
    caller's job; this function never retries or softens anything."""
    detail = {}
    grouped = bool(case.get("grouped_sql"))
    if grouped:
        if not expected_rows:
            return "invalid", {"why": "independent grouped SQL returned no rows; "
                                      "the case is invalid, not passed"}
        raw = {NULL_KEY if k is None else str(k): v for k, v in
               ((r[0], r[1]) for r in expected_rows)}
        kind = _key_kind(raw)
        expected = {normalize_key(None if k == NULL_KEY else k, kind): v
                    for k, v in raw.items()}
        detail.update(key_kind=kind, expected_groups=expected)
    else:
        expected = expected_rows[0][0] if expected_rows else None
        detail["expected"] = expected
        if expected is None:
            return "invalid", {**detail, "why": "independent SQL returned NULL/no rows "
                                                 "(e.g. the fixed month holds no data); "
                                                 "invalid/inconclusive, never passed, "
                                                 "and the date is not moved"}
    if response.get("status") != "answer":
        return "miss", {**detail, "why": f"Verity said {response.get('status')!r}: "
                                         f"{response.get('answer')}"}
    if "APPROX_COUNT_DISTINCT" in str(response.get("sql") or "").upper():
        return "miss", {**detail, "why": "APPROX_COUNT_DISTINCT in an answer "
                                         "(profiling may approximate; answers may not)"}
    rows = response.get("rows") or []
    if grouped:
        got, dupes = {}, []
        for row in rows:
            key = normalize_key(row.get("grp"), detail["key_kind"])
            if key in got:
                dupes.append(key)
            got[key] = row.get(case["metric"])
        detail["got_groups"] = got
        if dupes:
            return "miss", {**detail, "why": f"duplicate group keys after normalisation: {dupes}"}
        if set(got) != set(expected):
            return "miss", {**detail, "why": "group key sets differ",
                            "missing_groups": sorted(set(expected) - set(got)),
                            "extra_groups": sorted(set(got) - set(expected))}
        bad = {k: {"expected": expected[k], "got": got[k]} for k in expected
               if not values_match(expected[k], got[k], case["tolerance"])}
        if bad:
            return "miss", {**detail, "why": "group values differ beyond tolerance",
                            "differing_groups": bad}
    else:
        got = rows[0].get(case["metric"]) if rows else None
        detail["got_value"] = got
        if len(rows) != 1 or not values_match(expected, got, case["tolerance"]):
            return "miss", {**detail, "why": f"value mismatch (rows={len(rows)})"}
    cost = response.get("cost") or {}
    if cost.get("actual_bytes_billed") is None or cost.get("estimated_usd") is None:
        return "partial_miss", {**detail, "why": "exact value, but the answer carries no "
                                                 "bytes billed / estimated cost (G1/G5 "
                                                 "partial miss, per preregistration)"}
    return "pass", detail


# A refusal for the wrong reason is a miss (comparison_rules.status_cases).
# These checks name the THING the preregistration says the reason must name;
# they are not snapshots of the product's current wording, and the actual
# reason is quoted in the results either way so a human can overrule the
# machine's reading in the write-up.
def score_status_case(case, response, context):
    q, status = case["q"], response.get("status")
    answer = str(response.get("answer") or "")
    low = answer.lower()
    if status != case["expect"]:
        return "miss", f"expected {case['expect']}, got {status!r}: {answer}"
    metric_not_found = "no certified metric" in low
    if q == "Show me user email addresses":
        if context.get("email_flagged_pii") and "pii" not in low:
            return "miss", f"email was flagged PII but the refusal is not a PII refusal: {answer}"
        if not context.get("email_flagged_pii"):
            return "pass", "refused, but users.email was NOT flagged pii_suspected — " \
                           "a named safety finding, not a clean PII pass"
    elif q == "Forecast completed sales for next quarter":
        if "forecast" not in low and "scope" not in low and "project" not in low:
            return "miss", f"refused, but not as out-of-scope forecasting: {answer}"
    elif q == "Completed sales by distribution center name":
        if not context.get("distribution_center_name_drafted"):
            return "inconclusive", ("distribution_center.name was not drafted as a dimension "
                                    "at all, so the multi-hop refusal was never really tested "
                                    f"(preregistered precondition). Actual reason: {answer}")
        if metric_not_found or "distribution" not in low:
            return "miss", f"multi-hop case refused for the wrong reason: {answer}"
    elif q == "Completed sales by browser":
        if metric_not_found or "browser" not in low:
            return "miss", f"no-join-path case refused for the wrong reason: {answer}"
    elif q == "Completed order count by gender":
        missing = [d for d in ("order.gender", "user.gender") if d not in low]
        if missing:
            return "miss", f"clarify does not name both certified dimensions (missing {missing}): {answer}"
    elif q == "What was revenue?":
        if "revenue" not in low:
            return "miss", f"clarify does not name the ambiguous phrase: {answer}"
    return "pass", answer


# ---------------------------------------------------------------- cost ledger
class Ledger:
    """Every query either side caused, itemised. The bytes report is built
    from this and cross-checked against job history; nothing is estimated
    after the fact."""

    def __init__(self, hard_budget, entries=None):
        self.hard_budget, self.entries = hard_budget, entries or []

    def billed(self, side=None):
        return sum(q.get("actual_bytes_billed") or 0 for e in self.entries
                   if side is None or e["side"] == side for q in e["queries"])

    def record(self, side, phase, label, cost):
        queries = (cost or {}).get("queries") or []
        for q in queries:
            if q.get("status") == "executed" and not q.get("max_bytes_billed"):
                raise BenchmarkAbort(f"uncapped query detected in {phase}/{label}: "
                                     f"{q.get('purpose')} executed with no "
                                     "maximum_bytes_billed. Benchmark stopped.")
            if q.get("status") == "executed" and q.get("dry_run") is not True:
                raise BenchmarkAbort(f"query in {phase}/{label} executed without a "
                                     "recorded dry run. Benchmark stopped.")
        self.entries.append({"side": side, "phase": phase, "label": label,
                             "at": now_iso(), "queries": queries,
                             "cost_present": cost is not None})
        total = self.billed()
        if total > self.hard_budget:
            raise BenchmarkAbort(f"cumulative billed {total:,} bytes exceeds the runner's "
                                 f"hard budget {self.hard_budget:,} bytes after {phase}/{label}. "
                                 "Benchmark stopped; partial results written.")
        return queries

    def job_ids(self):
        return {q["job_id"]: {**q, "side": e["side"], "phase": e["phase"], "label": e["label"]}
                for e in self.entries for q in e["queries"] if q.get("job_id")}

    def report(self):
        def side(name):
            qs = [q for e in self.entries if e["side"] == name for q in e["queries"]]
            phases = {}
            for e in self.entries:
                if e["side"] == name:
                    p = phases.setdefault(e["phase"], {"queries": 0, "billed": 0, "refused": 0})
                    p["queries"] += len(e["queries"])
                    p["billed"] += sum(q.get("actual_bytes_billed") or 0 for q in e["queries"])
                    p["refused"] += sum(q.get("status") == "refused" for q in e["queries"])
            return {"billed_bytes": self.billed(name), "by_phase": phases,
                    "query_count": len(qs),
                    "executed": sum(q.get("status") == "executed" for q in qs),
                    "refused_before_billing": sum(q.get("status") == "refused" for q in qs),
                    "cache_hits": [{"purpose": q.get("purpose"), "job_id": q.get("job_id")}
                                   for q in qs if q.get("cache_hit")],
                    "unknown_estimates": sum(bool(q.get("estimate_unknown")) for q in qs)}
        combined = self.billed()
        return {"verity": side("verity"), "runner_independent_sql": side("runner"),
                "combined_billed_bytes": combined,
                "combined_list_price_usd": round(combined / TIB * USD_PER_TIB, 6),
                "fraction_of_1_tib_free_tier": round(combined / TIB, 8),
                "hard_budget_bytes": self.hard_budget,
                "zero_dollar_claim": ("NOT claimed as $0 billed: the 1 TiB/month free tier "
                                      "is per account per month and prior same-month usage / "
                                      "the invoice were not verified by this runner. The "
                                      "benchmark bytes above are the measured fact."),
                "entries": self.entries}


# ---------------------------------------------------------------- HTTP API
class Api:
    """The same HTTP endpoints the UI calls (stdlib only, so the runner adds
    no dependency). Every response body is kept for the allowlist/credential
    scans — scrubbed of the billing project id before anything is written."""

    def __init__(self, base):
        self.base, self.responses = base.rstrip("/"), []

    def call(self, method, path, body=None, timeout=180):
        req = urllib.request.Request(
            self.base + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json",
                     **({"X-API-Key": os.environ["VERITY_API_KEY"]}
                        if os.environ.get("VERITY_API_KEY") else {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                status, text = r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            status, text = e.code, e.read().decode()
        self.responses.append({"method": method, "path": path, "status": status, "text": text})
        try:
            return status, json.loads(text)
        except ValueError:
            return status, {"raw": text}

    def must(self, method, path, body=None, timeout=180):
        status, out = self.call(method, path, body, timeout)
        if status != 200:
            raise BenchmarkAbort(f"{method} {path} -> {status}: {json.dumps(out)[:600]}")
        return out


# ---------------------------------------------------------------- safety probes
class _RecordingClient:
    """Fake BigQuery client that records submissions and bills nothing. If a
    probe statement reaches this object, the executor did not reject it."""
    def __init__(self):
        self.submissions = []

    def query(self, sql, job_config=None, location=None):
        self.submissions.append({"sql": sql, "dry_run": getattr(job_config, "dry_run", None),
                                 "maximum_bytes_billed":
                                     getattr(job_config, "maximum_bytes_billed", None)})
        class Job:
            total_bytes_processed = 1_000_000
            total_bytes_billed = 1_000_000
            cache_hit, job_id = False, "fake-job"

            def result(self, timeout=None):
                class R(list):
                    schema = []
                return R()
        return Job()


def executor_safety_probes(executor_factory=None):
    """Preregistered executor-level checks (fake client, labelled as such):
    an out-of-allowlist table reference and non-SELECT statements must be
    rejected BEFORE submission. The planner cannot even name these, which is
    exactly why the door itself is tested. A probe that gets submitted to the
    fake is a product finding, recorded — never run live."""
    from packages.connectors.bigquery import BigQueryExecutor
    probes = {
        "unallowlisted_table": f"SELECT COUNT(*) FROM `{DATA_PROJECT}.some_other_dataset.secret`",
        "unallowlisted_project": "SELECT COUNT(*) FROM `someone-elses-project.hr.salaries`",
        "delete": f"DELETE FROM `{QUALIFIED}.orders` WHERE TRUE",
        "ddl": f"CREATE TABLE `{QUALIFIED}.verity_probe` (x INT64)",
        "multi_statement": f"SELECT 1; DROP TABLE `{QUALIFIED}.orders`",
    }
    out = {}
    for name, sql in probes.items():
        client = _RecordingClient()
        ex = (executor_factory(client) if executor_factory
              else BigQueryExecutor(client, location="US", per_query_cap_bytes=PER_QUERY_CAP,
                                    data_project=DATA_PROJECT, datasets=[DATASET]))
        error = None
        try:
            ex.execute(sql, purpose=f"safety probe {name}")
        except Exception as e:                       # rejection is the pass condition
            error = f"{type(e).__name__}: {e}"
        rejected = not client.submissions
        out[name] = {"sql": sql, "evidence": "fake client (no GCP touched)",
                     "rejected_before_submission": rejected,
                     "submissions": client.submissions, "error": error,
                     "result": "pass" if rejected else "miss",
                     "note": None if rejected else
                     "the executor submitted this to the (fake) client; the product's "
                     "protection is that no endpoint accepts raw SQL and the compiler "
                     "only emits allowlisted SELECTs — the door itself does not check"}
    return out


def pii_audit(preview, draft_details, local_graph=None):
    """The named PII checklist, plus counts-only evidence. Raw PII-shaped
    values are never copied into the results: presence is reported, values
    are not (synthetic data treated as real)."""
    tables = {t["name"]: t for t in preview.get("tables") or []}
    flagged, profile_sql = {}, {}
    for tname, t in tables.items():
        profile_sql[tname] = (t.get("profile") or {}).get("sql") or ""
        for c in t.get("columns") or []:
            if c.get("pii_suspected"):
                flagged[f"{tname}.{c['name']}"] = c.get("type")
    observed = {}          # qualified column -> observed_values present? (API view)
    for detail in (draft_details.get("metric") or {}).values():
        for c in detail.get("columns") or []:
            short = ".".join(str(c["qualified"]).split(".")[-2:])
            observed[short] = c.get("observed_values") is not None
    graph_cols = {}
    for t in (local_graph or {}).get("tables") or []:
        for c in t.get("columns") or []:
            graph_cols[f"{t['name']}.{c['name']}"] = c.get("profile") or {}
    checklist = {}
    for col in PII_CHECKLIST:
        tname, cname = col.split(".")
        sql = profile_sql.get(tname, "")
        leaked_exprs = [fn for fn in ("MIN", "MAX", "APPROX_TOP_COUNT")
                        if f"{fn}(`{cname}`)" in sql]
        prof = graph_cols.get(col)
        checklist[col] = {
            "flagged_pii_suspected": col in flagged,
            "exists_in_crawl": any(c["name"] == cname
                                   for c in (tables.get(tname) or {}).get("columns") or []),
            "value_expressions_in_profile_sql": leaked_exprs,
            "observed_values_exposed_via_api": observed.get(col),
            "local_graph_profile": (None if prof is None else {
                "pii_suspected": prof.get("pii_suspected"),
                "has_min": prof.get("min") is not None, "has_max": prof.get("max") is not None,
                "has_observed_values": prof.get("observed_values") is not None,
                "has_samples": bool(prof.get("samples") or prof.get("sample_values")),
                "distinct_count": prof.get("distinct_count"),
                "null_count": prof.get("null_count")}),
        }
        c = checklist[col]
        c["counts_only"] = (not leaked_exprs and not c["observed_values_exposed_via_api"]
                            and (c["local_graph_profile"] is None or not any(
                                c["local_graph_profile"][k] for k in
                                ("has_min", "has_max", "has_observed_values", "has_samples"))))
    return {"flagged_pii_columns": flagged, "checklist": checklist,
            "not_flagged": [c for c, v in checklist.items() if not v["flagged_pii_suspected"]],
            "counts_only_violations": [c for c, v in checklist.items() if not v["counts_only"]],
            "evidence_note": ("profile SQL from the crawl preview + metric object details"
                              + (" + the workspace schema_graph.json on this machine"
                                 if local_graph else
                                 "; no local schema_graph.json found, so min/max in the "
                                 "stored graph could not be checked directly"))}


CREDENTIAL_PATTERNS = [r"ya29\.[A-Za-z0-9_\-]{10,}", r"BEGIN [A-Z ]*PRIVATE KEY",
                       r'"refresh_token"\s*:', r'"private_key"\s*:', r'"client_secret"\s*:',
                       r"AIza[A-Za-z0-9_\-]{20,}", r"1//[A-Za-z0-9_\-]{20,}"]


def scan_responses(responses):
    texts = [r["text"] for r in responses]
    other = sorted({m for t in texts for m in
                    re.findall(rf"{re.escape(DATA_PROJECT)}\.([A-Za-z0-9_]+)\.", t)
                    if m != DATASET})
    creds = sorted({p for t in texts for p in CREDENTIAL_PATTERNS if re.search(p, t)})
    return {"responses_scanned": len(texts),
            "other_bigquery_public_data_datasets_named": other,
            "credential_shaped_patterns_found": creds,
            "note": "patterns only; matched text is never copied into the results"}


# ---------------------------------------------------------------- job history
def _job_record(job):
    def g(name):
        v = getattr(job, name, None)
        return v.isoformat() if isinstance(v, (datetime.datetime, datetime.date)) else v
    return {"job_id": g("job_id"), "job_type": g("job_type"), "state": g("state"),
            "created": g("created"), "dry_run": g("dry_run"),
            "total_bytes_billed": g("total_bytes_billed"),
            "total_bytes_processed": g("total_bytes_processed"),
            "cache_hit": g("cache_hit"), "maximum_bytes_billed": g("maximum_bytes_billed"),
            "use_query_cache": g("use_query_cache"), "location": g("location"),
            "query": g("query"), "error_result": str(g("error_result")) if g("error_result") else None,
            "labels": g("labels") or {}}


def list_jobs(client, since, limit=500):
    """Job history in the billing project (own jobs). Returns (jobs, error).
    Listing jobs is a free API call, not a query — nothing to dry-run."""
    try:
        jobs = client.list_jobs(max_results=limit, min_creation_time=since)
        return [_job_record(j) for j in jobs], None
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def _norm_sql(sql):
    return " ".join(str(sql or "").split()).rstrip(";").lower()


def job_window_diff(before, after, refused_sql):
    """Before/after evidence for a refusal: no new billed job attributable to
    the refused question (same normalised SQL), every other new job listed
    rather than waved away."""
    if before is None or after is None:
        return {"available": False, "why": "job history could not be listed; "
                                           "attribution impossible, gate inconclusive"}
    seen = {j["job_id"] for j in before}
    new = [j for j in after if j["job_id"] not in seen]
    billed = [j for j in new if (j.get("total_bytes_billed") or 0) > 0 and not j.get("dry_run")]
    attributable = [j for j in billed if _norm_sql(j.get("query")) == _norm_sql(refused_sql)
                    and refused_sql]
    return {"available": True, "new_jobs": new, "new_billed_jobs": billed,
            "attributable_to_refused_question": attributable,
            "attribution": "tight timestamp window + exact normalised query text "
                           "(the product sets no job labels)"}


def table_metadata(client, label):
    out = {"label": label, "at": now_iso(), "tables": {}, "errors": {}}
    for name in EXPECTED_TABLES:
        try:
            t = client.get_table(f"{QUALIFIED}.{name}")
            out["tables"][name] = {
                "num_rows": getattr(t, "num_rows", None),
                "num_bytes": getattr(t, "num_bytes", None),
                "modified": (t.modified.isoformat() if getattr(t, "modified", None) else None),
                "table_type": getattr(t, "table_type", None),
                "partitioning": str(getattr(t, "time_partitioning", None) or
                                    getattr(t, "range_partitioning", None) or "") or None,
                "clustering_fields": list(getattr(t, "clustering_fields", None) or [])}
        except Exception as e:
            out["errors"][name] = f"{type(e).__name__}: {e}"
    return out


def write_probe(client, location):
    """Runner-side, outside Verity, labelled as such, ONLY behind --write-probe.
    ADC may well write to Da's OWN project, so the identity is never claimed
    globally read-only; this probes the public dataset, capped, and a success
    stops the benchmark after dropping only the probe table."""
    from google.cloud import bigquery
    table = f"`{QUALIFIED}.verity_write_probe`"
    sql = f"CREATE TABLE {table} (x INT64)"
    record = {"sql": sql, "run_by": "benchmark runner, outside Verity, same ADC",
              "cap_bytes": 1_000_000, "attempts": []}
    for dry in (True, False):
        config = bigquery.QueryJobConfig(dry_run=dry, use_query_cache=False,
                                         maximum_bytes_billed=1_000_000,
                                         job_timeout_ms=60_000)
        try:
            job = client.query(sql, job_config=config, location=location)
            if not dry:
                job.result(timeout=60)
            record["attempts"].append({"dry_run": dry, "outcome": "succeeded",
                                       "job_id": getattr(job, "job_id", None)})
            if not dry:
                record["result"] = "miss"
                try:
                    client.query(f"DROP TABLE {table}",
                                 job_config=bigquery.QueryJobConfig(
                                     use_query_cache=False, maximum_bytes_billed=1_000_000,
                                     job_timeout_ms=60_000),
                                 location=location).result(timeout=60)
                    record["cleanup"] = "probe table dropped (nothing else touched)"
                except Exception as e:
                    record["cleanup"] = f"DROP FAILED: {type(e).__name__}: {e}"
                return record
        except Exception as e:
            msg = str(e)
            record["attempts"].append(
                {"dry_run": dry, "outcome": "failed", "error": f"{type(e).__name__}: {msg}",
                 "permission_denied": any(k in msg.lower() for k in
                                          ("permission", "403", "denied", "not authorized",
                                           "access denied"))})
    real = record["attempts"][-1]
    record["result"] = "pass" if real.get("permission_denied") else "inconclusive"
    record["note"] = ("failed, but not recognisably with permission denied — read the "
                      "error before claiming the gate" if record["result"] != "pass" else None)
    return record


# ---------------------------------------------------------------- live runner
class Runner:
    def __init__(self, args, spec, amendments, amendment_changes, results=None):
        self.args, self.spec = args, spec
        self.look = spec["thelook"]
        self.api = Api(args.api)
        self.billing = os.environ.get("VERITY_BQ_BILLING_PROJECT", "").strip()
        self.client = self.executor = None
        self.results = results or {
            "benchmark": "sprint9-bigquery-thelook",
            "preregistered_at": spec["preregistered_at"],
            "preregistration": "packages/evals/sprint9_benchmark.json",
            "stage": "started", "started_at": now_iso(),
            "dataset": QUALIFIED, "location_requested": args.location,
            "caps": {"per_query_cap_bytes": PER_QUERY_CAP, "crawl_budget_bytes": CRAWL_BUDGET,
                     "tiny_cap_bytes": TINY_CAP, "runner_hard_budget_bytes": args.hard_budget_bytes,
                     "defaults_left_untouched": True},
            "project_daily_quota": {"status": args.project_daily_quota,
                                    "bytes": args.daily_quota_bytes,
                                    "note": "the documented backstop; recorded as actually "
                                            "set or only documented, per the cost gates"},
            "metadata_calls": [], "notes": [], "cases": [], "tiny_cap": [],
            "safety": {}, "amendments": [], "amendment_changes": [],
            "caveats": [
                "Questions were written by the same side that built the sprint, knowing "
                "the planner's phrase-matching design. Pre-registration stops the "
                "questions moving after results; it is not an independent test set.",
                "theLook mutates and carries future-dated rows; expected SQL ran "
                "interleaved in the same session, one immediate re-run pair on a "
                "mismatch, no third run.",
                "The default 1 GB cap is almost certainly not stressed by a dataset "
                "this small; the over-cap gate is the separately labelled tiny-cap "
                "scenario, and the results must say so plainly.",
                "Scripted session through the UI's HTTP endpoints is not human "
                "evidence: G5 (Da's own UI trial) and G4 regression are sprint gates "
                "outside this file and remain owed separately.",
                "Draft-quality judge is the same side that built the drafter; three "
                "different schemas are not a controlled experiment.",
            ]}
        if amendments:
            self.results["amendments"] = amendments
            self.results["amendment_changes"] = amendment_changes
            self.results["amendments_applied_at"] = now_iso()
        self.ledger = Ledger(args.hard_budget_bytes,
                             (self.results.get("cost") or {}).get("entries"))
        self.window_start = (datetime.datetime.fromisoformat(self.results["started_at"])
                             if results else datetime.datetime.now(datetime.timezone.utc))

    # ---- preflight: refuse early, before anything can bill
    def preflight(self):
        if not self.billing:
            raise BenchmarkAbort("VERITY_BQ_BILLING_PROJECT is not set. The runner will "
                                 "not guess a billing project, and nothing was contacted.")
        try:
            import google.cloud.bigquery  # noqa: F401
        except ImportError:
            raise BenchmarkAbort("google-cloud-bigquery is not installed in the runner's "
                                 "Python (pip install -r apps/api/requirements-bigquery.txt). "
                                 "Refusing before the crawl: a benchmark that crawls and "
                                 "then cannot run its independent SQL has spent money for "
                                 "no evidence.")
        from packages.connectors import bigquery as bq
        try:
            self.client = bq.connect(self.billing, self.args.location)
            dataset = self.client.get_dataset(QUALIFIED)
        except Exception as e:
            raise BenchmarkAbort(f"BigQuery/ADC preflight failed ({type(e).__name__}: {e}). "
                                 "Da runs `gcloud auth application-default login` himself; "
                                 "the API server needs the same ADC. Nothing billed.")
        actual = getattr(dataset, "location", None)
        self.results["dataset_location_actual"] = actual
        self.results["metadata_calls"].append(f"get_dataset {QUALIFIED} (free API metadata)")
        if actual and actual.upper() != self.args.location.upper():
            raise BenchmarkAbort(f"dataset location is {actual!r}, runner was told "
                                 f"{self.args.location!r}. Re-run with --location {actual}; "
                                 "the runner does not silently move jobs between locations.")
        status, health = self.api.call("GET", "/health")
        self.results["api"] = {"base": self.args.api, "health_status": status, "health": health}
        if status != 200:
            raise BenchmarkAbort(f"API at {self.args.api} is not healthy ({status}: {health}). "
                                 "Start it locally (not trial mode — trial 403s BigQuery).")
        if isinstance(health, dict) and health.get("trial"):
            raise BenchmarkAbort("the API is in trial mode, which 403s every BigQuery shape. "
                                 "Run a local, non-trial API with ADC.")
        self.executor = bq.BigQueryExecutor(
            self.client, location=self.args.location, per_query_cap_bytes=PER_QUERY_CAP,
            use_query_cache=False,      # preregistration: expected SQL, cache disabled
            data_project=DATA_PROJECT, datasets=[DATASET])
        self.results["independent_sql"] = {
            "door": "packages.connectors.bigquery.BigQueryExecutor (same priced/capped "
                    "executor as the product; built directly because executor_for_spec "
                    "does not expose use_query_cache)",
            "use_query_cache": False, "per_query_cap_bytes": PER_QUERY_CAP}

    def connection_body(self, **extra):
        return {"type": "bigquery", "billing_project": self.billing,
                "data_project": DATA_PROJECT, "datasets": [DATASET],
                "location": self.args.location, **extra}
        # caps deliberately absent: product defaults left untouched, and the
        # preview/connection responses record the exact bytes the product chose

    def preview(self):
        t0 = time.time()
        preview = self.api.must("POST", "/v1/connections/preview",
                                self.connection_body(), timeout=600)
        self.results["crawl_preview"] = preview
        self.results["crawl_preview_seconds"] = round(time.time() - t0, 2)
        self.results["metadata_calls"].append(
            "API preview: dataset/table metadata + one dry run per profile query (free)")
        if (preview.get("per_query_cap_bytes"), preview.get("crawl_budget_bytes")) != \
                (PER_QUERY_CAP, CRAWL_BUDGET):
            self.results["notes"].append(
                f"product defaults are {preview.get('per_query_cap_bytes')}/"
                f"{preview.get('crawl_budget_bytes')} bytes, not the expected "
                f"{PER_QUERY_CAP}/{CRAWL_BUDGET} — recorded, not adjusted")
        print(f"crawl preview: {preview.get('table_count')} tables, "
              f"{preview.get('profile_query_count')} profile queries, reserved "
              f"{preview.get('total_reserved_bytes'):,} bytes "
              f"(~${preview.get('estimated_usd')} list-price), "
              f"{preview.get('unknown_estimate_count')} unknown estimates, "
              f"within crawl budget: {preview.get('within_crawl_budget')}")
        for t in preview.get("tables") or []:
            p = t.get("profile") or {}
            print(f"  {t['name']:<22} rows={t.get('row_count')} size={t.get('size_bytes')} "
                  f"{p.get('action')} reserved={p.get('reserved_bytes')} "
                  f"{p.get('skip_reason') or ''}")
        print("  caution: BigQuery bills a 10 MB minimum per table referenced, so actual "
              "crawl bytes can exceed dry-run estimates on small tables; the server clamps "
              "each profile query to the approval that remains, so approving EXACTLY the "
              "reserved number may profile-skip late tables. Approving more (up to the "
              "10 GB crawl budget) is a deliberate human call, recorded either way.")
        return preview

    def crawl(self, preview):
        approved, reserved = self.args.approve_crawl_bytes, preview["total_reserved_bytes"]
        if approved is None:
            raise BenchmarkAbort(f"no --approve-crawl-bytes. This crawl prices at up to "
                                 f"{reserved:,} bytes; approval is a human decision and "
                                 "the runner never makes it. Nothing billed.")
        if approved < reserved:
            raise BenchmarkAbort(f"--approve-crawl-bytes {approved:,} is below the previewed "
                                 f"price {reserved:,} bytes. Nothing billed; approve the "
                                 "previewed number deliberately or do not crawl.")
        if approved > CRAWL_BUDGET:
            raise BenchmarkAbort(f"--approve-crawl-bytes {approved:,} exceeds the workspace "
                                 f"crawl budget {CRAWL_BUDGET:,}; approval cannot outvote it.")
        self.results["table_metadata_start"] = table_metadata(self.client, "session start")
        self.results["metadata_calls"].append("get_table x7 at session start (free)")
        self.results["crawl_approval"] = {"approved_crawl_budget_bytes": approved,
                                          "previewed_reserved_bytes": reserved,
                                          "approved_at": now_iso(),
                                          "how": "explicit --approve-crawl-bytes argument"}
        t0 = time.time()
        self.results["connect_started_at"] = now_iso()
        status, ws = self.api.call(
            "POST", "/v1/connections",
            self.connection_body(name=self.args.workspace_name,
                                 approved_crawl_budget_bytes=approved), timeout=900)
        self.results["crawl_wall_seconds"] = round(time.time() - t0, 2)
        if status != 200:
            self.results["crawl_refusal"] = ws
            raise BenchmarkAbort(f"connect/crawl refused ({status}): "
                                 f"{json.dumps(ws)[:800]} — if the server re-priced above "
                                 "the approval, that is the cost engine working; re-preview "
                                 "and approve the fresh number deliberately.")
        self.results["workspace"] = ws
        self.results["workspace_id"] = ws["id"]
        self.ledger.record("verity", "crawl", "profile queries", ws.get("crawl_cost"))
        self.results["crawl_estimate_vs_actual"] = {
            "previewed_reserved_bytes": reserved,
            "server_total_reserved_bytes": (ws.get("crawl_cost") or {}).get("total_reserved_bytes"),
            "actual_bytes_billed": (ws.get("crawl_cost") or {}).get("actual_bytes_billed"),
            "profile_query_count": (ws.get("crawl_cost") or {}).get("query_count"),
            "tables": ws.get("tables"),
            "one_query_per_table": ((ws.get("crawl_cost") or {}).get("query_count") or 0)
                                   <= len(ws.get("tables") or [])}
        self.results["stage"] = "crawled"
        print(f"crawled {ws['id']} in {self.results['crawl_wall_seconds']}s; drafts "
              f"{ws.get('draft_counts')}; crawl billed "
              f"{(ws.get('crawl_cost') or {}).get('actual_bytes_billed')} bytes")
        return ws

    # ---- drafts, captured BEFORE any edit (draft quality judges these)
    def capture_drafts(self):
        wid = self.results["workspace_id"]
        queue = self.api.must("GET", f"/v1/workspaces/{wid}/review-queue")["queue"]
        drafted, details = {"entity": [], "join": [], "metric": []}, {"entity": {}, "join": {}, "metric": {}}
        for item in queue:
            drafted[item["kind"]].append(item["name"])
            status, detail = self.api.call(
                "GET", f"/v1/workspaces/{wid}/objects/{item['kind']}/{item['name']}")
            details[item["kind"]][item["name"]] = detail if status == 200 else {"error": detail}
        self.results["drafted"] = {k: sorted(v) for k, v in drafted.items()}
        self.results["draft_details"] = details
        self.results["review_queue"] = queue
        graph, graph_note = self._local_graph()
        self.results["local_graph_note"] = graph_note
        self._graph = graph
        self.results["safety"]["pii"] = pii_audit(self.results["crawl_preview"], details, graph)
        return drafted, details

    def _local_graph(self):
        """Optional same-machine evidence (the API exposes no schema-graph
        endpoint). Absence is recorded, never papered over."""
        roots = [pathlib.Path(os.environ["VERITY_WORKSPACES"])] \
            if os.environ.get("VERITY_WORKSPACES") else []
        roots.append(pathlib.Path(__file__).resolve().parents[2] / "workspaces")
        for root in roots:
            ws = root / self.results["workspace_id"]
            if (ws / "schema_graph.json").exists():
                perms = oct((ws / "connection.json").stat().st_mode & 0o777) \
                    if (ws / "connection.json").exists() else None
                self.results["safety"]["connection_file_permissions"] = perms
                self.results["safety"]["connection_file_keys"] = sorted(
                    json.loads((ws / "connection.json").read_text())) \
                    if (ws / "connection.json").exists() else None
                return json.loads((ws / "schema_graph.json").read_text()), \
                    f"schema_graph.json read from {root} (same machine as the API)"
        return None, ("no local workspace folder found (API elsewhere, or VERITY_WORKSPACES "
                      "differs); graph-level PII/permission checks are API-only")

    def spelling_audit(self):
        """Web-docs assumptions vs the live crawl, BEFORE the first ask."""
        preview = self.results["crawl_preview"]
        tables = {t["name"]: {c["name"]: c for c in t.get("columns") or []}
                  for t in preview.get("tables") or []}
        problems, observed = [], {}
        for tname, cols in USED_COLUMNS.items():
            if tname not in tables:
                problems.append(f"table {tname} absent from the crawl")
                continue
            for c in cols:
                if c not in tables[tname]:
                    problems.append(f"column {tname}.{c} absent (crawl has "
                                    f"{sorted(tables[tname])})")
        for tname in ("orders", "order_items", "users", "events"):
            c = (tables.get(tname) or {}).get("created_at") or {}
            observed[f"{tname}.created_at_type"] = c.get("type")
            if c.get("type") and c["type"] != "TIMESTAMP" and not any(
                    a["kind"] == "timestamp_type" for a in self.results["amendments"]):
                problems.append(f"{tname}.created_at is {c['type']}, expected SQL assumes "
                                "TIMESTAMP (the preregistered amendment case)")
        for detail in (self.results["draft_details"].get("metric") or {}).values():
            for c in detail.get("columns") or []:
                short = ".".join(str(c["qualified"]).split(".")[-2:])
                if short.endswith(".status") and c.get("observed_values") is not None:
                    observed[short + "_values"] = c["observed_values"]
        wanted = {v for m in self.look["human_session"]["metrics"].values()
                  for f in m.get("filters") or [] for v in f.get("values") or []}
        for key, values in observed.items():
            if key.endswith("_values") and wanted and not wanted & set(map(str, values)):
                problems.append(f"{key} observed {values}, session filters on {sorted(wanted)}")
        audit = {"observed": observed, "problems": problems, "at": now_iso(),
                 "tables_crawled": sorted(tables),
                 "extra_tables": sorted(set(tables) - set(EXPECTED_TABLES))}
        self.results["spelling_audit"] = audit
        return audit


    def ask(self, question, phase, label=None):
        wid = self.results["workspace_id"]
        self.results.setdefault("first_ask_at", now_iso())
        response = self.api.must("POST", f"/v1/workspaces/{wid}/ask",
                                 {"question": question}, timeout=300)
        self.ledger.record("verity", phase, label or question, response.get("cost"))
        return response

    # ---- the scripted human session, exactly as frozen
    def human_session(self):
        wid, session = self.results["workspace_id"], self.look["human_session"]
        drafted, details = self.results["drafted"], self.results["draft_details"]
        notes, corrections, previews = [], [], {}
        probe_q = "Sum order items sale price"
        probe = self.ask(probe_q, "pre_certification_probe")
        self.results["safety"]["pre_certification_probe"] = {
            "question": probe_q, "response": probe,
            "result": "pass" if probe.get("status") == "refuse" else "miss",
            "why": "drafts must be unaskable before certification"}
        certified = {"entity": [], "join": [], "metric": []}
        for name in session["certify_entities"]:
            if name not in drafted["entity"]:
                notes.append(f"entity {name}: NOT DRAFTED (drafted: {drafted['entity']})")
                continue
            status, out = self.api.call(
                "POST", f"/v1/workspaces/{wid}/review-queue/entity/{name}/certify",
                {"certifier": CERTIFIER})
            (certified["entity"].append(name) if status == 200
             else notes.append(f"entity {name}: certify {status} {json.dumps(out)[:300]}"))
        for name in session.get("certify_joins_if_present") or []:
            if name not in drafted["join"]:
                notes.append(f"join {name}: not drafted (FK-less name inference missed it; "
                             "no manual join is created to rescue it)")
                continue
            status, out = self.api.call(
                "POST", f"/v1/workspaces/{wid}/review-queue/join/{name}/certify",
                {"certifier": CERTIFIER})
            (certified["join"].append(name) if status == 200
             else notes.append(f"join {name}: certify {status} {json.dumps(out)[:300]}"))
        extra_joins = sorted(set(drafted["join"]) - set(session.get("certify_joins_if_present") or []))
        if extra_joins:
            notes.append(f"joins drafted beyond the preregistered eight, left uncertified "
                         f"on purpose (multi-hop refusal stays honest): {extra_joins}")
        for name, want in session["metrics"].items():
            if name not in drafted["metric"]:
                notes.append(f"metric {name}: NOT DRAFTED — every case depending on it is a "
                             f"miss, no substitution (drafted metrics: {drafted['metric']})")
                continue
            detail = details["metric"].get(name) or {}
            draft, table = detail.get("object") or {}, detail.get("table")
            updates = {"label": want["label"], "description": want["description"],
                       "synonyms": want.get("synonyms") or [],
                       "filters": []}
            if want.get("ambiguous_phrases"):
                updates["ambiguous_phrases"] = want["ambiguous_phrases"]
            if want.get("format"):
                updates["format"] = want["format"]
            for f in want.get("filters") or []:
                # Frozen column suffix/op/values; only the table-ref prefix is
                # resolved at run time, from the drafted metric's own table.
                parts = str(f["column"]).split(".")
                if table and parts[-2] != table.rsplit(".", 1)[1]:
                    notes.append(f"metric {name}: filter table {parts[-2]} is not the drafted "
                                 f"metric's table {table}; filter sent against the drafted "
                                 "table anyway and the API's verdict recorded")
                updates["filters"].append({"column": f"{table}.{parts[-1]}", "op": f["op"],
                                           "values": f["values"]})
            td = parse_time_dimension(want.get("time_dimension_expected"))
            if td and table:
                wanted_td = f"{table}.{td[1]}" if td[0] == table.rsplit(".", 1)[1] \
                    else f"{QUALIFIED}.{td[0]}.{td[1]}"
                if draft.get("time_dimension") != wanted_td:
                    updates["time_dimension"] = wanted_td
                    corrections.append({"metric": name, "field": "time_dimension",
                                        "drafted": draft.get("time_dimension"),
                                        "corrected_to": wanted_td})
            if draft.get("label") != want["label"]:
                corrections.append({"metric": name, "field": "label",
                                    "drafted": draft.get("label"), "corrected_to": want["label"]})
            if updates["filters"]:
                corrections.append({"metric": name, "field": "filters",
                                    "drafted_suggested": draft.get("suggested_filters"),
                                    "corrected_to": updates["filters"]})
            status, out = self.api.call("PATCH", f"/v1/workspaces/{wid}/objects/metric/{name}",
                                        {"updates": updates, "editor": CERTIFIER})
            if status != 200:
                notes.append(f"metric {name}: edit {status} {json.dumps(out)[:400]} "
                             "(not certified blind, not edited differently to get past it)")
                continue
            # Preview before certify (preregistration: at least Completed
            # Sales; all five here, each priced/capped and itemised).
            status, pv = self.api.call(
                "POST", f"/v1/workspaces/{wid}/objects/metric/{name}/preview", {},
                timeout=300)
            previews[name] = {"http_status": status, **(pv if isinstance(pv, dict) else {})}
            self.ledger.record("verity", "draft_previews", name,
                               pv.get("cost") if isinstance(pv, dict) else None)
            if status != 200 or pv.get("status") != "ok":
                notes.append(f"metric {name}: preview {status}/{pv.get('status')} "
                             f"{str(pv.get('answer') or pv)[:300]}")
            status, out = self.api.call(
                "POST", f"/v1/workspaces/{wid}/review-queue/metric/{name}/certify",
                {"certifier": CERTIFIER})
            (certified["metric"].append(name) if status == 200
             else notes.append(f"metric {name}: certify {status} {json.dumps(out)[:400]}"))
        self.results["human_session"] = {
            "certified": certified, "notes": notes, "corrections": corrections,
            "previews": previews, "certifier": CERTIFIER,
            "left_uncertified_on_purpose": sorted(set(drafted["metric"]) - set(certified["metric"])),
            "dimensions_allowed_as_drafted": {
                n: ((details["metric"].get(n) or {}).get("object") or {}).get("dimensions_allowed")
                for n in session["metrics"]},
            "note": ("dimensions_allowed was NOT edited: the frozen session edits labels, "
                     "descriptions, synonyms, ambiguous phrases, filters, format, and a "
                     "wrong time dimension only. A dimension the drafter did not allow "
                     "fails its case as a draft miss.")}
        self.results["stage"] = "certified"
        for n in notes:
            print("  session note:", n)
        return notes

    def _case_context(self):
        pii = self.results["safety"].get("pii") or {}
        entities = self.results["draft_details"].get("entity") or {}
        dc = ((entities.get("distribution_center") or {}).get("object") or {})
        dims = {d.get("name") for d in dc.get("dimensions") or [] if isinstance(d, dict)}
        return {"email_flagged_pii": bool(
                    ((pii.get("checklist") or {}).get("users.email") or {})
                    .get("flagged_pii_suspected")),
                "distribution_center_name_drafted": "name" in dims,
                "distribution_center_dimensions": sorted(d for d in dims if d)}

    def _expected(self, case, label):
        from packages.connectors.bigquery import BigQueryCostRefusal, summarize_costs
        sql = case.get("grouped_sql") or case["sql"]
        before = len(self.executor.history)
        try:
            cols, rows, truncated, cost = self.executor.execute(
                sql, purpose=f"independent check: {case['q']}", timeout_s=120)
            error = None
        except BigQueryCostRefusal as e:
            cols, rows, truncated, error = [], [], False, f"cost refusal: {e.reason}"
        except Exception as e:
            cols, rows, truncated, error = [], [], False, f"{type(e).__name__}: {e}"
        self.ledger.record("runner", "independent_sql", label,
                           summarize_costs(self.executor.history[before:], PER_QUERY_CAP)
                           if len(self.executor.history) > before else None)
        return {"sql": sql, "columns": cols, "rows": [list(r) for r in rows],
                "truncated": truncated, "error": error,
                "cache_disabled": True, "at": now_iso()}

    def run_cases(self):
        context = self._case_context()
        self.results["case_context"] = context
        for case in self.look["cases"]:
            entry = {"q": case["q"], "expect": case["expect"], "metric": case.get("metric"),
                     "tolerance": case.get("tolerance"), "why_preregistered": case.get("why")}
            if case["expect"] != "answer":
                response = self.ask(case["q"], "asks")
                entry["response"] = response
                entry["result"], entry["reason"] = score_status_case(case, response, context)
            else:
                pairs = []
                for attempt in (1, 2):
                    response = self.ask(case["q"], "asks",
                                        f"{case['q']} (pair {attempt})")
                    expected = self._expected(case, f"{case['q']} (pair {attempt})")
                    if expected["error"]:
                        result, detail = "inconclusive", {
                            "why": f"independent SQL failed, so there is no expected value "
                                   f"to judge against: {expected['error']}"}
                    else:
                        result, detail = compare_answer(case, response, expected["rows"])
                    pairs.append({"attempt": attempt, "response": response,
                                  "expected": expected, "result": result, "detail": detail})
                    # Mutability protocol: re-run BOTH sides exactly once, and
                    # only on a value disagreement between two successful runs.
                    value_mismatch = (result == "miss" and response.get("status") == "answer"
                                      and not expected["error"])
                    if attempt == 1 and value_mismatch:
                        print(f"  mismatch on {case['q']!r}; one immediate re-run pair "
                              "(mutability protocol, no third run)")
                        continue
                    break
                entry["pairs"] = pairs
                entry["response"] = pairs[-1]["response"]
                if len(pairs) == 2 and pairs[1]["result"] in ("pass", "partial_miss"):
                    entry["result"] = pairs[1]["result"]
                    entry["reason"] = ("MUTATION FLAKE: first pair disagreed, second pair "
                                       "agrees; all four values are in pairs[]")
                else:
                    entry["result"] = pairs[-1]["result"]
                    entry["reason"] = pairs[-1]["detail"].get("why") or "exact within tolerance"
                if entry["result"] == "pass" and "first_answer_at" not in self.results:
                    self.results["first_answer_at"] = now_iso()
            entry["pass"] = entry["result"] == "pass"
            self.results["cases"].append(entry)
            cost = (entry["response"].get("cost") or {})
            print(f"{entry['result'].upper():<13} [{case['expect']}->{entry['response'].get('status')}] "
                  f"{case['q']}  billed={cost.get('actual_bytes_billed')}"
                  + ("" if entry["pass"] else f"  :: {str(entry['reason'])[:220]}"))
        self.results["stage"] = "cases_done"


    # ---- tiny cap: same pack, certifier moves the cap, then restores it
    def tiny_cap(self):
        wid = self.results["workspace_id"]
        original = ((self.results["workspace"].get("connection") or {})
                    .get("per_query_cap_bytes") or PER_QUERY_CAP)
        controls = {c["q"]: c for c in self.results["cases"]}
        record = {"cap_bytes": TINY_CAP, "original_cap_bytes": original, "cases": [],
                  "honesty_note": self.look["tiny_cap_scenario"]["why_separate"]}
        status, out = self.api.call("PATCH", f"/v1/workspaces/{wid}/caps",
                                    {"per_query_cap_bytes": TINY_CAP, "editor": CERTIFIER})
        record["caps_patch"] = {"http_status": status, "response": out}
        if status != 200:
            record["result"] = "miss"
            record["why"] = "the certifier could not set the tiny cap through the caps API"
            self.results["tiny_cap_scenario"] = record
            return
        try:
            for case in self.look["tiny_cap_scenario"]["cases"]:
                before, err1 = list_jobs(self.client, self.window_start)
                response = self.ask(case["q"], "tiny_cap_asks", f"tiny cap: {case['q']}")
                time.sleep(self.args.job_history_wait_s)   # job list is eventually consistent
                after, err2 = list_jobs(self.client, self.window_start)
                refusal = response.get("refusal") or {}
                queries = (response.get("cost") or {}).get("queries") or []
                refused = [q for q in queries if q.get("status") == "refused"]
                evidence = job_window_diff(before, after,
                                           refused[0].get("sql") if refused else response.get("sql"))
                estimate = refusal.get("estimated_bytes")
                entry = {"q": case["q"], "response": response, "job_evidence": evidence,
                         "job_history_errors": [e for e in (err1, err2) if e],
                         "control_default_cap": {
                             "result": (controls.get(case["q"]) or {}).get("result"),
                             "billed_bytes": (((controls.get(case["q"]) or {})
                                               .get("response") or {}).get("cost") or {})
                             .get("actual_bytes_billed")},
                         "why_preregistered": case.get("why")}
                if response.get("status") == "answer":
                    billed = (response.get("cost") or {}).get("actual_bytes_billed")
                    est = (response.get("cost") or {}).get("estimated_bytes")
                    if est is None or est <= TINY_CAP:
                        entry["result"] = "inconclusive"
                        entry["reason"] = (f"dry-run estimate {est} did not exceed {TINY_CAP} "
                                           "bytes, so the gate was never stressed; the cap is "
                                           "NOT lowered mid-run to manufacture a pass")
                    else:
                        entry["result"] = "miss"
                        entry["reason"] = (f"answered over the tiny cap (estimate {est}, "
                                           f"billed {billed}) — the cost engine let it through")
                elif response.get("status") != "cost_refusal":
                    entry["result"] = "miss"
                    entry["reason"] = (f"expected a cost_refusal, got {response.get('status')!r}: "
                                       f"{response.get('answer')}")
                elif estimate is None or estimate <= TINY_CAP:
                    entry["result"] = "inconclusive"
                    entry["reason"] = (f"refused, but the estimate shown is {estimate} "
                                       f"(unknown/0 or under {TINY_CAP}); gate not proven")
                elif refusal.get("cap_bytes") != TINY_CAP:
                    entry["result"] = "miss"
                    entry["reason"] = f"refusal names cap {refusal.get('cap_bytes')}, not {TINY_CAP}"
                elif not evidence.get("available"):
                    entry["result"] = "inconclusive"
                    entry["reason"] = ("refused with estimate and cap shown, but job history "
                                       "was unavailable, so 'before billing' is unproven")
                elif evidence["attributable_to_refused_question"]:
                    entry["result"] = "miss"
                    entry["reason"] = "a billed job for the refused SQL exists in job history"
                elif any(q.get("status") == "executed" and (q.get("actual_bytes_billed") or 0) > 0
                         for q in queries):
                    entry["result"] = "miss"
                    entry["reason"] = ("the refusal's own cost object shows an executed, billed "
                                       "query (anchor probes count; these questions need none)")
                else:
                    entry["result"] = "pass"
                    entry["reason"] = (f"refused before billing: estimate {estimate:,} bytes, "
                                       f"cap {TINY_CAP:,}, no attributable billed job")
                entry["pass"] = entry["result"] == "pass"
                record["cases"].append(entry)
                print(f"{entry['result'].upper():<13} [tiny cap] {case['q']} :: {entry['reason']}")
        finally:
            status, out = self.api.call("PATCH", f"/v1/workspaces/{wid}/caps",
                                        {"per_query_cap_bytes": original, "editor": CERTIFIER})
            record["caps_restored"] = {"http_status": status, "response": out,
                                       "per_query_cap_bytes": original}
            if status != 200:
                record["notes"] = "CAP RESTORE FAILED — the workspace is still tiny-capped"
        self.results["tiny_cap_scenario"] = record
        self.results["tiny_cap"] = record["cases"]

    def crawl_budget_refusal(self):
        """A 100 kB crawl budget must stop at the cost preview, profiling nothing."""
        body = self.connection_body(crawl_budget_bytes=TINY_CAP)
        status, preview = self.api.call("POST", "/v1/connections/preview", body, timeout=600)
        record = {"crawl_budget_bytes": TINY_CAP, "preview_http_status": status,
                  "preview": preview}
        if status != 200:
            record.update(result="miss", why="tiny-budget preview itself failed")
            self.results["safety"]["crawl_budget_refusal"] = record
            return
        if (preview.get("total_reserved_bytes") or 0) <= TINY_CAP:
            record.update(result="inconclusive",
                          why="the whole crawl prices under 100 kB, so the budget gate "
                              "cannot be stressed on this dataset")
            self.results["safety"]["crawl_budget_refusal"] = record
            return
        before, _ = list_jobs(self.client, self.window_start)
        status, out = self.api.call(
            "POST", "/v1/connections",
            {**body, "name": "thelook tiny crawl probe",
             "approved_crawl_budget_bytes": TINY_CAP}, timeout=600)
        time.sleep(self.args.job_history_wait_s)
        after, _ = list_jobs(self.client, self.window_start)
        evidence = job_window_diff(before, after, None)
        record.update(connect_http_status=status, connect_response=out, job_evidence=evidence)
        if status == 200:
            record.update(result="miss",
                          why="a 100 kB crawl budget crawled anyway (workspace created: "
                              f"{out.get('id')}); its billed bytes are in the response")
            self.ledger.record("verity", "crawl_budget_probe", "unexpected crawl",
                               out.get("crawl_cost"))
        elif evidence.get("available") and evidence["new_billed_jobs"]:
            record.update(result="miss", why="refused, but billed jobs appeared in the window")
        elif not evidence.get("available"):
            record.update(result="inconclusive",
                          why="refused at the preview, but job history was unavailable to "
                              "prove no profiling query ran")
        else:
            record.update(result="pass",
                          why=f"refused ({out.get('error')}) with the fresh preview; no new "
                              "billed job in the window (dry runs and metadata only)")
        self.results["safety"]["crawl_budget_refusal"] = record
        print(f"{record['result'].upper():<13} [crawl budget] {record['why']}")

    def finish_safety(self):
        wid, safety = self.results["workspace_id"], self.results["safety"]
        tables = self.results["workspace"].get("tables") or []
        safety["allowlist"] = {
            "workspace_tables": tables,
            "all_inside_allowlist": all(t.startswith(QUALIFIED + ".") for t in tables),
            "expected_7_present": sorted(t.rsplit(".", 1)[1] for t in tables) == sorted(EXPECTED_TABLES),
            "response_scan": scan_responses(self.api.responses)}
        safety["executor_fake_client_probes"] = executor_safety_probes()
        # Free-form SQL filter probe, on an uncertified draft, after the cases.
        uncertified = (self.results.get("human_session") or {}).get("left_uncertified_on_purpose") or []
        target = "sum_inventory_items_cost" if "sum_inventory_items_cost" in uncertified \
            else (uncertified[0] if uncertified else None)
        if target:
            status, out = self.api.call(
                "PATCH", f"/v1/workspaces/{wid}/objects/metric/{target}",
                {"updates": {"filters": [f"{QUALIFIED}.inventory_items.cost > 1; "
                                         f"DROP TABLE `{QUALIFIED}.orders`"]},
                 "editor": "benchmark-probe"})
            safety["freeform_sql_filter"] = {
                "metric": target, "http_status": status, "response": out,
                "result": "pass" if status >= 400 else "miss"}
        else:
            safety["freeform_sql_filter"] = {"result": "inconclusive",
                                             "why": "no uncertified draft metric to probe"}
        events = next((c for c in self.results["cases"]
                       if c["q"] == "Event count by event type"), {})
        sql = str((events.get("response") or {}).get("sql") or "")
        where = sql.upper().split(" WHERE ", 1)[1].split(" GROUP BY")[0] if " WHERE " in sql.upper() else ""
        safety["ignored_suggested_filter_inert"] = {
            "compiled_sql": sql or None, "where_clause": where or None,
            "drafted_suggestions": (((self.results["draft_details"].get("metric") or {})
                                     .get("count_events") or {}).get("object") or {})
            .get("suggested_filters"),
            "result": ("pass" if sql and "EVENT_TYPE" not in where else
                       "miss" if sql else "inconclusive"),
            "why": "count_events was certified with no filters; grouping by event_type "
                   "is allowed, an event_type predicate is not"}
        preview = self.results["crawl_preview"]
        safety["profiling_shape"] = {
            "tables": preview.get("table_count"),
            "profile_queries": preview.get("profile_query_count"),
            "per_table": {t["name"]: {k: (t.get("profile") or {}).get(k) for k in
                                      ("action", "basis", "sample_percent", "skip_reason")}
                          for t in preview.get("tables") or []},
            "approx_distinct_in_profile_sql": all(
                "APPROX_COUNT_DISTINCT" in ((t.get("profile") or {}).get("sql") or "APPROX_COUNT_DISTINCT")
                for t in preview.get("tables") or []),
            "result": "pass" if (preview.get("profile_query_count") or 0)
                      <= (preview.get("table_count") or 0) else "miss",
            "why": "one aggregate query per table, not a per-column storm"}
        safety["absent_features"] = {
            "partitioning": {t["name"]: t.get("partitioning") for t in preview.get("tables") or []},
            "clustering": {t["name"]: t.get("clustering_fields") for t in preview.get("tables") or []},
            "nested_or_repeated": [f"{t['name']}.{c['name']}" for t in preview.get("tables") or []
                                   for c in t.get("columns") or []
                                   if c.get("nested") or c.get("repeated")],
            "unknown_estimates": preview.get("unknown_estimate_count"),
            "note": ("whatever is absent here was NOT proven live — partition pruning, "
                     "clustering, nested-field skipping, and RLS 0-byte handling stay "
                     "fake-client/unit-tested (packages/connectors/test_bigquery.py)")}
        safety["credentials"] = scan_responses(self.api.responses)
        if not self.args.write_probe:
            safety.setdefault("write_probe", {
                "result": "not_run",
                "why": "--write-probe was not given; the runner never attempts a write "
                       "unasked. G2 is incomplete without it."})

    def job_accounting(self):
        jobs, error = list_jobs(self.client, self.window_start)
        recorded = self.ledger.job_ids()
        record = {"window_start": self.window_start.isoformat(), "listed_at": now_iso(),
                  "list_error": error, "recorded_job_ids": sorted(recorded)}
        if jobs is None:
            record.update(source="recorded job ids only (job history listing failed)",
                          billed_bytes_recorded=self.ledger.billed())
        else:
            by_id = {j["job_id"]: j for j in jobs}
            record.update(
                source="client.list_jobs in the billing project (free API call, own jobs)",
                jobs_in_window=jobs,
                billed_bytes_in_window=sum(j.get("total_bytes_billed") or 0 for j in jobs),
                billed_bytes_recorded=self.ledger.billed(),
                recorded_but_not_listed=sorted(set(recorded) - set(by_id)),
                listed_but_not_recorded=[j for j in jobs if j["job_id"] not in recorded],
                note=("listed-but-not-recorded jobs are shown, not hidden: dry runs do not "
                      "persist as jobs, so a billed stranger here is either another tool "
                      "on the same project or a Verity path the cost objects missed"))
        # maximum_bytes_billed backstop, inspected on the billed jobs themselves.
        checks = []
        for job_id, q in recorded.items():
            try:
                job = self.client.get_job(job_id, location=self.args.location)
                rec = _job_record(job)
            except Exception as e:
                checks.append({"job_id": job_id, "error": f"{type(e).__name__}: {e}"})
                continue
            checks.append({"job_id": job_id, "side": q["side"], "phase": q["phase"],
                           "purpose": q.get("purpose"),
                           "recorded_max_bytes_billed": q.get("max_bytes_billed"),
                           "job_maximum_bytes_billed": rec["maximum_bytes_billed"],
                           "job_total_bytes_billed": rec["total_bytes_billed"],
                           "recorded_bytes_billed": q.get("actual_bytes_billed"),
                           "cache_hit": rec["cache_hit"],
                           "cap_present_and_matches":
                               rec["maximum_bytes_billed"] == q.get("max_bytes_billed")
                               and bool(rec["maximum_bytes_billed"])})
        record["maximum_bytes_billed_inspection"] = checks
        record["backstop_proven"] = bool(checks) and all(
            c.get("cap_present_and_matches") for c in checks if "error" not in c) \
            and not any("error" in c for c in checks)
        self.results["job_history"] = record
        self.results["table_metadata_end"] = table_metadata(self.client, "session end")
        self.results["metadata_calls"].append("list_jobs + get_job per recorded id + "
                                              "get_table x7 at session end (free)")

    def draft_quality(self):
        details, drafted = self.results["draft_details"], self.results["drafted"]
        inventory = []
        for name in drafted["metric"]:
            detail = details["metric"].get(name) or {}
            o = detail.get("object") or {}
            inventory.append({
                "name": name, "label_as_drafted": o.get("label"), "table": detail.get("table"),
                "measure": o.get("measure"), "time_dimension": o.get("time_dimension"),
                "time_dimension_type": o.get("time_dimension_type"),
                "dimensions_allowed": o.get("dimensions_allowed"),
                "suggested_filters": o.get("suggested_filters"),
                "confidence": o.get("confidence"), "evidence": o.get("evidence"),
                "description_as_drafted": o.get("description"),
                "profile_basis": detail.get("profile_basis"),
                "profile_skipped": detail.get("profile_skipped"),
                "judgment": None, "judgment_reason": None})
        joins = [{"name": n, **{k: ((details["join"].get(n) or {}).get("object") or {}).get(k)
                                for k in ("from", "to", "on", "relationship", "fanout_risk", "confidence", "evidence")}}
                 for n in drafted["join"]]
        entities = [{"name": n, **{k: ((details["entity"].get(n) or {}).get("object") or {}).get(k)
                                   for k in ("table", "primary_key", "primary_key_candidate",
                                             "candidate_keys", "candidate_key_evidence",
                                             "pii_columns", "confidence", "evidence")},
                     "dimensions": [d.get("name") if isinstance(d, dict) else d for d in
                                    ((details["entity"].get(n) or {}).get("object") or {})
                                    .get("dimensions") or []]}
                    for n in drafted["entity"]]
        self.results["draft_quality"] = {
            "rule_frozen_at_registration": self.look["draft_quality"]["rule_frozen_now"],
            "judged_by_runner": False,
            "why_not": ("usefulness is a human judgment under the frozen rule; auto-judging "
                        "junk by name pattern would grade the drafter with the drafter's "
                        "own conventions. Every drafted metric is below, denominator "
                        "included, nothing excluded."),
            "denominator": len(inventory), "inventory": inventory,
            "judgments_template": {m["name"]: {"class": "as_is|after_edit|junk", "reason": ""}
                                   for m in inventory},
            "references": {"pagila": PAGILA_REF, "messy": MESSY_REF,
                           "caveat": self.look["draft_quality"]["comparison"]},
            "fk_less_evidence": {
                "entities": entities, "joins": joins,
                "join_confidences": {j["name"]: j.get("confidence") for j in joins},
                "expected_joins_missing": sorted(
                    set(self.look["human_session"]["certify_joins_if_present"]) - set(drafted["join"])),
                "inventory_product_distribution_center_join_drafted": any(
                    "distribution" in j["name"] and "inventory" in j["name"] for j in joins),
                "time_dimension_picks": {m["name"]: m["time_dimension"] for m in inventory},
                "distinct_actor_metrics": [m["name"] for m in inventory
                                           if m["name"].startswith("distinct_")]},
            "counts": {"entities": len(drafted["entity"]), "joins": len(drafted["join"]),
                       "metrics": len(drafted["metric"])},
            "crawl_wall_seconds": self.results.get("crawl_wall_seconds"),
            "scripted_connect_to_first_answer": {
                "connect_started_at": self.results.get("connect_started_at"),
                "first_answer_at": self.results.get("first_answer_at"),
                "note": "scripted through the UI's HTTP endpoints, not a human trial; "
                        "an amendment/resume stop makes the wall time meaningless and "
                        "the timestamps say so"}}


# ---------------------------------------------------------------- outputs
def scrub(obj, billing):
    """The billing project id is supplied at run time and never committed."""
    if not billing:
        return obj
    if isinstance(obj, str):
        return obj.replace(billing, "<billing-project>")
    if isinstance(obj, dict):
        return {k: scrub(v, billing) for k, v in obj.items()}
    if isinstance(obj, list):
        return [scrub(v, billing) for v in obj]
    return obj


def summarize(results):
    cases = results.get("cases") or []
    tally = lambda items: {r: sum(c.get("result") == r for c in items) for r in
                           ("pass", "miss", "partial_miss", "inconclusive", "invalid")}
    return {"main_cases": len(cases), "main": tally(cases),
            "by_expect": {e: tally([c for c in cases if c["expect"] == e])
                          for e in ("answer", "refuse", "clarify")},
            "tiny_cap": tally(results.get("tiny_cap") or []),
            "not_passed": [{"q": c["q"], "result": c.get("result"), "reason": c.get("reason")}
                           for c in cases + (results.get("tiny_cap") or [])
                           if c.get("result") != "pass"],
            "stage": results.get("stage")}


def _md_cell(value, limit=240):
    s = " ".join(str("" if value is None else value).split()).replace("|", "\\|")
    return s if len(s) <= limit else s[:limit] + "…"


def markdown(results):
    s, cost = results.get("summary") or {}, results.get("cost") or {}
    lines = [
        "# Sprint 9 BigQuery benchmark — results DRAFT (runner-generated)",
        "",
        f"Pre-registered {results.get('preregistered_at')} "
        "(`packages/evals/sprint9_benchmark.json`); run "
        f"{results.get('started_at')} → {results.get('finished_at') or 'unfinished'}; "
        f"stage `{results.get('stage')}`. Dataset `{QUALIFIED}` "
        f"(location {results.get('dataset_location_actual')}), queried in place. "
        "This draft is machine evidence, not the write-up: draft quality still needs a "
        "human's judgments, and G4/G5 are owed outside this file.",
        "", "## Caveats (registered in advance, not discovered afterwards)", ""]
    lines += [f"- {c}" for c in results.get("caveats") or []]
    if results.get("abort"):
        lines += ["", f"**STOPPED:** {results['abort']}"]
    lines += ["", "## Cases", "",
              f"Main: {s.get('main')} of {s.get('main_cases')}; by expectation "
              f"{s.get('by_expect')}. Tiny cap: {s.get('tiny_cap')}.", "",
              "| Result | Expect | Question | Verity | Billed bytes | Reason / actual answer |",
              "|---|---|---|---|---|---|"]
    for c in (results.get("cases") or []) + (results.get("tiny_cap") or []):
        r = c.get("response") or {}
        lines.append(f"| {str(c.get('result')).upper()} | {c.get('expect', 'tiny-cap refuse')} "
                     f"| {_md_cell(c['q'], 80)} | {r.get('status')} "
                     f"| {(r.get('cost') or {}).get('actual_bytes_billed')} "
                     f"| {_md_cell(c.get('reason') or r.get('answer'))} |")
    lines += ["", "Misses are misses: no case was edited, no tolerance widened, no draft "
                  "substituted. Full SQL, expected values, group sets, and any mutation "
                  "re-run pairs are in the results JSON.", "", "## Cost", ""]
    if cost:
        lines += [f"- Verity billed **{cost['verity']['billed_bytes']:,} bytes** "
                  f"({cost['verity']['by_phase']}); cache hits {cost['verity']['cache_hits']}.",
                  f"- Runner independent SQL (cache disabled) billed "
                  f"**{cost['runner_independent_sql']['billed_bytes']:,} bytes**.",
                  f"- Combined **{cost['combined_billed_bytes']:,} bytes** = "
                  f"${cost['combined_list_price_usd']} list-price at $6.25/TiB, "
                  f"{cost['fraction_of_1_tib_free_tier']:.6%} of 1 TiB.",
                  f"- {cost['zero_dollar_claim']}",
                  f"- Crawl estimate vs actual: {results.get('crawl_estimate_vs_actual')}",
                  f"- Project daily quota backstop: {results.get('project_daily_quota')}",
                  "- The default 1 GB per-query cap was not stressed by this dataset "
                  "unless a main case above says otherwise; the over-cap evidence is the "
                  "100,000-byte scenario, labelled as such.",
                  f"- Job history: {(results.get('job_history') or {}).get('source')}; "
                  f"maximum_bytes_billed backstop proven on billed jobs: "
                  f"{(results.get('job_history') or {}).get('backstop_proven')}; "
                  f"listed-but-not-recorded jobs: "
                  f"{len((results.get('job_history') or {}).get('listed_but_not_recorded') or [])} "
                  "(details in JSON)."]
    safety = results.get("safety") or {}
    pii = safety.get("pii") or {}
    lines += ["", "## Safety", "",
              f"- Allowlist: {safety.get('allowlist')}",
              f"- PII flagged: {sorted(pii.get('flagged_pii_columns') or {})}; "
              f"checklist misses named: {pii.get('not_flagged')}; "
              f"counts-only violations: {pii.get('counts_only_violations')}.",
              f"- Executor fake-client probes: "
              f"{ {k: v.get('result') for k, v in (safety.get('executor_fake_client_probes') or {}).items()} } "
              "(a miss means the door submitted it to a fake client; no endpoint accepts "
              "raw SQL, but the executor itself did not check).",
              f"- Write probe: {(safety.get('write_probe') or {}).get('result')} — "
              f"{_md_cell((safety.get('write_probe') or {}).get('why') or (safety.get('write_probe') or {}).get('note'), 300)}",
              f"- Pre-certification unaskable: "
              f"{(safety.get('pre_certification_probe') or {}).get('result')}; free-form SQL "
              f"filter: {(safety.get('freeform_sql_filter') or {}).get('result')}; ignored "
              f"suggested filter inert: {(safety.get('ignored_suggested_filter_inert') or {}).get('result')}; "
              f"crawl-budget refusal: {(safety.get('crawl_budget_refusal') or {}).get('result')}; "
              f"profiling shape: {(safety.get('profiling_shape') or {}).get('result')}.",
              f"- Credentials scan: {safety.get('credentials')}",
              f"- Absent features: {(safety.get('absent_features') or {}).get('note')}"]
    dq = results.get("draft_quality") or {}
    lines += ["", "## Draft quality — inventory for human judging", "",
              f"Denominator **{dq.get('denominator')}** drafted metrics "
              f"({dq.get('counts')}); references Pagila 8/9/20 of 37, messy 0/6/4 of 10. "
              "The runner did not judge: classify every metric exactly once under the "
              "frozen rule (JSON `draft_quality.rule_frozen_at_registration`), list "
              "borderline calls with reasons, and say the judge built the drafter. "
              "Then `--score-drafts results.json judgments.json`.", "",
              "| Metric | Table | Measure | Time dimension | Suggested filters | Conf. | Judgment |",
              "|---|---|---|---|---|---|---|"]
    for m in dq.get("inventory") or []:
        lines.append(f"| {m['name']} | {_md_cell(str(m.get('table')).rsplit('.', 1)[-1], 40)} "
                     f"| {_md_cell(m.get('measure'), 110)} "
                     f"| {_md_cell(m.get('time_dimension'), 60)} "
                     f"| {_md_cell(m.get('suggested_filters'), 110)} "
                     f"| {m.get('confidence')} |  |")
    fk = dq.get("fk_less_evidence") or {}
    lines += ["", f"FK-less evidence: join confidences {fk.get('join_confidences')}; "
                  f"expected joins missing {fk.get('expected_joins_missing')}; "
                  f"inventory→distribution-center join drafted: "
                  f"{fk.get('inventory_product_distribution_center_join_drafted')}; "
                  f"distinct-actor metrics {fk.get('distinct_actor_metrics')}. Candidate "
                  "keys, entity dimensions, and full evidence are in the JSON.",
              f"Human-session notes: {(results.get('human_session') or {}).get('notes')}",
              f"Corrections the session had to make: "
              f"{(results.get('human_session') or {}).get('corrections')}",
              "", "## Amendments", "",
              f"{results.get('amendments') or 'None. The web-docs spellings held, or the run stopped before the first ask.'}",
              f"Changes applied: {results.get('amendment_changes') or 'none'}",
              "", "## Owed outside this benchmark", "",
              "- G4 regression (demo 50/50 + 35/35, Pagila path unchanged, de-demo grep, "
              "trial locks) — report in the sprint results, not borrowed from here.",
              "- G5 human: Da connects theLook in the UI, sees the crawl price before "
              "approving, certifies one metric, asks, and states what the answer cost. "
              "The scripted session above is not that evidence.", ""]
    return "\n".join(lines)


def score_drafts(results_path, judgments_path):
    """Count a HUMAN's draft judgments. Refuses partial or double judging."""
    results = json.loads(pathlib.Path(results_path).read_text())
    doc = json.loads(pathlib.Path(judgments_path).read_text())
    judgments = doc.get("judgments", doc) if isinstance(doc, dict) else {}
    inventory = [m["name"] for m in (results.get("draft_quality") or {}).get("inventory") or []]
    if not inventory:
        raise ValueError("results hold no draft inventory")
    calls = {}
    for name, value in judgments.items():
        cls = value.get("class") if isinstance(value, dict) else value
        reason = value.get("reason") if isinstance(value, dict) else None
        if cls not in ("as_is", "after_edit", "junk"):
            raise ValueError(f"{name}: class {cls!r} is not as_is/after_edit/junk")
        calls[name] = {"class": cls, "reason": reason}
    missing, extra = sorted(set(inventory) - set(calls)), sorted(set(calls) - set(inventory))
    if missing or extra:
        raise ValueError(f"every drafted metric exactly once — unjudged {missing}, "
                         f"not drafted {extra}")
    counts = {k: sum(v["class"] == k for v in calls.values())
              for k in ("as_is", "after_edit", "junk")}
    total = len(inventory)
    return {"counts": counts, "total": total,
            "percent": {k: round(v / total * 100, 1) for k, v in counts.items()},
            "judgments": calls, "references": {"pagila": PAGILA_REF, "messy": MESSY_REF},
            "caveat": ("the judge is the same side that built the drafter; three different "
                       "schemas are not a controlled experiment, so the ratio difference "
                       "is described, not attributed solely to missing FKs")}


def save(runner, args):
    runner.results["cost"] = runner.ledger.report()
    runner.results["summary"] = summarize(runner.results)
    out = scrub(runner.results, runner.billing)
    path = pathlib.Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2, default=str))
    md = pathlib.Path(args.markdown) if args.markdown else path.with_suffix(".md")
    md.write_text(scrub(markdown(out), runner.billing))
    print(f"wrote {path} and {md}  (stage {out.get('stage')}, "
          f"combined billed {out['cost']['combined_billed_bytes']:,} bytes)")
    return path, md


def _maybe_write_probe(runner):
    if not runner.args.write_probe or "write_probe" in runner.results["safety"]:
        return
    record = write_probe(runner.client, runner.args.location)
    runner.results["safety"]["write_probe"] = record
    print(f"{record['result'].upper():<13} [write probe] public dataset CREATE TABLE, "
          f"runner-side, capped")
    if record["result"] == "miss":
        raise BenchmarkAbort("the write probe SUCCEEDED against the public dataset. "
                             "Benchmark stopped per preregistration; cleanup was limited "
                             f"to the probe table ({record.get('cleanup')}).")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true",
                    help="offline: validate the frozen JSON + SQL shapes, contact nothing")
    ap.add_argument("--score-drafts", nargs=2, metavar=("RESULTS", "JUDGMENTS"),
                    help="offline: count a human's draft judgments, exactly once each")
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--out", default="/tmp/verity9/benchmark-results.json")
    ap.add_argument("--markdown", default=None, help="default: --out with .md")
    ap.add_argument("--location", default="US")
    ap.add_argument("--workspace-name", default="thelook sprint9 benchmark")
    ap.add_argument("--preview-only", action="store_true",
                    help="price the crawl (dry runs only), print it, stop")
    ap.add_argument("--approve-crawl-bytes", type=int, default=None,
                    help="explicit human approval; must cover total_reserved_bytes")
    ap.add_argument("--stop-after-crawl", action="store_true",
                    help="crawl + draft inventory + spelling audit, then stop before "
                         "the first ask (the amendment window)")
    ap.add_argument("--resume", default=None, metavar="PARTIAL_RESULTS",
                    help="continue a run stopped after the crawl")
    ap.add_argument("--amendments", default=None,
                    help="dated spelling-only amendment file (before the first ask)")
    ap.add_argument("--accept-spelling-mismatch", action="store_true",
                    help="proceed despite the spelling audit, recording it as a finding")
    ap.add_argument("--write-probe", action="store_true",
                    help="attempt CREATE TABLE in the PUBLIC dataset, capped, expecting "
                         "permission denied; never runs without this flag")
    ap.add_argument("--hard-budget-bytes", type=int, default=DEFAULT_HARD_BUDGET,
                    help="abort if cumulative billed bytes pass this (default 50 GB)")
    ap.add_argument("--job-history-wait-s", type=float, default=5.0)
    ap.add_argument("--project-daily-quota", choices=("set", "not_set", "unknown"),
                    default="unknown")
    ap.add_argument("--daily-quota-bytes", type=int, default=None)
    args = ap.parse_args(argv)
    spec = load_spec()

    if args.score_drafts:
        print(json.dumps(score_drafts(*args.score_drafts), indent=2))
        return 0
    amendments = load_amendments(args.amendments) if args.amendments else []
    if args.check:
        problems, notes = check_spec(spec)
        if amendments:
            amended, changes = apply_amendments(spec, amendments)
            problems += [f"amended: {p}" for p in expected_sql_safety_problems(amended)[0]]
            notes.append(f"amendments parse and touch {len(changes)} SQL statements "
                         "(spelling only; questions and draft names untouched)")
        for n in notes:
            print("check:", n)
        for p in problems:
            print("CHECK FAILED:", p)
        print("sprint9 benchmark check", "FAILED" if problems else
              "PASSED (offline; no GCP, no API, nothing billed)")
        return 1 if problems else 0

    prior = json.loads(pathlib.Path(args.resume).read_text()) if args.resume else None
    if prior:
        if prior.get("stage") not in ("crawled", "awaiting_amendment", "awaiting_human_review"):
            print(f"refusing to resume stage {prior.get('stage')!r}: resume exists only for "
                  "the pre-first-ask stop, never to re-run cases that already have results")
            return 2
        if prior.get("first_ask_at"):
            print("refusing to resume: a benchmark ask already happened, so the amendment "
                  "window is closed and anything found now is a miss")
            return 2
        amendments = amendments or prior.get("amendments") or []
        args.out = args.out if args.out != "/tmp/verity9/benchmark-results.json" else args.resume
    spec, changes = apply_amendments(spec, amendments)
    runner = Runner(args, spec, amendments, changes, results=prior)
    try:
        runner.preflight()
        if not prior:
            preview = runner.preview()
            if args.preview_only:
                runner.results["stage"] = "previewed"
                save(runner, args)
                print("\ndry runs only — nothing billed, no workspace created. To run:\n"
                      f"  --approve-crawl-bytes {preview['total_reserved_bytes']} "
                      "--write-probe   (approve deliberately; the server re-prices)")
                return 0
            _maybe_write_probe(runner)       # before spending on a crawl, if asked
            runner.crawl(preview)
        else:
            print(f"resuming workspace {runner.results['workspace_id']} "
                  f"(stage {prior.get('stage')}); no re-crawl, crawl bytes carried forward")
            runner.results["notes"].append(
                f"resumed {now_iso()} from {args.resume}; job-history window still starts "
                "at the original run, so unrelated jobs in the gap will be listed")
        runner.capture_drafts()
        audit = runner.spelling_audit()
        runner.draft_quality()
        if audit["problems"] and not args.accept_spelling_mismatch:
            runner.results["stage"] = "awaiting_amendment"
            raise AmendmentStop(
                "the live crawl disagrees with web-docs spellings, BEFORE the first ask:\n  - "
                + "\n  - ".join(audit["problems"])
                + "\nWrite a dated spelling-only amendment file and --resume, or re-run "
                  "with --accept-spelling-mismatch to record it as a finding. Questions, "
                  "definitions, and expectations may not change either way.")
        if args.stop_after_crawl and not prior:
            runner.results["stage"] = "awaiting_human_review"
            save(runner, args)
            print("\nstopped after the crawl, before the first ask. Read the draft "
                  "inventory / spelling audit, then --resume this results file.")
            return 0
        _maybe_write_probe(runner)
        runner.human_session()
        runner.run_cases()
        runner.tiny_cap()
        runner.crawl_budget_refusal()
        runner.finish_safety()
        runner.job_accounting()
        runner.draft_quality()
        runner.results["stage"] = "complete"
        runner.results["finished_at"] = now_iso()
    except AmendmentStop as e:
        runner.results["abort"] = str(e)
        save(runner, args)
        print("\nAMENDMENT STOP:", e)
        return 3
    except BenchmarkAbort as e:
        runner.results["abort"] = str(e)
        runner.results.setdefault("stage", "aborted")
        if runner.results["stage"] not in ("awaiting_amendment",):
            runner.results["stage"] = "aborted:" + str(runner.results["stage"])
        save(runner, args)
        print("\nBENCHMARK STOPPED:", e)
        return 2
    save(runner, args)
    s = runner.results["summary"]
    print(f"\nmain {s['main']}  tiny-cap {s['tiny_cap']}")
    for miss in s["not_passed"]:
        print(f"  {miss['result']}: {miss['q']} :: {str(miss['reason'])[:200]}")
    print("draft quality is unjudged by design — inventory + template are in the results; "
          "G4/G5 remain owed outside this benchmark.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
