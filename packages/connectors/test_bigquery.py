"""Sprint 9 BigQuery tests — fake client, no GCP, no credentials, and no
google-cloud-bigquery import (asserted): CI must keep this contract honest
without a cloud account.

Covered: the cost engine (dry run before execution, over-cap refusal with NO
execution, maximum_bytes_billed always set, 0-byte dry run = unknown but still
capped, BigQuery's own cap rejection, actual bytes recorded), the SQL safety
door (DML/DDL/scripting/multi-statement and unallowlisted or unqualified
tables refused with zero client calls; CTEs, keyword-bearing strings and
column names still run), the crawl
(allowlist invisibility, views/matview kinds, partitioning/clustering,
nested/repeated skipped, PII counts-only in the SQL itself, ONE profile query
per table, TABLESAMPLE basis, profile_skipped honesty, candidate keys),
preview/approval (nothing created, server re-prices, approval and budget both
enforced), the dialect (backticked qualified tables, aliases, typed time
literals, grains, filter escaping, one-hop joins, partition cost warnings),
and the whole API loop (preview -> approve -> connect -> edit -> preview with
cost -> certify -> ask with cost -> over-cap cost_refusal -> trial 403).
Run: python3 -m packages.connectors.test_bigquery"""
import datetime, json, os, pathlib, re, stat, sys, tempfile
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
for k in ("VERITY_TRIAL", "VERITY_API_KEY", "VERITY_STATE_SYNC"):
    os.environ.pop(k, None)

from packages.connectors import bigquery as bq
from packages.query.generic_compile import compile_metric, cost_warnings

checks = 0
def ok(cond, msg):
    global checks
    assert cond, msg
    checks += 1

# ---------------------------------------------------------------- fake client
class F:
    def __init__(s, n, t, m="NULLABLE", fields=None):
        s.name, s.field_type, s.mode, s.fields = n, t, m, fields

class T:
    def __init__(s, tid, rows, schema, kind="TABLE", size=50_000_000, part=None,
                 clustering=None, require=False):
        s.table_id, s.num_rows, s.schema, s.table_type, s.num_bytes = tid, rows, schema, kind, size
        s.time_partitioning = (SimpleNamespace(type_="DAY", field=part, require_partition_filter=require)
                               if part or require else None)
        s.range_partitioning = None
        s.require_partition_filter = require
        s.clustering_fields = clustering or []

class Result:
    def __init__(s, cols, rows):
        s.schema = [SimpleNamespace(name=c) for c in cols]; s._rows = rows
    def __iter__(s): return iter(s._rows)

class Job:
    def __init__(s, processed, billed, cols, rows, cache=False, jid="job-1"):
        s.total_bytes_processed, s.total_bytes_billed = processed, billed
        s.cache_hit, s.job_id, s._r = cache, jid, Result(cols, rows)
    def result(s, timeout=None): return s._r

def profile_result(profiled, per_col):
    cols, vals = ["_row_count"], [profiled]
    for i, (distinct, nulls, mn, mx, top) in enumerate(per_col):
        cols += [f"c{i}_distinct", f"c{i}_nulls", f"c{i}_min", f"c{i}_max", f"c{i}_top"]
        vals += [distinct, nulls, mn, mx, top]
    return cols, [tuple(vals)]

def top(*values):
    return [{"value": v, "count": 10} for v in values]

class Fake:
    """Records every query with its job config, so tests can prove what did
    NOT run as easily as what did."""
    def __init__(s, datasets):
        s.datasets, s.listed, s.queries = datasets, [], []
        s.profile_estimates, s.profile_rows, s.dry_raises = {}, {}, {}
        s.answer_bytes, s.anchor_bytes = 20_000_000, 5_000_000
        s.exec_raises = None
    def list_tables(s, ds):
        s.listed.append(ds)
        return list(s.datasets.get(ds.rsplit(".", 1)[-1], []))
    def get_table(s, ref): return ref
    def executed(s): return [q for q in s.queries if not q["dry_run"]]
    def query(s, sql, job_config=None, location=None):
        cfg = job_config
        s.queries.append({"sql": sql, "dry_run": bool(cfg.dry_run), "location": location,
                          "maximum_bytes_billed": getattr(cfg, "maximum_bytes_billed", None),
                          "use_query_cache": cfg.use_query_cache})
        if "_row_count" in sql:
            table = re.findall(r"`[^`]*\.([A-Za-z0-9_]+)`", sql)[-1]
            if cfg.dry_run and table in s.dry_raises:
                raise RuntimeError(s.dry_raises[table])
            est = s.profile_estimates.get(table, 10_000_000)
            cols, rows = s.profile_rows.get(table, (["_row_count"], [(0,)]))
        elif "AS anchor" in sql:
            est, cols = s.anchor_bytes, ["anchor"]
            rows = [(datetime.datetime(2026, 3, 15, tzinfo=datetime.timezone.utc),)]
        else:
            est = s.answer_bytes
            alias = re.findall(r"AS `([A-Za-z0-9_]+)`", sql)[-1]
            if "`region`" in sql and "AS grp" in sql:
                cols, rows = ["grp", alias], [("east", 7000.0), ("west", 5345.5)]
            elif "AS grp" in sql:
                cols, rows = ["grp", alias], [("2026-01", 6000.0), ("2026-02", 6345.5)]
            else:
                cols, rows = [alias], [(12345.5,)]
        if cfg.dry_run:
            return Job(est, None, [], [])
        if s.exec_raises:
            raise RuntimeError(s.exec_raises)
        billed = est if est else 8_000_000       # unknown estimate, real (capped) bill
        return Job(est or 8_000_000, billed, cols, rows, jid=f"job-{len(s.queries)}")

