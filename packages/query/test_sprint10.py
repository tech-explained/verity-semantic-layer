"""Sprint 10 derived/phrasing/governance tests, through the API the UI calls.

Ratio exactness is against independent SQL written here, never Verity's:
conditional aggregation (conversion = completed / all), grouped ratios,
zero denominator as null with its reason, stale-parent refusal and
re-confirmation, uncertified/cross-table/derived-of-derived/multi-metric
refusals, stricter-parent fan-out, BigQuery SAFE_DIVIDE offline (fake
pack, no GCP), bulk-reject with NO bulk certify anywhere, PII override
audited, refusal vocabulary, and the Sprint 9 same-named-dimension trap
shape. The Postgres half runs when VERITY_SPRINT10_PG_DSN names a
disposable cluster (CI runs SQLite + offline BigQuery, as before).
Run: python3 -m packages.query.test_sprint10"""
import json, os, pathlib, sqlite3, sys, tempfile
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import packages.connectors.workspaces as ws_mod
tmp = pathlib.Path(tempfile.mkdtemp(prefix="verity-s10-"))
ws_mod.WS_ROOT = tmp / "workspaces"
from fastapi.testclient import TestClient
from apps.api.main import app

N = [0]
def ok(cond, msg):
    N[0] += 1
    assert cond, msg

db = tmp / "shop.db"
con = sqlite3.connect(db)
con.executescript("""
CREATE TABLE stores (store_id INTEGER PRIMARY KEY, store_name TEXT,
                     latitude REAL, longitude REAL, city TEXT);
CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, email TEXT,
                        region TEXT, joined_on DATE);
CREATE TABLE orders (order_id INTEGER PRIMARY KEY,
                     customer_id INTEGER REFERENCES customers(customer_id),
                     status TEXT, channel TEXT, amount REAL,
                     sequence_number INTEGER, ordered_at DATE);
CREATE TABLE payments (payment_id INTEGER PRIMARY KEY,
                       order_id INTEGER REFERENCES orders(order_id),
                       amount REAL, paid_at DATE);
""")
con.executemany("INSERT INTO stores VALUES (?,?,?,?,?)",
                [(1, "Austin North", 30.39, -97.72, "Austin"),
                 (2, "Dallas West", 32.78, -96.80, "Dallas")])
con.executemany("INSERT INTO customers VALUES (?,?,?,?)",
                [(i, f"c{i}@x.example", ("north", "south")[i % 2], "2024-01-01")
                 for i in range(1, 21)])
rows = []
for i in range(1, 121):
    channel = ("web", "store", "partner")[i % 3]
    # partner never completes: its completed-count denominator is zero
    status = "cancelled" if channel == "partner" or i % 5 == 0 else "completed"
    rows.append((i, 1 + i % 20, status, channel, 10.0 + i, 1 + i % 7,
                 f"2026-{1 + i % 6:02d}-15"))
con.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?,?)", rows)
con.executemany("INSERT INTO payments VALUES (?,?,?,?)",
                [(i, i, 10.0 + i, "2026-02-01") for i in range(1, 60)])
con.commit()
EXP = {
    "conversion": con.execute(
        "SELECT CAST(count(*) FILTER (WHERE status='completed') AS REAL) "
        "/ count(*) FROM orders").fetchone()[0],
    "conversion_channel": dict(con.execute(
        "SELECT channel, CAST(count(*) FILTER (WHERE status='completed') AS REAL) "
        "/ count(*) FROM orders GROUP BY channel").fetchall()),
    "aov": con.execute(
        "SELECT sum(amount) / count(*) FROM orders WHERE status='completed'").fetchone()[0],
    "aov_channel": dict(con.execute(
        "SELECT channel, CASE WHEN count(*) FILTER (WHERE status='completed') = 0 "
        "THEN NULL ELSE sum(amount) FILTER (WHERE status='completed') * 1.0 "
        "/ count(*) FILTER (WHERE status='completed') END "
        "FROM orders GROUP BY channel").fetchall()),
    "conversion_month": dict(con.execute(
        "SELECT strftime('%Y-%m', ordered_at), "
        "CAST(count(*) FILTER (WHERE status='completed') AS REAL) / count(*) "
        "FROM orders GROUP BY 1").fetchall()),
}
con.close()

