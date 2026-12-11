"""Sprint 10 draft-quality + PII tests.

Training-visible shapes only (the causes Pagila/theLook/messy measured,
rebuilt as synthetic fixtures — no holdout schema is looked at here):
list views duplicating base tables, an aggregated view whose measures are
real, a dbt-mart-shaped fact view that must NOT be demoted, a rollup with
its double-count warning, junction/reference/unpopulated, flags, sequences
that reset, *_ref keys, ages, catalogue prices, durations, avg drafts in
review only, ratio proposals inert in review, real confidence ordering,
and the PII checklist including the three live theLook misses.
Run: python3 -m packages.pipelines.test_sprint10_draft"""
import pathlib, sqlite3, sys, tempfile
import yaml
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from packages.pipelines.crawl import apply_pii_context, crawl_connection, pii_reason
from packages.pipelines.draft import run_draft
from packages.pipelines.roles import TIER_ORDER, classify_tables

N = [0]
def ok(cond, msg):
    N[0] += 1
    assert cond, msg


def col(name, type="text", pk=False, fk=None, distinct=None, mn=None, mx=None,
        observed=None, candidate=False):
    prof = {"distinct_count": distinct, "null_count": 0, "null_rate": 0.0}
    if mn is not None: prof["min"] = mn
    if mx is not None: prof["max"] = mx
    if observed is not None: prof["observed_values"] = observed
    c = {"name": name, "type": type, "nullable": not pk, "primary_key": pk,
         "foreign_key": ({"table": fk[0], "column": fk[1]} if fk else None),
         "profile": prof}
    if candidate: c["candidate_key"] = True
    return c


def table(name, cols, rows, kind="table", schema="public"):
    t = {"name": name, "schema": schema, "qualified_name": f"{schema}.{name}",
         "kind": kind, "is_partition": False, "row_count": rows,
         "row_count_approx": False, "columns": cols}
    return apply_pii_context(t)