SPEC = {"type": "bigquery", "billing_project": "my-billing-proj",
        "data_project": "public-data-proj", "datasets": ["shop"], "location": "US"}

def shop_fake():
    sales = T("sales", 1000, [
        F("id", "INT64", "REQUIRED"), F("shop_id", "INT64"), F("status", "STRING"),
        F("amount", "FLOAT64"), F("ordered_at", "TIMESTAMP"), F("created_at", "TIMESTAMP"),
        F("customer_email", "STRING"), F("notes", "STRING"),
        F("payload", "STRUCT", fields=[F("x", "INT64")]), F("tags", "STRING", "REPEATED")],
        part="created_at", clustering=["shop_id"])
    shops = T("shops", 10, [F("id", "INT64", "REQUIRED"), F("region", "STRING"),
                            F("opened_on", "DATE")], size=1_000_000)
    view = T("sales_view", None, [F("id", "INT64"), F("status", "STRING")],
             kind="VIEW", size=None)
    secret = T("payroll", 5, [F("id", "INT64")])
    f = Fake({"shop": [sales, shops, view], "secret_ds": [secret]})
    f.profile_estimates = {"sales": 40_000_000, "shops": 10_000_000, "sales_view": 30_000_000}
    ts = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    f.profile_rows = {
        "sales": profile_result(1000, [
            (1000, 0, 1, 1000, None), (10, 0, 1, 10, top(1, 2, 3)),
            (3, 0, None, None, top("done", "open", "void")), (900, 5, 1.5, 999.0, None),
            (800, 0, ts, ts, None), (810, 0, ts, ts, None),
            (950, 0, None, None, None), (990, 20, None, None, None)]),
        "shops": profile_result(10, [(10, 0, 1, 10, top(1, 2)),
                                     (2, 0, None, None, top("east", "west")),
                                     (10, 0, datetime.date(2020, 1, 1), datetime.date(2025, 1, 1), None)]),
        "sales_view": profile_result(1000, [(1000, 0, 1, 1000, None),
                                            (3, 0, None, None, top("done", "open", "void"))]),
    }
    return f

# ---------------------------------------------------------------- cost engine
f = Fake({})
ex = bq.BigQueryExecutor(f, per_query_cap_bytes=1_000_000_000)
cols, rows, trunc, cost = ex.execute("SELECT 1 AS `x`", purpose="answer query")
ok([q["dry_run"] for q in f.queries] == [True, False], "dry run must come first")
ok(f.queries[0]["use_query_cache"] is False and f.queries[1]["maximum_bytes_billed"] == 1_000_000_000,
   f.queries)
ok(cost["estimated_bytes"] == 20_000_000 and cost["actual_bytes_billed"] == 20_000_000
   and cost["job_id"] and "$6.25" in cost["pricing_basis"] and "1 TiB" in cost["pricing_basis"], cost)
ok(bq.usd_estimate(1024 ** 4) == 6.25, "USD basis is TiB, not TB")

f.answer_bytes = 4_200_000_000
try:
    ex.execute("SELECT 1 AS `x`", purpose="answer query"); ok(False, "over cap must refuse")
except bq.BigQueryCostRefusal as e:
    ok(e.refusal["estimated_bytes"] == 4_200_000_000 and e.refusal["cap_bytes"] == 1_000_000_000
       and "4.20 GB" in e.reason and "1.00 GB" in e.reason, e.refusal)
ok(len(f.executed()) == 1, "over-cap query must NOT execute")

f.answer_bytes = 0                                   # RLS-style dry run
_, _, _, cost = ex.execute("SELECT 1 AS `x`")
ok(cost["estimate_unknown"] is True and cost["estimated_bytes"] is None
   and cost["actual_bytes_billed"] == 8_000_000, cost)
ok(f.executed()[-1]["maximum_bytes_billed"] == 1_000_000_000, "unknown is still capped")

f.exec_raises = "Query exceeded limit for bytes billed: 1000000000. 2500000000 or higher required."
try:
    ex.execute("SELECT 1 AS `x`"); ok(False, "BQ cap rejection must be a cost refusal")
except bq.BigQueryCostRefusal as e:
    ok(e.cost["estimated_bytes"] == 2_500_000_000 and "Nothing was charged" in e.reason, e.cost)
f.exec_raises = None

f.answer_bytes = 20_000_000
ex.execute("SELECT 1 AS `x`", cap_bytes=30_000_000)
ok(f.executed()[-1]["maximum_bytes_billed"] == 30_000_000, "remaining-budget clamp")
try:
    ex.execute("SELECT 1 AS `x`", cap_bytes=0); ok(False, "exhausted budget must refuse")