c = TestClient(app)
r = c.post("/v1/connections", json={"name": "s10 shop", "type": "sqlite", "path": str(db)})
ok(r.status_code == 200, r.text)
wid = r.json()["id"]
B = f"/v1/workspaces/{wid}"

def must(method, path, **kw):
    rr = c.request(method, path, **kw)
    ok(rr.status_code == 200, f"{method} {path}: {rr.status_code} {rr.text[:400]}")
    return rr.json()

def ask(q):
    return must("POST", f"{B}/ask", json={"question": q})

queue = must("GET", f"{B}/review-queue")["queue"]
ok(queue[0]["tier"] == "recommended", f"queue starts recommended: {queue[0]}")
ok(all(x["tier_reason"] for x in queue), "every queue item has a reason")
names = {x["name"]: x for x in queue if x["kind"] == "metric"}
ok(names["sum_orders_sequence_number"]["tier"] == "probably_not",
   names["sum_orders_sequence_number"])
ok("average_orders_amount" in names
   and names["average_orders_amount"]["tier"] == "review",
   "ratio proposal in review tier, counted")

# A proposal whose parents are drafts is inert: no preview, no certify.
r = c.post(f"{B}/objects/metric/average_orders_amount/preview", json={})
ok(r.status_code == 422 and "not certified" in r.text, r.text)
r = c.post(f"{B}/review-queue/metric/average_orders_amount/certify",
           json={"certifier": "t"})
ok(r.status_code == 422, r.text)

for ent in ("customer", "order", "payment", "store"):
    must("POST", f"{B}/review-queue/entity/{ent}/certify", json={"certifier": "t"})
for j in [x["name"] for x in must("GET", f"{B}/review-queue")["queue"]
          if x["kind"] == "join"]:
    must("POST", f"{B}/review-queue/join/{j}/certify", json={"certifier": "t"})

def edit(name, **updates):
    return must("PATCH", f"{B}/objects/metric/{name}",
                json={"updates": updates, "editor": "t"})

def certify(name, **kw):
    return must("POST", f"{B}/review-queue/metric/{name}/certify",
                json={"certifier": "t", **kw})

edit("count_orders", label="Orders", description="All orders.",
     synonyms=["orders", "how many orders"])
certify("count_orders")
# Conversion needs a second count with different filters: the clone path.
must("POST", f"{B}/objects/metric/count_orders/clone",
     json={"name": "completed_orders", "created_by": "t"})
edit("completed_orders", label="Completed Orders",
     description="Orders that completed.", synonyms=["completed orders"],
     filters=[{"column": "orders.status", "op": "in", "values": ["completed"]}])
certify("completed_orders")
detail = must("GET", f"{B}/objects/metric/sum_orders_amount")["object"]
edit("sum_orders_amount", label="Order Revenue",
     description="Completed order amount.", synonyms=["revenue", "order revenue"],
     format="money",
     filters=[{"column": "orders.status", "op": "in", "values": ["completed"]}],
     fanout_dimensions=["customer.region"]
     if "customer.region" in (detail.get("dimensions_allowed") or []) else [])
certify("sum_orders_amount")
edit("sum_payments_amount", label="Payment Amount",
     description="All payments.", synonyms=["payment amount"], format="money")
certify("sum_payments_amount")

# ---- refusals that name the limit
def ratio_refused(body, needle):
    rr = c.post(f"{B}/derived-metrics", json=body)
    ok(rr.status_code == 422 and needle in rr.text,
       f"expected {needle!r} refusal: {rr.status_code} {rr.text[:300]}")

base = {"label": "X", "description": "x", "created_by": "t"}
ratio_refused({**base, "name": "cross_table_ratio",
               "numerator": "sum_payments_amount", "denominator": "count_orders"},
              "cross-table ratio refused")
ratio_refused({**base, "name": "uncertified_ratio",
               "numerator": "distinct_orders_customers",
               "denominator": "count_orders"}, "not a certified metric")
ratio_refused({**base, "name": "self_ratio", "numerator": "count_orders",
               "denominator": "count_orders"}, "itself")