def fixture():
    T = []
    T.append(table("category", [col("category_id", "integer", pk=True, distinct=16),
                                col("name", distinct=16), col("last_update", "timestamp")], 16))
    T.append(table("city", [col("city_id", "integer", pk=True, distinct=600),
                            col("city", distinct=600),
                            col("country_id", "integer", fk=("public.country", "country_id"), distinct=109),
                            col("last_update", "timestamp")], 600))
    T.append(table("country", [col("country_id", "integer", pk=True, distinct=109),
                               col("country", distinct=109), col("last_update", "timestamp")], 109))
    T.append(table("customer", [
        col("customer_id", "integer", pk=True, distinct=599),
        col("first_name", distinct=500), col("last_name", distinct=500),
        col("email", distinct=599), col("age", "integer", distinct=60, mn=18, mx=80),
        col("active", "integer", distinct=2, mn=0, mx=1),
        col("city_id", "integer", fk=("public.city", "city_id"), distinct=400),
        col("notes", distinct=300), col("create_date", "date"),
        col("last_update", "timestamp")], 599))
    T.append(table("film", [
        col("film_id", "integer", pk=True, distinct=1000),
        col("title", distinct=1000), col("description", distinct=1000),
        col("category_id", "integer", fk=("public.category", "category_id"), distinct=16),
        col("rental_rate", "numeric", distinct=3, mn=0.99, mx=4.99),
        col("length", "integer", distinct=80, mn=46, mx=185),
        col("rental_duration", "integer", distinct=5, mn=3, mx=7),
        col("replacement_cost", "numeric", distinct=50, mn=9.99, mx=29.99),
        col("rating", distinct=5, observed=["G", "PG", "R"]),
        col("last_update", "timestamp")], 1000))
    T.append(table("film_category", [
        col("film_id", "integer", pk=True, fk=("public.film", "film_id"), distinct=1000),
        col("category_id", "integer", pk=True, fk=("public.category", "category_id"), distinct=16),
        col("last_update", "timestamp")], 1000))
    T.append(table("inventory", [
        col("inventory_id", "integer", pk=True, distinct=4581),
        col("film_id", "integer", fk=("public.film", "film_id"), distinct=958),
        col("store_id", "integer", distinct=2), col("last_update", "timestamp")], 4581))
    T.append(table("rental", [
        col("rental_id", "integer", pk=True, distinct=16044),
        col("rental_date", "timestamp"), col("return_date", "timestamp"),
        col("inventory_id", "integer", fk=("public.inventory", "inventory_id"), distinct=4581),
        col("customer_id", "integer", fk=("public.customer", "customer_id"), distinct=599),
        col("staff_id", "integer", distinct=2), col("last_update", "timestamp")], 16044))
    T.append(table("payment", [
        col("payment_id", "integer", pk=True, distinct=16049),
        col("customer_id", "integer", fk=("public.customer", "customer_id"), distinct=599),
        col("rental_id", "integer", fk=("public.rental", "rental_id"), distinct=16044),
        col("amount", "numeric", distinct=40, mn=0.99, mx=11.99),
        col("payment_date", "timestamp")], 16049))
    T.append(table("events", [
        col("id", "integer", pk=True, distinct=200000),
        col("user_id", "integer", distinct=5000),
        col("sequence_number", "integer", distinct=12, mn=1, mx=12),
        col("session_id", distinct=40000), col("ip_address", distinct=30000),
        col("user_agent", distinct=900), col("event_type", distinct=4),
        col("created_at", "timestamp")], 200000))
    T.append(table("orders_v2", [
        col("order_uuid", distinct=2000), col("customer_ref", "integer", distinct=300, mn=1, mx=300),
        col("status", distinct=3, observed=["completed", "cancelled", "pending"]),
        col("channel", distinct=3), col("gross_amt", "numeric", distinct=900, mn=50, mx=950),
        col("net_amt", "numeric", distinct=800, mn=45, mx=850),
        col("placed_on", "date")], 2000, schema="ops"))
    T.append(table("daily_order_rollup", [
        col("placed_on", "date", distinct=45), col("status", distinct=3),
        col("orders", "integer", distinct=40, mn=1, mx=90),
        col("gross", "numeric", distinct=200, mn=100, mx=9000)],
        225, kind="view", schema="ops"))
    T.append(table("customer_list", [
        col("id", "integer", distinct=599), col("name", distinct=599),
        col("address", distinct=599), col("phone", distinct=599),
        col("city", distinct=400), col("country", distinct=100),
        col("notes", distinct=300), col("sid", "integer", distinct=2)],
        599, kind="view"))
    T.append(table("film_list", [
        col("fid", "integer", distinct=997), col("title", distinct=997),
        col("description", distinct=997), col("category", distinct=16),
        col("price", "numeric", distinct=3, mn=0.99, mx=4.99),
        col("length", "integer", distinct=80, mn=46, mx=185),
        col("rating", distinct=5), col("actors", distinct=997)], 997, kind="view"))
    T.append(table("sales_by_store", [
        col("store", distinct=2), col("manager", distinct=2),
        col("total_sales", "numeric", distinct=2, mn=30000, mx=34000)], 2, kind="view"))
    T.append(table("sales_by_film_category", [
        col("category", distinct=16),
        col("total_sales", "numeric", distinct=16, mn=1000, mx=5000)], 16, kind="view"))
    mv = table("rental_by_category", [
        col("category", distinct=None),
        col("total_sales", "numeric", distinct=None)], None, kind="materialized_view")
    for c in mv["columns"]:
        c["profile"]["profile_skipped"] = (
            'profiling query failed (ObjectNotInPrerequisiteState: '
            'materialized view "rental_by_category" has not been populated)')
    T.append(mv)
    # The dbt mart trap: a VIEW that is the intended fact source.
    T.append(table("fct_orders", [
        col("order_id", "integer", distinct=50000, candidate=True),
        col("customer_id", "integer", distinct=4000),
        col("ordered_at", "timestamp"), col("status", distinct=3),
        col("revenue_amount", "numeric", distinct=9000, mn=5, mx=900),
        col("quantity", "integer", distinct=9, mn=1, mx=9)], 50000, kind="view"))
    T.append(table("stg_raw_import", [
        col("payload_name", distinct=100), col("amount", "numeric", distinct=100),
        col("loaded_at", "timestamp")], 5000))
    return {"dialect": "postgres", "schemas": ["public", "ops"], "tables": T,
            "crawl_notes": []}