except bq.BigQueryCostRefusal as e:
    ok(e.kind == "budget_exhausted", e.kind)
summary = bq.summarize_costs(ex.history[:1], 1_000_000_000)
ok(summary["actual_bytes_billed"] == 20_000_000 and summary["estimated_usd_basis"] == "actual_bytes_billed"
   and summary["query_count"] == 1, summary)

# ---------------------------------------------------------------- SQL safety door
# The benchmark lane found the door itself unchecked (no endpoint takes raw
# SQL, but the executor submitted whatever it was handed). Every refusal
# below proves ZERO client calls — not dry-run, not executed, nothing.
SALES, SECRET = "`public-data-proj.shop.sales`", "`public-data-proj.secret_ds.payroll`"
def guarded(fake):
    return bq.BigQueryExecutor(fake, data_project="public-data-proj", datasets=["shop", "mart"])
for sql, why in [
        (f"DELETE FROM {SALES} WHERE TRUE", "delete"),
        (f"UPDATE {SALES} SET amount = 0 WHERE TRUE", "update"),
        (f"INSERT INTO {SALES} SELECT 1", "insert"),
        (f"MERGE INTO {SALES} USING {SALES} ON TRUE WHEN MATCHED THEN DELETE", "merge"),
        ("CREATE TABLE `public-data-proj.shop.x` (x INT64)", "ddl create"),
        (f"DROP TABLE {SALES}", "ddl drop"),
        (f"ALTER TABLE {SALES} ADD COLUMN y INT64", "ddl alter"),
        (f"TRUNCATE TABLE {SALES}", "truncate"),
        ("DECLARE x INT64", "scripting declare"), ("BEGIN SELECT 1 END", "scripting begin"),
        ("CALL my_proc()", "scripting call"),
        ("EXECUTE IMMEDIATE 'SELECT 1'", "scripting execute immediate"),
        ("EXPORT DATA OPTIONS(uri='gs://b/*') AS SELECT 1", "export"),
        (f"SELECT 1; DROP TABLE {SALES}", "multi-statement"),
        ("SELECT 1; SELECT 2", "two selects are still a script"),
        ("SELECT 1;;", "double trailing semicolon"),
        (f"SELECT 'a\\\\' AS `x` FROM {SALES}; DELETE FROM {SALES}", "escaped-backslash string ends"),
        (f"WITH x AS (SELECT 1 AS id) DELETE FROM {SALES} WHERE TRUE", "WITH ... DELETE"),
        (f"WITH x AS (DELETE FROM {SALES} WHERE TRUE) SELECT 1", "DML in a CTE body"),
        (f"SELECT COUNT(*) FROM {SECRET}", "unallowlisted dataset"),
        ("SELECT COUNT(*) FROM `someone-elses-project.shop.sales`", "unallowlisted project"),
        ("SELECT * FROM sales", "unqualified"),
        ("SELECT * FROM `sales`", "unqualified backticked"),
        ("SELECT * FROM shop.sales", "two-part (billing default project)"),
        ("SELECT * FROM `shop.sales`", "two-part backticked"),
        (f"SELECT * FROM {SALES} JOIN {SECRET} ON TRUE", "join outside allowlist"),
        (f"SELECT * FROM {SALES}, payroll", "comma join outside allowlist"),
        (f"SELECT * FROM {SALES} WHERE id IN (SELECT id FROM {SECRET})", "subquery outside"),
        (f"SELECT ARRAY(SELECT id FROM payroll) AS `x` FROM {SALES}", "ARRAY subquery outside"),
        (f"WITH s AS (SELECT * FROM {SECRET}) SELECT * FROM s", "CTE body outside"),
        ("SELECT * FROM (WITH s AS (SELECT 1 AS id) SELECT id FROM s) "
         "UNION ALL SELECT id FROM s", "CTE name must not leak out of its subquery"),
        ("SELECT * FROM `public-data-proj.secret_ds.INFORMATION_SCHEMA.TABLES`",
         "INFORMATION_SCHEMA of an unallowlisted dataset"),
        ("SELECT * FROM `region-us.INFORMATION_SCHEMA.JOBS`", "region INFORMATION_SCHEMA"),
        ("SELECT * FROM `public-data-proj.INFORMATION_SCHEMA.SCHEMATA`",
         "project INFORMATION_SCHEMA"),
        ("SELECT * FROM EXTERNAL_QUERY('c', 'SELECT 1')", "external query"),
        ("SELECT * FROM `public-data-proj.shop.my_tvf`()", "table-valued function"),
        (f"SELECT `other-proj.shop.sales`.amount FROM {SALES}", "dotted path outside, any position"),
        ("SELECT * FROM @tbl", "parameter as a table"),
        ("", "empty")]:
    f = Fake({})
    try:
        guarded(f).execute(sql); ok(False, why)
    except bq.BigQuerySafetyError:
        ok(f.queries == [], f"{why}: refused with zero client calls, got {f.queries}")
f = Fake({})
try:   # price() is the same door: a write is never even dry-run
    guarded(f).price(f"DELETE FROM {SALES}"); ok(False, "price door")
except bq.BigQuerySafetyError:
    ok(f.queries == [], "price() refuses before the client")