# ---- conversion: conditional aggregation, exact vs independent SQL
made = must("POST", f"{B}/derived-metrics", json={
    "name": "conversion_rate", "label": "Conversion Rate",
    "description": "Completed orders divided by all orders.",
    "numerator": "completed_orders", "denominator": "count_orders",
    "synonyms": ["conversion", "conversion rate"], "format": "percent",
    "created_by": "t"})
ok(made["object"]["status"] == "draft"
   and made["object"]["derived"]["numerator"] == {"name": "completed_orders", "version": 1}
   and made["object"]["derived"]["zero_denominator"] == "null", made)
ok(ask("conversion rate")["status"] == "refuse", "draft ratio is not askable")
pv = must("POST", f"{B}/objects/metric/conversion_rate/preview", json={})
ok(abs(pv["rows"][0]["conversion_rate"] - EXP["conversion"]) < 1e-9,
   f"preview exact: {pv['rows']} vs {EXP['conversion']}")
ok("CASE WHEN" in pv["sql"] and "NULLIF" in pv["sql"] and "CAST" in pv["sql"],
   pv["sql"])
ok(pv["derived_lineage"]["numerator"]["name"] == "completed_orders",
   "preview lineage carries both parents")
certify("conversion_rate")
ratio_refused({**base, "name": "ratio_of_ratio", "numerator": "conversion_rate",
               "denominator": "count_orders"}, "itself derived")

r = ask("What was the conversion rate?")
ok(r["status"] == "answer"
   and abs(r["rows"][0]["conversion_rate"] - EXP["conversion"]) < 1e-9, r)
ok(r["lineage"]["derived"]["numerator"]["bound_version"] == 1
   and "CASE WHEN" in r["lineage"]["derived"]["numerator"]["sql_fragment"]
   and r["lineage"]["derived"]["denominator"]["sql_fragment"],
   f"lineage parents+versions+fragments: {r['lineage'].get('derived')}")
ok("__verity_denominator" not in str(r["rows"]), "internal column stripped")
r = ask("Conversion rate by channel")
got = {x["grp"]: x["conversion_rate"] for x in r["rows"]}
ok(r["status"] == "answer" and set(got) == set(EXP["conversion_channel"])
   and all(abs(got[k] - v) < 1e-9 for k, v in EXP["conversion_channel"].items()),
   f"grouped conversion exact: {got} vs {EXP['conversion_channel']}")
r = ask("Conversion rate by month")
got = {x["grp"]: x["conversion_rate"] for x in r["rows"]}
ok(r["status"] == "answer"
   and all(abs(got[k] - v) < 1e-9 for k, v in EXP["conversion_month"].items()),
   f"monthly conversion exact: {got}")

# ---- zero denominator: null with its reason, never 0, never an error
must("POST", f"{B}/derived-metrics", json={
    "name": "completed_order_value", "label": "Completed Order Value",
    "description": "Completed revenue per completed order.",
    "numerator": "sum_orders_amount", "denominator": "completed_orders",
    "synonyms": ["completed order value"], "format": "money", "created_by": "t"})
certify("completed_order_value")
r = ask("Completed order value")
ok(abs(r["rows"][0]["completed_order_value"] - EXP["aov"]) < 1e-9, r)
r = ask("Completed order value by channel")
got = {x["grp"]: x["completed_order_value"] for x in r["rows"]}
ok(r["status"] == "answer" and got["partner"] is None
   and all(abs(got[k] - v) < 1e-9 for k, v in EXP["aov_channel"].items()
           if v is not None), f"zero-denominator group: {got}")
ok(any("zero denominator" in w and "partner" in w for w in r["warnings"]),
   f"null carries its reason: {r['warnings']}")

# ---- stricter parent: a join either parent blocks, blocks the ratio
if "customer.region" in (detail.get("dimensions_allowed") or []):
    r = ask("Completed order value by region")
    ok(r["status"] == "refuse" and "fan-out" in r["answer"],
       f"stricter-parent fan-out: {r}")

# ---- the drafter proposal, now bindable
r = must("POST", f"{B}/derived-metrics/average_orders_amount/reconfirm",
         json={"by": "t"})
ok(r["status"] == "draft"
   and r["object"]["derived"]["numerator"]["version"] == 1
   and "proposal" not in r["object"]["derived"], r)
pv = must("POST", f"{B}/objects/metric/average_orders_amount/preview", json={})
ok(pv["status"] == "ok" and pv["rows"], "bound proposal previews")