g = fixture()
roles = classify_tables(g["tables"])
R = {k.rsplit(".", 1)[-1]: v["role"] for k, v in roles.items()}
for name, want in [("category", "reference"), ("city", "reference"),
                   ("country", "reference"), ("customer", "dimension"),
                   ("film", "dimension"), ("film_category", "junction"),
                   ("inventory", "dimension"), ("rental", "fact"),
                   ("payment", "fact"), ("events", "fact"),
                   ("orders_v2", "fact"), ("daily_order_rollup", "rollup"),
                   ("customer_list", "list_view"), ("film_list", "list_view"),
                   ("sales_by_store", "aggregated_view"),
                   ("sales_by_film_category", "aggregated_view"),
                   ("rental_by_category", "unpopulated"),
                   ("fct_orders", "fact"), ("stg_raw_import", "staging")]:
    ok(R[name] == want, f"role {name}: {R[name]} != {want} "
                        f"({[v['role_reason'] for k, v in roles.items() if k.endswith(name)]})")
ok(all(v["role_reason"] for v in roles.values()), "every role carries a reason")
ok(roles["public.customer_list"].get("duplicate_of") == "public.customer",
   f"list view named as duplicate: {roles['public.customer_list'].get('duplicate_hint')}")
ok("DOUBLE-COUNT" in roles["ops.daily_order_rollup"]["role_reason"],
   "rollup carries the double-count warning")

out = pathlib.Path(tempfile.mkdtemp()) / "draft-pack"
report = run_draft(g, out)
M = {m["name"]: m for m in
     (yaml.safe_load(f.read_text()) for f in (out / "metrics").glob("*.yml"))}

def tier(name, want):
    ok(name in M, f"{name} not drafted (demoted drafts are never deleted)")
    ok(M[name]["tier"] == want,
       f"{name}: tier {M[name]['tier']} != {want} — {M[name]['tier_reason']}")
    ok(bool(M[name]["tier_reason"]), f"{name} has no tier reason")

# Recommended: fact counts/sums, actor distincts, aggregated measures, mart.
for n in ("count_rental", "count_payment", "sum_payment_amount",
          "distinct_payment_customers", "count_events", "count_orders_v2",
          "sum_orders_v2_gross_amt", "sum_sales_by_store_total_sales",
          "sum_sales_by_film_category_total_sales", "count_fct_orders",
          "sum_fct_orders_revenue_amount", "sum_fct_orders_quantity"):
    tier(n, "recommended")
# Review: dimension counts, every avg, ratio proposals.
for n in ("count_customer", "count_film", "count_inventory",
          "avg_customer_age", "avg_film_length", "avg_film_rental_duration",
          "avg_film_replacement_cost", "avg_film_rental_rate",
          "average_payment_amount"):
    tier(n, "review")
# Probably not: the measured junk classes, each with its reason.
for n in ("count_category", "count_city", "count_country", "count_film_category",
          "count_customer_list", "count_film_list", "sum_film_list_length",
          "sum_film_list_price", "count_sales_by_store",
          "count_sales_by_film_category", "count_rental_by_category",
          "sum_rental_by_category_total_sales", "count_daily_order_rollup",
          "sum_daily_order_rollup_gross", "sum_customer_active",
          "sum_customer_age", "sum_film_length", "sum_film_rental_duration",
          "sum_film_replacement_cost", "sum_film_rental_rate",
          "sum_events_sequence_number", "sum_orders_v2_customer_ref",
          "count_stg_raw_import"):
    tier(n, "probably_not")

ok(all(m["tier"] == "review" for m in M.values()
       if m["measure"]["agg"] == "avg"), "avg drafts are review-tier only")
ok("flag" in M["sum_customer_active"]["tier_reason"]
   and M["sum_customer_active"]["non_additive"]["kind"] == "flag", "flag reason")
ok("resets" in M["sum_events_sequence_number"]["tier_reason"],
   "per-session sequence (distinct << rows) still caught")
ok("key" in M["sum_orders_v2_customer_ref"]["tier_reason"], "*_ref key reason")
ok("DOUBLE-COUNT" in M["sum_daily_order_rollup_gross"]["tier_reason"],
   "rollup metric warning in YAML")