f = Fake({})
try:   # statement safety needs no allowlist
    bq.BigQueryExecutor(f).execute(f"DELETE FROM {SALES}"); ok(False, "bare executor")
except bq.BigQuerySafetyError:
    ok(f.queries == [], "no-allowlist executor still refuses writes")
for kw, why in [({"data_project": "p"}, "half an allowlist"),
                ({"data_project": "p", "datasets": []}, "empty allowlist")]:
    try:
        bq.BigQueryExecutor(Fake({}), **kw); ok(False, why)
    except bq.BigQuerySafetyError:
        ok(True, why)
f = Fake({})
ex = bq.executor_for_spec(SPEC, client=f)
ok(ex.data_project == "public-data-proj" and ex.datasets == ["shop"],
   "executor_for_spec carries the workspace allowlist (profile/anchor/ask/preview)")
try:
    ex.execute(f"SELECT * FROM {SECRET}"); ok(False, "spec allowlist enforced")
except bq.BigQuerySafetyError:
    ok(f.queries == [], "spec allowlist enforced with zero client calls")

# ...and the legitimate shapes still run: compiler output, CTEs, literals and
# column names that merely contain banned words, EXTRACT/TRIM's non-table FROM.
for sql, why in [
        ("SELECT 1 AS `x`", "no table at all"),
        (f"SELECT SUM(t0.`amount`) AS `x` FROM {SALES} AS t0 "
         "JOIN `public-data-proj.shop.shops` AS t1 ON t0.`shop_id` = t1.`id` "
         "WHERE t0.`created_at` >= TIMESTAMP '2026-02-01 00:00:00+00'", "compiler shape"),
        (f"SELECT 'delete; drop table -- create' AS `note`, \"update\" AS `x` FROM {SALES}",
         "keywords and semicolons inside strings"),
        (f"SELECT 'O\\'Brien; DELETE' AS `x`, '''drop;''' AS `y`, r'delete\\n' AS `z` FROM {SALES}",
         "escaped, triple and raw strings"),
        (f"SELECT t0.created_at, t0.deleted_at, t0.updated_at, t0.insert_count, "
         f"t0.`delete`, t0.`create` AS `x` FROM {SALES} AS t0", "column names, not keywords"),
        (f"WITH recent AS (SELECT * FROM {SALES}), totals AS "
         "(SELECT shop_id, SUM(amount) AS amt FROM recent GROUP BY shop_id) "
         "SELECT amt AS `x` FROM totals JOIN `public-data-proj.shop.shops` ON TRUE", "CTEs"),
        ("WITH RECURSIVE n AS (SELECT 1 AS v UNION ALL SELECT v + 1 FROM n WHERE v < 3) "
         "SELECT v AS `x` FROM n", "recursive CTE"),
        (f"SELECT EXTRACT(YEAR FROM t0.created_at) AS `x`, "
         f"TRIM(BOTH ' ' FROM t0.status) AS `y` FROM {SALES} AS t0", "EXTRACT/TRIM FROM"),
        (f"SELECT IF(amount > 0, REPEAT('x', 3), REPLACE(status, 'a', 'b')) AS `x`, "
         f"CASE WHEN amount > 1 THEN 'delete' ELSE 'keep' END AS `y` FROM {SALES}",
         "IF/REPEAT/REPLACE functions"),
        (f"/* DROP TABLE x; DELETE */ SELECT 1 AS `x` FROM {SALES}; -- done; drop\n",
         "comments and one trailing semicolon"),
        (f"SELECT id AS `x` FROM {SALES} WHERE id IN (SELECT id FROM `public-data-proj.mart.ids`) "
         "UNION ALL SELECT id AS `x` FROM `public-data-proj.mart.ids`", "subquery + union"),
        (f"SELECT tag AS `x`, o FROM {SALES} AS t0, UNNEST(t0.tags) AS tag WITH OFFSET AS o",
         "UNNEST with offset"),
        ("SELECT n AS `x` FROM UNNEST([1, 2, 3]) AS n", "UNNEST literal"),
        (f"SELECT 1 AS `x` FROM {SALES}, `public-data-proj.mart.ids`", "comma join, both allowed"),
        ("SELECT table_name AS `x` FROM `public-data-proj.shop.INFORMATION_SCHEMA.TABLES`",
         "INFORMATION_SCHEMA of an allowlisted dataset"),
        (f"SELECT _row_count FROM (SELECT COUNT(*) AS _row_count FROM {SALES} "
         "TABLESAMPLE SYSTEM (2.5 PERCENT))", "profile shape"),
        ("SELECT 1 AS `x` FROM `public-data-proj.shop`.sales", "split backticks"),
        ("SELECT 1 AS `x` FROM `public-data-proj`.`shop`.`sales`", "per-part backticks"),
        (f"SELECT amount AS `x` FROM {SALES} QUALIFY ROW_NUMBER() OVER "
         "(PARTITION BY shop_id ORDER BY created_at DESC) = 1", "QUALIFY/window"),
        (f"SELECT DATE_TRUNC(created_at, MONTH) AS `x`, COUNT(DISTINCT user_id) AS `y` "
         f"FROM {SALES} GROUP BY 1 ORDER BY 1 LIMIT 10 OFFSET 5", "independent-SQL shape")]:
    f = Fake({})
    guarded(f).execute(sql)
    ok([q["dry_run"] for q in f.queries] == [True, False], f"legitimate SQL runs: {why}")