# ---- stale parent: re-certify, ratio refuses, re-confirm, ratio answers
edit("completed_orders", description="Orders that completed (v2 wording).")
certify("completed_orders")
r = ask("What was the conversion rate?")
ok(r["status"] == "refuse" and "STALE" in r["answer"]
   and "re-confirm" in r["answer"], f"stale refusal: {r}")
r = must("POST", f"{B}/derived-metrics/conversion_rate/reconfirm", json={"by": "t"})
ok(r["status"] == "certified" and r["version"] == 2
   and r["object"]["derived"]["numerator"]["version"] == 2, r)
r = ask("What was the conversion rate?")
ok(r["status"] == "answer"
   and abs(r["rows"][0]["conversion_rate"] - EXP["conversion"]) < 1e-9, r)

# ---- phrasing: refusals teach, exact phrases only, no invention
r = ask("What were order sales?")
ok(r["status"] == "refuse" and "Order Revenue" in r["answer"]
   and "revenue" in r["answer"], f"refusal vocabulary: {r['answer']}")
r = ask("Order revenue by warehouse name")
ok(r["status"] == "refuse" and "never substituted" in r["answer"]
   and "channel" in r["answer"], f"dimension refusal teaches: {r['answer']}")
r = ask("Revenue and orders")
ok(r["status"] == "refuse" and "multi-metric" in r["answer"]
   and "never invented at question time" in r["answer"], r)
# Sprint 9 wrong-answer shape: a same-named dimension elsewhere must not
# be substituted for the entity the question named.
from packages.query.plan import plan as make_plan
pack = {"metrics": {"revenue": {"name": "revenue", "label": "Revenue",
                                "synonyms": [], "version": 1, "description": "x",
                                "dimensions_allowed": ["product.name"],
                                "time_dimension": "sales.created_at"}},
        "entities": {"product": {"name": "product", "table": "products",
                                 "dimensions": [{"name": "name",
                                                 "column": "products.name"}],
                                 "pii_columns": []}},
        "joins": []}
p = make_plan("Revenue by distribution center name", pack=pack)
ok(p.status == "refuse" and "product.name" in p.reason,
   f"Sprint 9 trap refuses and names the real dimension: {p.status} {p.reason}")
p = make_plan("Revenue by name", pack=pack)
ok(p.status == "answer" and p.dimensions == ["product.name"],
   "the exact certified phrase still answers")

# ---- PII override: a public store latitude, fixable without code
d = must("GET", f"{B}/objects/entity/store")
lat = next(x for x in d["columns"] if x["name"] == "latitude")
ok(lat["pii_suspected"] and "precise geo" in lat["pii_reason"], lat)
ov = must("POST", f"{B}/objects/entity/store/pii-override", json={
    "column": "stores.latitude", "pii_suspected": False,
    "reason": "public store location, published on our website", "editor": "t"})
ok(ov["crawl_flagged"] is True and ov["recertify_required"] is True, ov)
d = must("GET", f"{B}/objects/entity/store")
lat = next(x for x in d["columns"] if x["name"] == "latitude")
ok(not lat["pii_suspected"] and lat["crawl_pii_suspected"]
   and lat["observed_values"] is None,
   "override applies, crawl call kept, values never resurrected")
ok("stores.latitude" not in d["object"]["pii_columns"]
   and d["object"]["pii_overrides"], "draft entity follows the human")
log = (ws_mod.WS_ROOT / wid / "pack" / "review_log.jsonl").read_text()
ok('"pii_override"' in log and "public store location" in log, "override audited")
r = c.post(f"{B}/objects/entity/store/pii-override", json={
    "column": "stores.longitude", "pii_suspected": False, "reason": "",
    "editor": "t"})
ok(r.status_code == 422, "an override without a reason is refused")

# ---- certifying a demoted draft: allowed, warned, audited
r = certify("sum_orders_sequence_number", acknowledge_warning=True)
ok(r["warnings"] and "probably_not" in r["warnings"][0], r["warnings"])