ok(M["count_customer_list"].get("duplicate_of") == "public.customer",
   "duplicate_of in metric YAML")
# Session/IP/user-agent never become metrics or dimensions.
ok(not any("session" in n or "ip_address" in n for n in M), "tracking ids drafted nothing")
ents = {e["name"]: e for e in
        (yaml.safe_load(f.read_text()) for f in (out / "entities").glob("*.yml"))}
ok("public.events.session_id" in ents["event"]["pii_columns"]
   and ents["event"]["pii_column_reasons"]["public.events.session_id"],
   "session_id flagged with reason on the entity")
ok(all(d["name"] not in ("session_id", "ip_address", "user_agent")
       for d in ents["event"]["dimensions"]), "tracking ids are not dimensions")
ok(ents["customer"]["table_role"] == "dimension", "entity role in YAML")

# Ratio proposal: review, inert, structured, counted in the denominator.
p = M["average_payment_amount"]
ok(p["derived"]["kind"] == "ratio" and p["derived"]["proposal"] is True
   and p["derived"]["numerator"] == {"name": "sum_payment_amount", "version": None}
   and p["derived"]["denominator"]["name"] == "count_payment"
   and p["derived"]["base_table"] == "public.payment", p["derived"])
ok(report["metric_tiers"]["review"] >= 1
   and sum(report["metric_tiers"].values()) == report["counts"]["metrics"],
   "proposals count in the denominator honestly")

# Confidence: bands per tier, and it actually ranks inside a tier.
bands = {"recommended": (0.70, 0.95), "review": (0.45, 0.69),
         "probably_not": (0.05, 0.44)}
for m in M.values():
    lo, hi = bands[m["tier"]]
    ok(lo <= m["confidence"] <= hi, f"{m['name']} confidence {m['confidence']} outside {m['tier']}")
rec = [m["confidence"] for m in M.values() if m["tier"] == "recommended"]
ok(len(set(rec)) >= 4, f"confidence is decorative again: {sorted(set(rec))}")
ok(M["sum_payment_amount"]["confidence"] > M["count_events"]["confidence"]
   or M["sum_payment_amount"]["confidence"] != M["count_rental"]["confidence"],
   "evidence separates recommended metrics")
q = report["review_queue_recommended_first"]
ok(q == sorted(q, key=lambda x: (TIER_ORDER[x["tier"]], -x["confidence"],
                                 x["kind"], x["name"])),
   "queue is recommended-first, confidence-ranked inside tiers")
ok(q[0]["tier"] == "recommended" and q[-1]["tier"] == "probably_not",
   "a pilot meets the defensible metrics first, the junk last")
ok(all(x["tier_reason"] for x in q), "every queue item shows its work")

# Drafted synonyms: exact phrases, plural counts, no bare singular trap.
ok("rentals" in M["count_rental"]["synonyms"]
   and "how many rentals" in M["count_rental"]["synonyms"]
   and "rental" not in M["count_rental"]["synonyms"],
   f"count synonyms: {M['count_rental']['synonyms']}")
ok("total payment amount" in M["sum_payment_amount"]["synonyms"], "sum synonyms")
ok("amount per payment" in p["synonyms"], "ratio synonyms")

# Name hints are never sole evidence: a list-named fact and a fact-named
# lookup classify by shape.
g2 = {"tables": [
    table("order_list", [col("order_id", "integer", pk=True, distinct=9000),
                         col("customer_id", "integer", distinct=900),
                         col("ordered_at", "timestamp"),
                         col("amount", "numeric", distinct=800, mn=1, mx=500)], 9000),
    table("fct_status", [col("status_id", "integer", pk=True, distinct=4),
                         col("label", distinct=4)], 4),
    table("ticket", [col("ticket_id", "integer", pk=True, distinct=3000),
                     col("fct_status_id", "integer", distinct=4),
                     col("opened_at", "timestamp"),
                     col("fee_amount", "numeric", distinct=300, mn=1, mx=99)], 3000)]}
r2 = classify_tables(g2["tables"])
ok(r2["public.order_list"]["role"] == "fact",
   f"list hint alone demoted a fact: {r2['public.order_list']}")
ok(r2["public.fct_status"]["role"] != "fact",
   f"fact hint alone promoted a lookup: {r2['public.fct_status']}")