# spec validation: credentials and project-wide crawls refused out loud
for bad, why in [({**SPEC, "dsn": "x"}, "credential"), ({**SPEC, "datasets": []}, "allowlist"),
                 ({**SPEC, "data_project": "example.com:proj"}, "domain project"),
                 ({**SPEC, "per_query_cap_bytes": -1}, "cap"),
                 ({**SPEC, "datasets": ["a;DROP"]}, "dataset ident")]:
    try:
        bq.normalize_spec(bad); ok(False, why)
    except ValueError:
        ok(True, why)
ok(bq.normalize_spec({"billing_project": "p-1", "datasets": ["d"]})["data_project"] == "p-1"
   and bq.normalize_spec(SPEC)["per_query_cap_bytes"] == 1_000_000_000
   and bq.normalize_spec(SPEC)["crawl_budget_bytes"] == 10_000_000_000, "defaults")

# ---------------------------------------------------------------- crawl + profile
f = shop_fake()
preview = bq.preview_connection(SPEC, client=f)
ok(not f.executed(), "preview bills nothing")
ok(f.listed == ["public-data-proj.shop"], f"allowlist only, got {f.listed}")
ok(preview["total_reserved_bytes"] == 80_485_760 and preview["within_crawl_budget"]
   and preview["profile_query_count"] == 3 and preview["approval_required"], preview["total_reserved_bytes"])
sales_p = next(t for t in preview["tables"] if t["name"] == "sales")
ok(sales_p["partitioning"]["field"] == "created_at" and sales_p["clustering_fields"] == ["shop_id"]
   and sales_p["profile"]["estimated_bytes"] == 40_000_000, sales_p)
ok("payroll" not in json.dumps(preview), "unallowlisted dataset is invisible")

for approved, kind in [(None, "crawl_approval_required"), (10_000_000, "crawl_budget_exceeded")]:
    try:
        bq.crawl_bigquery(SPEC, approved_crawl_budget_bytes=approved, client=shop_fake())
        ok(False, kind)
    except bq.CrawlBudgetError as e:
        ok(e.kind == kind and e.preview["total_reserved_bytes"] == 80_485_760, e.kind)
try:   # approval cannot outvote the workspace crawl budget
    bq.crawl_bigquery({**SPEC, "crawl_budget_bytes": 50_000_000},
                      approved_crawl_budget_bytes=10 ** 12, client=shop_fake()); ok(False, "budget")
except bq.CrawlBudgetError as e:
    ok(e.kind == "crawl_budget_exceeded" and "crawl budget" in e.detail, e.detail)

f = shop_fake()
g = bq.crawl_bigquery(SPEC, approved_crawl_budget_bytes=80_485_760, client=f)
prof_exec = [q for q in f.executed() if "_row_count" in q["sql"]]
ok(len(prof_exec) == 3, f"ONE profile query per table, got {len(prof_exec)}")
ok(all(q["maximum_bytes_billed"] for q in f.executed()), "every execution capped")
sales_sql = next(q["sql"] for q in prof_exec if ".sales`" in q["sql"])
ok("APPROX_COUNT_DISTINCT(`status`)" in sales_sql and "APPROX_TOP_COUNT(`status`, 21)" in sales_sql
   and "<= 20" in sales_sql, sales_sql)
ok("MIN(`customer_email`)" not in sales_sql and "APPROX_TOP_COUNT(`customer_email`" not in sales_sql
   and "APPROX_COUNT_DISTINCT(`customer_email`)" in sales_sql, "PII counts only, in the SQL itself")
ok("`payload`" not in sales_sql and "`tags`" not in sales_sql, "nested/repeated never scanned")
sales = next(t for t in g["tables"] if t["name"] == "sales")
cols_by = {c["name"]: c for c in sales["columns"]}
ok(sales["qualified_name"] == "public-data-proj.shop.sales" and sales["candidate_keys"] == ["id"], sales)
ok(cols_by["status"]["profile"]["observed_values"] == ["done", "open", "void"]
   and cols_by["status"]["profile"]["observed_values_approx"] is True, cols_by["status"])
ok("observed_values" not in cols_by["customer_email"]["profile"]
   and "min" not in cols_by["customer_email"]["profile"]
   and cols_by["customer_email"]["profile"]["pii_suspected"], cols_by["customer_email"])
ok(cols_by["payload"]["nested"] and cols_by["tags"]["repeated"]
   and "profile_skipped" in cols_by["payload"]["profile"], "nested marked")
ok(cols_by["id"]["candidate_key"] and "candidate only" in cols_by["id"]["candidate_key_evidence"], "candidate")
view = next(t for t in g["tables"] if t["name"] == "sales_view")
ok(view["kind"] == "view" and view["row_count"] == 1000, "view row count from profile")
ok(g["cost"]["actual_bytes_billed"] == 80_000_000 and g["cost"]["query_count"] == 3
   and g["billing_project"] == "my-billing-proj", g["cost"])