# ---- bulk reject yes, bulk certify NO anywhere
before = must("GET", f"{B}/review-queue")["queue"]
junk = [x for x in before if x["tier"] == "probably_not" and x["kind"] == "metric"]
r = must("POST", f"{B}/review-queue/bulk-reject", json={
    "reviewer": "t", "reason": "drafter demotions reviewed; not metrics",
    "tier": "probably_not", "kind": "metric"})
ok(r["count"] == len(junk), f"bulk rejected {r['count']} of {len(junk)}")
after = must("GET", f"{B}/review-queue")["queue"]
ok(not [x for x in after if x["tier"] == "probably_not" and x["kind"] == "metric"],
   "tier cleared from the queue")
if junk:
    f = ws_mod.WS_ROOT / wid / "draft-pack" / "metrics" / f"{junk[0]['name']}.yml"
    ok(f.exists() and "rejected" in f.read_text(),
       "rejected drafts are kept with their reason, never deleted")
ok('"bulk_reject"' in (ws_mod.WS_ROOT / wid / "pack" / "review_log.jsonl").read_text(),
   "bulk reject audited")
paths = [getattr(rt, "path", "") for rt in app.routes]
ok(not any("bulk" in p and "certify" in p for p in paths),
   f"a bulk-certify endpoint exists: {paths}")
web = "\n".join(p.read_text() for p in (ROOT / "apps/web/app").rglob("*.tsx"))
ok("bulk-certify" not in web and "bulkCertify" not in web
   and "Certify all" not in web, "a bulk-certify control exists in the UI")
r = c.post(f"{B}/review-queue/bulk-reject", json={"reviewer": "t", "reason": "x"})
ok(r.status_code == 422, "bulk reject never guesses its set")

# ---- BigQuery SAFE_DIVIDE, offline against a fake pack (no GCP, no caps moved)
from packages.query.generic_compile import compile_metric
def _m(name, agg, expr, filters=None):
    return {"name": name, "label": name, "description": "x", "version": 1,
            "status": "certified", "measure": {"agg": agg, "expr": expr,
                                               "filters": filters or []},
            "time_dimension": "data-proj.shop.orders.created_at",
            "time_dimension_type": "TIMESTAMP",
            "dimensions_allowed": ["order.channel"], "grains": ["month"]}
bq_pack = {"metrics": {
               "done": _m("done", "count", "data-proj.shop.orders.id",
                          [{"column": "data-proj.shop.orders.status",
                            "op": "in", "values": ["Complete"]}]),
               "all_orders": _m("all_orders", "count", "data-proj.shop.orders.id")},
           "entities": {"order": {"name": "order", "table": "data-proj.shop.orders",
                                  "dimensions": [{"name": "channel",
                                                  "column": "data-proj.shop.orders.channel"}]}},
           "joins": []}
ratio = {"name": "conv", "label": "Conv", "description": "x", "version": 1,
         "measure": {"agg": "derived", "expr": "done / all_orders", "filters": []},
         "derived": {"kind": "ratio", "numerator": {"name": "done", "version": 1},
                     "denominator": {"name": "all_orders", "version": 1},
                     "base_table": "data-proj.shop.orders",
                     "zero_denominator": "null"},
         "time_dimension": "data-proj.shop.orders.created_at",
         "time_dimension_type": "TIMESTAMP",
         "dimensions_allowed": ["order.channel"]}
sql = compile_metric("conv", ratio, bq_pack, dimension="order.channel",
                     dialect="bigquery")
ok("SAFE_DIVIDE(COUNT(CASE WHEN" in sql and "t0.`status` IN ('Complete')" in sql
   and "`data-proj.shop.orders` AS t0" in sql and "NULLIF" not in sql, sql)
sql_pg = compile_metric("conv", {**ratio, "time_dimension": "shop.orders.created_at"},
                        {"metrics": {k: {**v,
                                         "measure": {**v["measure"],
                                                     "expr": v["measure"]["expr"].replace("data-proj.", ""),
                                                     "filters": [{**f, "column": f["column"].replace("data-proj.", "")}
                                                                 for f in v["measure"]["filters"]]},
                                         "time_dimension": "shop.orders.created_at"}
                                     for k, v in bq_pack["metrics"].items()},
                         "entities": {}, "joins": []}, dialect="postgres")
ok("CAST(COUNT(CASE WHEN" in sql_pg and "AS NUMERIC) / NULLIF(COUNT(" in sql_pg, sql_pg)