# ---------------------------------------------------------------- PII checklist
people = ["id", "name", "email", "notes", "latitude", "longitude"]
for c, ctx, want in [
        ("latitude", None, True), ("longitude", None, True), ("lat", None, True),
        ("lng", None, True), ("lon", None, True), ("geo_point", None, True),
        ("coordinates", None, True), ("store_latitude", None, True),
        ("session_id", None, True), ("device_id", None, True),
        ("visitor_id", None, True), ("cookie_id", None, True),
        ("fingerprint", None, True), ("advertising_id", None, True),
        ("anonymous_id", None, True), ("ip", None, True),
        ("ip_address", None, True), ("client_ip", None, True),
        ("remote_addr", None, True), ("user_agent", None, True),
        ("name", people, True), ("notes", people, True),
        ("comment", people, True), ("bio", people, True),
        ("message", people, True), ("description", people, True),
        # false positives that must stay ordinary columns
        ("name", ["category_id", "name", "last_update"], False),
        ("category_name", None, False), ("description", ["title", "description"], False),
        ("notes", ["order_id", "notes", "amount"], False),
        ("customer_id", None, False), ("address_id", None, False),
        ("email_status", None, False), ("device_type", None, False),
        ("latency_ms", None, False), ("city", None, False), ("state", None, False),
        ("country", None, False), ("region", None, False), ("ad_id", None, False),
        ("filename", None, False), ("session_count", None, False),
        ("session_duration", None, False), ("ip_count", None, False)]:
    got = pii_reason(c, ctx)
    ok(bool(got) == want, f"PII {c} ctx={bool(ctx)}: {got!r}, wanted flagged={want}")
    if want:
        ok(len(got) > 20, f"PII {c} flag has no real reason")

# Counts-only invariant through a real crawl, context flags included.
db = pathlib.Path(tempfile.mkdtemp()) / "pii.db"
con = sqlite3.connect(db)
con.executescript("""
CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, email TEXT,
                    latitude REAL, longitude REAL, notes TEXT, city TEXT);
CREATE TABLE category (id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE events (id INTEGER PRIMARY KEY, session_id TEXT, ip_address TEXT,
                     user_agent TEXT, event_type TEXT, created_at TIMESTAMP);
""")
con.executemany("INSERT INTO users VALUES (?,?,?,?,?,?,?)",
                [(i, f"Person {i}", f"p{i}@x.example", 30.1 + i / 100, -97.1,
                  f"private note {i}", "Austin") for i in range(1, 30)])
con.executemany("INSERT INTO category VALUES (?,?)",
                [(i, f"cat-{i}") for i in range(1, 6)])
con.executemany("INSERT INTO events VALUES (?,?,?,?,?,?)",
                [(i, f"sess-{i}", "10.0.0.1", "Mozilla/5.0", "click",
                  "2026-01-01") for i in range(1, 30)])
con.commit()
graph = crawl_connection(con, "sqlite", include_samples=True)
con.close()
cols = {f"{t['name']}.{c['name']}": c for t in graph["tables"] for c in t["columns"]}
for name in ("users.name", "users.email", "users.latitude", "users.longitude",
             "users.notes", "events.session_id", "events.ip_address",
             "events.user_agent"):
    prof = cols[name]["profile"]
    ok(prof["pii_suspected"] and prof["pii_reason"], f"{name} not flagged with reason")
    ok("observed_values" not in prof and "min" not in prof and "max" not in prof
       and prof.get("samples") == ["***masked***"],
       f"{name} leaked values: {prof}")
ok(not cols["category.name"]["profile"]["pii_suspected"]
   and cols["category.name"]["profile"].get("observed_values"),
   "category.name stays a dimension with observed values")
ok(not cols["users.city"]["profile"]["pii_suspected"], "city stays a dimension")
blob = str(graph)
ok("Person 1" not in blob and "private note" not in blob and "sess-1" not in blob
   and "10.0.0.1" not in blob, "a PII value reached the schema graph")

print(f"SPRINT 10 DRAFT+PII TESTS PASSED: {N[0]} checks | fixture tiers "
      f"{report['metric_tiers']} of {report['counts']['metrics']} metrics | "
      f"roles {sorted(set(R.values()))}")