# safety shapes: sample, over-cap, empty, required filter, external, RLS, broken
big = T("clicks", 10_000_000, [F("id", "INT64"), F("kind", "STRING"), F("at", "TIMESTAMP")],
        size=20_000_000_000)
safety = Fake({"shop": [big,
                        T("huge_view", None, [F("id", "INT64")], kind="VIEW", size=None),
                        T("empty_t", 0, [F("id", "INT64")]),
                        T("locked", 100, [F("id", "INT64"), F("day", "DATE")], part="day", require=True),
                        T("ext_t", 100, [F("id", "INT64")], kind="EXTERNAL"),
                        T("rls_t", 500, [F("id", "INT64"), F("kind", "STRING")]),
                        T("broken_t", 100, [F("id", "INT64")])]})
safety.profile_estimates = {"clicks": 400_000_000, "huge_view": 5_000_000_000, "rls_t": 0}
safety.dry_raises = {"broken_t": "permission denied"}
safety.profile_rows = {
    "clicks": profile_result(250_000, [(250_000, 0, 1, 9_999_999, None),
                                       (2, 0, None, None, top("a", "b")), (200_000, 0, None, None, None)]),
    "rls_t": profile_result(500, [(500, 0, 1, 500, None), (2, 0, None, None, top("a", "b"))])}
sp = bq.preview_connection(SPEC, client=safety)
by_name = {t["name"]: t["profile"] for t in sp["tables"]}
ok(by_name["clicks"]["basis"] == "tablesample" and "TABLESAMPLE SYSTEM (2.5 PERCENT)" in by_name["clicks"]["sql"],
   by_name["clicks"])
ok(by_name["huge_view"]["action"] == "skip" and "5.00 GB" in by_name["huge_view"]["skip_reason"], by_name["huge_view"])
ok(by_name["rls_t"]["estimate_unknown"] and by_name["rls_t"]["reserved_bytes"] == 1_000_000_000,
   "unknown reserves the full cap")
ok(all(by_name[n]["action"] == "skip" and by_name[n]["skip_reason"]
       for n in ("empty_t", "locked", "ext_t", "broken_t")), by_name)
ok("requires a partition filter" in by_name["locked"]["skip_reason"], by_name["locked"])
g2 = bq.crawl_bigquery(SPEC, approved_crawl_budget_bytes=sp["total_reserved_bytes"], client=safety)
clicks = next(t for t in g2["tables"] if t["name"] == "clicks")
ok(clicks["profile_basis"]["basis"] == "tablesample" and clicks["row_count"] == 10_000_000
   and clicks["profile_basis"]["profiled_rows"] == 250_000, clicks["profile_basis"])
ok(all(t.get("profile_skipped") for t in g2["tables"] if t["name"] in ("huge_view", "locked", "ext_t", "broken_t")),
   "skips recorded in the graph")

# ---------------------------------------------------------------- dialect
m = {"measure": {"agg": "sum", "expr": "public-data-proj.shop.sales.amount",
                 "filters": [{"column": "public-data-proj.shop.sales.status", "op": "in",
                              "values": ["O'Brien\\x", "done"]},
                             {"column": "public-data-proj.shop.sales.amount", "op": "gt", "values": [0]}]},
     "time_dimension": "public-data-proj.shop.sales.created_at", "time_dimension_type": "TIMESTAMP",
     "partition_column": "public-data-proj.shop.sales.created_at"}
pack = {"entities": {"shop": {"table": "public-data-proj.shop.shops",
                              "dimensions": [{"name": "region", "column": "public-data-proj.shop.shops.region"}]}},
        "joins": [{"name": "sale_shop", "on": "public-data-proj.shop.sales.shop_id = public-data-proj.shop.shops.id"}]}
tr = {"start": "2026-02-01", "end": "2026-03-01", "label": "February 2026"}
sql = compile_metric("total_amount", m, pack, dimension="month", time_range=tr, dialect="bigquery")
ok("FROM `public-data-proj.shop.sales` AS t0" in sql and "TIMESTAMP_TRUNC(t0.`created_at`, MONTH, 'UTC')" in sql
   and "t0.`created_at` >= TIMESTAMP '2026-02-01 00:00:00+00'" in sql, sql)
ok(r"'O\'Brien\\x'" in sql, f"GoogleSQL escaping: {sql}")
sql = compile_metric("total_amount", m, pack, dimension="shop.region", dialect="bigquery")
ok("JOIN `public-data-proj.shop.shops` AS t1 ON t0.`shop_id` = t1.`id`" in sql
   and "t1.`region` AS grp" in sql, sql)
for grain, frag in [("day", "DAY"), ("week", "WEEK(MONDAY)"), ("quarter", "%Y-Q%Q"), ("year", "YEAR")]:
    ok(frag in compile_metric("x", m, pack, dimension=grain, dialect="bigquery"), grain)
for typ, frag in [("DATE", "DATE '2026-02-01'"), ("DATETIME", "DATETIME '2026-02-01 00:00:00'"),
                  (None, "DATE(t0.`created_at`)")]:
    mm = {**m, "time_dimension_type": typ}
    ok(frag in compile_metric("x", mm, pack, time_range=tr, dialect="bigquery"), typ)