# ---- Postgres exactness on a disposable cluster, when one is named
pg_note = "skipped (set VERITY_SPRINT10_PG_DSN to a disposable Postgres)"
if os.environ.get("VERITY_SPRINT10_PG_DSN"):
    import psycopg
    con = psycopg.connect(os.environ["VERITY_SPRINT10_PG_DSN"], autocommit=True)
    with con.cursor() as cur:
        cur.execute("DROP SCHEMA IF EXISTS s10_test CASCADE; CREATE SCHEMA s10_test")
        cur.execute("""CREATE TABLE s10_test.orders (order_id int PRIMARY KEY,
                       status text, channel text, amount numeric, ordered_at date)""")
        cur.executemany("INSERT INTO s10_test.orders VALUES (%s,%s,%s,%s,%s)",
                        [(i, "cancelled" if i % 3 == 2 or i % 5 == 0 else "completed",
                          ("web", "store", "partner")[i % 3], 10.0 + i,
                          f"2026-{1 + i % 6:02d}-15") for i in range(1, 121)])
        cur.execute("SELECT count(*) FILTER (WHERE status='completed')::numeric "
                    "/ count(*) FROM s10_test.orders")
        exp_conv = float(cur.fetchone()[0])
        cur.execute("""SELECT channel, CASE WHEN count(*) FILTER
                       (WHERE status='completed') = 0 THEN NULL
                       ELSE sum(amount) FILTER (WHERE status='completed')
                       / count(*) FILTER (WHERE status='completed') END
                       FROM s10_test.orders GROUP BY channel""")
        exp_aov = {k: (float(v) if v is not None else None) for k, v in cur.fetchall()}
    def _pg(name, agg, expr, filters=None):
        return {"name": name, "label": name, "description": "x", "version": 1,
                "status": "certified",
                "measure": {"agg": agg, "expr": expr, "filters": filters or []},
                "time_dimension": "s10_test.orders.ordered_at",
                "dimensions_allowed": ["order.channel"], "grains": ["month"]}
    done_f = [{"column": "s10_test.orders.status", "op": "in", "values": ["completed"]}]
    pg_pack = {"metrics": {"done": _pg("done", "count", "s10_test.orders.order_id", done_f),
                           "all_o": _pg("all_o", "count", "s10_test.orders.order_id"),
                           "rev": _pg("rev", "sum", "s10_test.orders.amount", done_f)},
               "entities": {"order": {"name": "order", "table": "s10_test.orders",
                                      "dimensions": [{"name": "channel",
                                                      "column": "s10_test.orders.channel"}]}},
               "joins": []}
    def _ratio(name, num, den):
        return {"name": name, "label": name, "description": "x", "version": 1,
                "measure": {"agg": "derived", "expr": f"{num} / {den}", "filters": []},
                "derived": {"kind": "ratio", "numerator": {"name": num, "version": 1},
                            "denominator": {"name": den, "version": 1},
                            "base_table": "s10_test.orders",
                            "zero_denominator": "null"},
                "time_dimension": "s10_test.orders.ordered_at",
                "dimensions_allowed": ["order.channel"]}
    with con.cursor() as cur:
        cur.execute(compile_metric("conv", _ratio("conv", "done", "all_o"),
                                   pg_pack, dialect="postgres"))
        got = float(cur.fetchone()[0])
        ok(abs(got - exp_conv) < 1e-9,
           f"Postgres conversion exact (no integer division): {got} vs {exp_conv}")
        cur.execute(compile_metric("aov", _ratio("aov", "rev", "done"), pg_pack,
                                   dimension="order.channel", dialect="postgres"))
        got = {k: (float(v) if v is not None else None) for k, v, _d in cur.fetchall()}
        ok(got["partner"] is None
           and all(abs(got[k] - v) < 1e-9 for k, v in exp_aov.items() if v is not None),
           f"Postgres grouped ratio + zero denominator: {got} vs {exp_aov}")
        cur.execute("DROP SCHEMA s10_test CASCADE")
    con.close()
    pg_note = "Postgres conversion + grouped zero-denominator exact vs independent SQL"

print(f"SPRINT 10 DERIVED+PHRASING TESTS PASSED: {N[0]} checks | {pg_note}")