ok(cost_warnings(m) and not cost_warnings(m, tr), "partition warning only without a partition filter")
ok(cost_warnings({**m, "time_dimension": "public-data-proj.shop.sales.ordered_at"}, tr),
   "filtering another date prunes nothing")
for bad, why in [({**m, "measure": {**m["measure"], "filters": ["status = 'done'"]}}, "free-form"),
                 ({**m, "measure": {**m["measure"], "filters": [
                     {"column": "public-data-proj.shop.shops.region", "op": "eq", "values": ["east"]}]}}, "unjoined table")]:
    try:
        compile_metric("x", bad, pack, dialect="bigquery"); ok(False, why)
    except ValueError:
        ok(True, why)

# ---------------------------------------------------------------- API loop
tmp = pathlib.Path(tempfile.mkdtemp(prefix="verity-bq-test-"))
import packages.connectors.workspaces as ws_mod
ws_mod.WS_ROOT = tmp / "workspaces"
fake = shop_fake()
bq.connect = lambda billing, location="US": fake       # the one client door, faked
from fastapi.testclient import TestClient
from apps.api.main import app
c = TestClient(app)

r = c.post("/v1/connections/preview", json={**SPEC, "name": ""})
ok(r.status_code == 200 and r.json()["total_reserved_bytes"] == 80_485_760, r.text[:300])
ok(not (tmp / "workspaces").exists() or not list((tmp / "workspaces").glob("*/connection.json")),
   "preview creates no workspace")
r = c.post("/v1/connections", json={**SPEC, "name": "shop bq"})
ok(r.status_code == 422 and r.json()["error"] == "crawl_approval_required"
   and r.json()["crawl_preview"]["total_reserved_bytes"] == 80_485_760, r.text[:300])
r = c.post("/v1/connections", json={**SPEC, "name": "shop bq", "approved_crawl_budget_bytes": 1})
ok(r.status_code == 422 and r.json()["error"] == "crawl_budget_exceeded", r.text[:300])
r = c.post("/v1/connections", json={**SPEC, "name": "x", "dsn": "secret", "approved_crawl_budget_bytes": 80_485_760})
ok(r.status_code == 422 and "no credentials" in r.text, r.text[:300])
r = c.post("/v1/connections", json={**SPEC, "name": "x", "credentials": {"key": "secret"}})
ok(r.status_code == 422, f"unknown credential field refused: {r.status_code}")

r = c.post("/v1/connections", json={**SPEC, "name": "shop bq", "approved_crawl_budget_bytes": 80_485_760,
                                    "include_samples": True})
ok(r.status_code == 200, r.text[:400])
ws = r.json(); wid = ws["id"]
ok(ws["crawl_cost"]["actual_bytes_billed"] == 80_000_000 and ws["connection"]["data_project"] == "public-data-proj"
   and any("sample values are never fetched" in n for n in ws["crawl_notes"]), ws.get("crawl_notes"))
stored = json.loads((ws_mod.WS_ROOT / wid / "connection.json").read_text())
ok(set(stored["connection"]) == {"type", "billing_project", "data_project", "datasets", "location",
                                 "per_query_cap_bytes", "crawl_budget_bytes"}, stored["connection"])
ok(stat.S_IMODE((ws_mod.WS_ROOT / wid / "connection.json").stat().st_mode) == 0o600, "0600")
ok("secret" not in json.dumps(stored), "no credential anywhere on disk")

detail = c.get(f"/v1/workspaces/{wid}/objects/metric/sum_sales_amount").json()
obj = detail["object"]
ok(obj["time_dimension"].endswith("sales.created_at") and obj["time_dimension_type"] == "TIMESTAMP"
   and obj["partition_column"].endswith("created_at") and obj["warnings"], obj)
ok(detail["partitioning"]["field"] == "created_at", detail.get("partitioning"))
ent = c.get(f"/v1/workspaces/{wid}/objects/entity/sale").json()["object"]
ok(ent["primary_key_candidate"] is True and ent["confidence"] == 0.75
   and not any(d["name"] in ("customer_email", "payload", "tags") for d in ent["dimensions"]), ent)

r = c.patch(f"/v1/workspaces/{wid}/objects/metric/sum_sales_amount", json={
    "updates": {"filters": [{"column": "public-data-proj.shop.sales.status",
                             "op": "in", "values": ["done"]}]}, "editor": "t"})
ok(r.status_code == 200, r.text[:300])
r = c.post(f"/v1/workspaces/{wid}/objects/metric/sum_sales_amount/preview", json={})
pv = r.json()
ok(r.status_code == 200 and pv["status"] == "ok" and pv["cost"]["actual_bytes_billed"] == 20_000_000
   and pv["warnings"] and "t0.`status` IN ('done')" in pv["sql"], pv)

shop_ent = c.get(f"/v1/workspaces/{wid}/objects/entity/shop").json()["object"]
ok([d["name"] for d in shop_ent["dimensions"]] == ["region"], shop_ent["dimensions"])

for kind, name in [("entity", "sale"), ("entity", "shop"), ("join", "sale_shop"),
                   ("metric", "sum_sales_amount")]:
    r = c.post(f"/v1/workspaces/{wid}/review-queue/{kind}/{name}/certify", json={"certifier": "t"})
    ok(r.status_code == 200, f"certify {kind} {name}: {r.text[:300]}")

r = c.post(f"/v1/workspaces/{wid}/ask", json={"question": "sum sales amount last month"}).json()
ok(r["status"] == "answer" and r["cost"]["query_count"] == 2
   and [q["purpose"] for q in r["cost"]["queries"]] == ["time anchor", "answer query"]
   and r["cost"]["actual_bytes_billed"] == 25_000_000 and not r["warnings"], r.get("cost"))
ok("TIMESTAMP '2026-02-01 00:00:00+00'" in r["sql"], r["sql"])
r = c.post(f"/v1/workspaces/{wid}/ask", json={"question": "sum sales amount by region"}).json()
ok(r["status"] == "answer" and len(r["rows"]) == 2 and r["warnings"]
   and "JOIN `public-data-proj.shop.shops` AS t1" in r["sql"], r)
r = c.post(f"/v1/workspaces/{wid}/ask", json={"question": "sum sales amount by email"}).json()
ok(r["status"] == "refuse" and "PII" in r["answer"], r)

fake.answer_bytes = 4_200_000_000
before = len(fake.executed())
r = c.post(f"/v1/workspaces/{wid}/ask", json={"question": "sum sales amount"})
ok(r.status_code == 200 and r.json()["status"] == "cost_refusal"
   and r.json()["refusal"]["estimated_bytes"] == 4_200_000_000
   and r.json()["refusal"]["cap_bytes"] == 1_000_000_000 and r.json()["sql"], r.text[:400])
r = c.post(f"/v1/workspaces/{wid}/objects/metric/sum_sales_amount/preview", json={})
ok(r.status_code == 200 and r.json()["status"] == "cost_refusal", r.text[:300])
ok(len(fake.executed()) == before, "over-cap ask/preview executed NOTHING")
fake.answer_bytes, fake.anchor_bytes = 20_000_000, 2_000_000_000
r = c.post(f"/v1/workspaces/{wid}/ask", json={"question": "sum sales amount last month"}).json()
ok(r["status"] == "cost_refusal" and r["refusal"]["purpose"] == "time anchor", r)
fake.anchor_bytes = 5_000_000
audit = [json.loads(l) for l in (ws_mod.WS_ROOT / wid / "audit_log.jsonl").read_text().splitlines()]
ok(any(a.get("cost") and a["cost"]["actual_bytes_billed"] == 25_000_000 for a in audit)
   and any(a.get("status") == "cost_refusal" for a in audit), "audit carries price + refusals")

# caps move only deliberately, and the move is audited
r = c.patch(f"/v1/workspaces/{wid}/caps", json={"per_query_cap_bytes": 2_000_000_000, "editor": "da"})
ok(r.status_code == 200 and r.json()["before"]["per_query_cap_bytes"] == 1_000_000_000
   and r.json()["connection"]["per_query_cap_bytes"] == 2_000_000_000, r.text[:300])
fake.answer_bytes = 1_500_000_000
r = c.post(f"/v1/workspaces/{wid}/ask", json={"question": "sum sales amount"}).json()
ok(r["status"] == "answer" and r["cost"]["per_query_cap_bytes"] == 2_000_000_000, r.get("cost"))
fake.answer_bytes = 20_000_000
ok(c.patch(f"/v1/workspaces/{wid}/caps", json={"per_query_cap_bytes": -5}).status_code == 422, "bad cap")
audit = [json.loads(l) for l in (ws_mod.WS_ROOT / wid / "audit_log.jsonl").read_text().splitlines()]
ok(any(a.get("action") == "caps_changed" and a["by"] == "da" for a in audit), "caps audited")

# trial mode: BigQuery stays out, hostile shapes and the existing workspace alike
os.environ["VERITY_TRIAL"] = "1"
try:
    for method, path, body in [
            ("POST", "/v1/connections", {**SPEC, "name": "x", "approved_crawl_budget_bytes": 10 ** 10}),
            ("POST", "/v1/connections/preview", SPEC),
            ("POST", f"/v1/workspaces/{wid}/ask", {"question": "sum sales amount"}),
            ("POST", f"/v1/workspaces/{wid}/objects/metric/sum_sales_amount/preview", {}),
            ("PATCH", f"/v1/workspaces/{wid}/caps", {"per_query_cap_bytes": 10 ** 12})]:
        r = c.request(method, path, json=body)
        ok(r.status_code == 403, f"trial {path}: {r.status_code} {r.text[:200]}")
    ok(c.get("/v1/workspaces").json() == [], "BigQuery workspace invisible in trial")
finally:
    os.environ.pop("VERITY_TRIAL", None)

ok("google.cloud.bigquery" not in sys.modules, "fake tests never import the google library")
print(f"BIGQUERY TESTS PASSED (fake client, no GCP): {checks} checks — read-only allowlisted "
      f"priced/capped executor, one profile query per table, approval gate, dialect, "
      f"ask/preview cost, trial 403")
