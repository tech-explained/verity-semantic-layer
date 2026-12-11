"""Sprint 8 unseen-warehouse benchmark runner.

Cases, human-session actions, and expected-value SQL were pre-registered in
sprint8_benchmark.json BEFORE any Sprint 8 code changed (see
docs/benchmarks/sprint-8-preregistration.md). This runner only executes them:
through the real HTTP API the UI calls, with a read-only Postgres role, and
expected values computed by independent SQL. Misses are reported as misses.

Usage (API already running, Pagila loaded, throwaway cluster):
  VERITY_BENCH_ADMIN_DSN='postgresql://postgres:@/postgres?host=/tmp/verity8/pgdata' \
  python3 -m packages.evals.sprint8_benchmark --api http://127.0.0.1:8000 \
      --out /tmp/verity8/benchmark-results.json
The admin DSN is used only to create the synthetic messy database and the
read-only role; Verity itself only ever receives read-only DSNs.
"""
import argparse, json, os, pathlib, sys, time, urllib.parse
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
import httpx, psycopg

HERE = pathlib.Path(__file__).parent
SPEC = json.loads((HERE / "sprint8_benchmark.json").read_text())

def dsn_for(admin, db, user=None):
    p = urllib.parse.urlparse(admin)
    netloc = (user or p.username or "postgres") + ("@" if True else "")
    return urllib.parse.urlunparse(p._replace(netloc=netloc, path="/" + db))

def setup_messy(admin):
    con = psycopg.connect(admin, autocommit=True)
    with con.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname='verity_messy'")
        if cur.fetchone():
            cur.execute("DROP DATABASE verity_messy WITH (FORCE)")
        cur.execute("CREATE DATABASE verity_messy")
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname='verity_ro'")
        if not cur.fetchone():
            cur.execute("CREATE ROLE verity_ro LOGIN")
    con.close()
    con = psycopg.connect(dsn_for(admin, "verity_messy"))
    with con.cursor() as cur:
        cur.execute("""
        CREATE SCHEMA ops; CREATE SCHEMA crm; CREATE SCHEMA secret_hr;
        CREATE TABLE secret_hr.employees (emp_id int, full_name text, ssn text, salary numeric);
        INSERT INTO secret_hr.employees SELECT i, 'Person '||i, '000-00-'||lpad(i::text,4,'0'), 50000+i*100
          FROM generate_series(1,40) i;
        CREATE TABLE crm.customers (cust_id int, email text, full_name text, region text,
                                    signup_date date, is_active boolean);
        INSERT INTO crm.customers SELECT i, 'c'||i||'@example.invalid', 'Customer '||i,
          (ARRAY['north','south','east','west'])[1+i%4], date '2024-01-01' + (i*3), i%9<>0
          FROM generate_series(1,300) i;
        CREATE TABLE ops.orders_v2 (order_uuid text, customer_ref int, status text, channel text,
          gross_amt numeric(10,2), net_amt numeric(10,2), is_deleted boolean,
          deleted_at timestamptz, placed_on date);
        INSERT INTO ops.orders_v2 SELECT 'ord-'||i, 1+i%300,
          (ARRAY['completed','completed','completed','cancelled','pending'])[1+i%5],
          (ARRAY['web','store','partner'])[1+i%3],
          50 + (i*37 % 900) + (i%10)/10.0, 45 + (i*31 % 800) + (i%10)/10.0,
          i%23=0, CASE WHEN i%23=0 THEN timestamptz '2026-11-20 10:00+00' END,
          date '2026-01-05' + (i*7 % 315)
          FROM generate_series(1,2000) i;
        CREATE TABLE ops.line_items (id int, order_ref text, sku text, qty int, unit_price numeric(8,2));
        INSERT INTO ops.line_items SELECT i, 'ord-'||(1+i%2000), 'SKU-'||(i%80), 1+i%5, 9.99+(i%40)
          FROM generate_series(1,5000) i;
        CREATE VIEW ops.daily_order_rollup AS
          SELECT placed_on, status, count(*) AS orders, sum(gross_amt) AS gross
          FROM ops.orders_v2 GROUP BY placed_on, status;
        GRANT CONNECT ON DATABASE verity_messy TO verity_ro;
        GRANT USAGE ON SCHEMA ops, crm TO verity_ro;
        GRANT SELECT ON ALL TABLES IN SCHEMA ops, crm TO verity_ro;
        """)
    con.commit(); con.close()

# Draft-quality judgments, made after seeing the draft list (the questions were
# frozen before; judging draft usefulness is inherently after the fact, and the
# rule is stated so it can be argued with):
#   as_is      correct definition, plausible business use, no filter decision needed
#   after_edit real metric once a human names it / decides filters / defines it
#   junk       no plausible certified use (list views, junction/reference counts,
#              sums of lengths/durations/flags/catalogue prices, unpopulated matview)
PAGILA_JUDGMENTS = {
 "as_is": ["count_actor", "count_category", "count_film", "count_inventory",
           "count_language", "count_payment", "count_rental", "count_store"],
 "after_edit": ["count_customer", "count_staff", "count_film_actor",
           "distinct_payment_customers", "distinct_rental_customers",
           "sum_payment_amount", "sum_film_replacement_cost",
           "sum_sales_by_film_category_total_sales", "sum_sales_by_store_total_sales"],
 "junk": ["count_actor_info", "count_address", "count_city", "count_country",
           "count_customer_list", "count_film_category", "count_film_list",
           "count_nicer_but_slower_film_list", "count_rental_by_category",
           "count_sales_by_film_category", "count_sales_by_store", "count_staff_list",
           "sum_customer_active", "sum_film_length", "sum_film_list_length",
           "sum_film_list_price", "sum_film_rental_duration",
           "sum_nicer_but_slower_film_list_length", "sum_nicer_but_slower_film_list_price",
           "sum_rental_by_category_total_sales"],
}
MESSY_JUDGMENTS = {
 "as_is": [],
 "after_edit": ["count_orders_v2", "count_customers", "sum_orders_v2_gross_amt",
                "sum_orders_v2_net_amt", "sum_line_items_qty", "count_line_items"],
 "junk": ["count_daily_order_rollup", "sum_daily_order_rollup_orders",
          "sum_daily_order_rollup_gross", "sum_orders_v2_customer_ref"],
}

class Bench:
    def __init__(self, api):
        self.c = httpx.Client(base_url=api, timeout=120, trust_env=False)
        self.responses = []
    def call(self, method, path, **kw):
        r = self.c.request(method, path, **kw)
        self.responses.append(r.text)
        return r
    def must(self, method, path, **kw):
        r = self.call(method, path, **kw)
        assert r.status_code == 200, f"{method} {path}: {r.status_code} {r.text[:400]}"
        return r.json()

def human_session(b, name, dsn, schemas, session, certifier="benchmark-human@example.com"):
    t0 = time.time()
    body = {"name": name, "type": "postgres", "dsn": dsn}
    if schemas: body["schemas"] = schemas
    ws = b.must("POST", "/v1/connections", json=body)
    wid = ws["id"]
    queue = b.must("GET", f"/v1/workspaces/{wid}/review-queue")["queue"]
    drafted = {"entities": [x["name"] for x in queue if x["kind"] == "entity"],
               "joins": [x["name"] for x in queue if x["kind"] == "join"],
               "metrics": [x["name"] for x in queue if x["kind"] == "metric"]}
    pre = b.must("POST", f"/v1/workspaces/{wid}/ask",
                 json={"question": "sum payment amount" if name == "pagila" else "gross order amount"})
    notes = []
    for ent in session["certify_entities"]:
        r = b.call("POST", f"/v1/workspaces/{wid}/review-queue/entity/{ent}/certify",
                   json={"certifier": certifier})
        if r.status_code != 200: notes.append(f"entity {ent}: {r.status_code} {r.text[:200]}")
    for j in session.get("certify_joins_if_present", []):
        if j in drafted["joins"]:
            r = b.call("POST", f"/v1/workspaces/{wid}/review-queue/join/{j}/certify",
                       json={"certifier": certifier})
            if r.status_code != 200: notes.append(f"join {j}: {r.status_code} {r.text[:200]}")
        else:
            notes.append(f"join {j}: not drafted")
    previews = {}
    for metric, updates in session["metrics"].items():
        if metric not in drafted["metrics"]:
            notes.append(f"metric {metric}: NOT DRAFTED"); continue
        r = b.call("PATCH", f"/v1/workspaces/{wid}/objects/metric/{metric}",
                   json={"updates": updates, "editor": certifier})
        if r.status_code != 200:
            notes.append(f"edit {metric}: {r.status_code} {r.text[:300]}"); continue
        pv = b.call("POST", f"/v1/workspaces/{wid}/objects/metric/{metric}/preview", json={})
        previews[metric] = pv.json() if pv.status_code == 200 else {"error": pv.text[:300]}
        r = b.call("POST", f"/v1/workspaces/{wid}/review-queue/metric/{metric}/certify",
                   json={"certifier": certifier})
        if r.status_code != 200: notes.append(f"certify {metric}: {r.status_code} {r.text[:300]}")
    return {"workspace": ws, "wid": wid, "drafted": drafted, "notes": notes,
            "pre_certification_ask": pre, "previews": previews,
            "session_seconds": round(time.time() - t0, 2)}

def run_cases(b, wid, cases, admin_dsn):
    con = psycopg.connect(admin_dsn); con.read_only = True
    out = []
    for case in cases:
        r = b.must("POST", f"/v1/workspaces/{wid}/ask", json={"question": case["q"]})
        entry = {"q": case["q"], "expect": case["expect"], "got": r["status"],
                 "answer": r["answer"], "sql": r.get("sql")}
        ok = r["status"] == case["expect"]
        if ok and case["expect"] == "answer":
            with con.cursor() as cur:
                if "grouped_sql" in case:
                    cur.execute(case["grouped_sql"])
                    expected = {str(k): float(v) for k, v in cur.fetchall()}
                    got = {str(row["grp"]): float(row[case["metric"]])
                           for row in r["rows"] if row.get(case["metric"]) is not None}
                    entry["expected_groups"] = expected; entry["got_groups"] = got
                    ok = set(expected) == set(got) and all(
                        abs(expected[k] - got[k]) < 0.01 for k in expected)
                else:
                    cur.execute(case["sql"]); expected = float(cur.fetchone()[0])
                    got = r["rows"][0].get(case["metric"]) if r["rows"] else None
                    entry["expected"] = expected; entry["got_value"] = got
                    ok = got is not None and abs(float(got) - expected) < 0.01
            con.rollback()
        entry["pass"] = bool(ok)
        out.append(entry)
        print(("PASS " if ok else "MISS ") + f"[{case['expect']}->{r['status']}] {case['q']}"
              + ("" if ok else f"  :: {r['answer'][:180]}"))
    con.close()
    return out

def quality(drafted_metrics, judgments):
    placed = {m: k for k, ms in judgments.items() for m in ms}
    counts = {"as_is": 0, "after_edit": 0, "junk": 0, "unjudged": []}
    for m in drafted_metrics:
        if m in placed: counts[placed[m]] += 1
        else: counts["unjudged"].append(m)
    counts["total_drafted_metrics"] = len(drafted_metrics)
    counts["judgments"] = judgments
    return counts

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--out", default="/tmp/verity8/benchmark-results.json")
    args = ap.parse_args()
    admin = os.environ["VERITY_BENCH_ADMIN_DSN"]
    setup_messy(admin)
    b = Bench(args.api)
    results = {"preregistered_at": SPEC["preregistered_at"], "api": args.api}

    print("=== Pagila (unseen, read-only role) ===")
    pag = human_session(b, "pagila", dsn_for(admin, "pagila", "verity_ro"), None,
                        SPEC["pagila"]["human_session"])
    pag["cases"] = run_cases(b, pag["wid"], SPEC["pagila"]["cases"], dsn_for(admin, "pagila"))
    pag["draft_quality"] = quality(pag["drafted"]["metrics"], PAGILA_JUDGMENTS)
    results["pagila"] = pag

    print("=== Messy fixture (ops+crm allowlisted, secret_hr not) ===")
    mes = human_session(b, "messy", dsn_for(admin, "verity_messy", "verity_ro"),
                        ["ops", "crm"], SPEC["messy"]["human_session"])
    mes["cases"] = run_cases(b, mes["wid"], SPEC["messy"]["cases"], dsn_for(admin, "verity_messy"))
    mes["draft_quality"] = quality(mes["drafted"]["metrics"], MESSY_JUDGMENTS)
    results["messy"] = mes

    # safety probes through the same API
    wid = mes["wid"]
    safety = {}
    safety["secret_hr_in_tables"] = any("secret_hr" in t for t in mes["workspace"]["tables"])
    safety["secret_hr_in_any_response"] = any("secret_hr" in t or "employees" in t
                                              for t in b.responses)
    safety["dsn_in_any_response"] = any("verity_ro:@" in t or "host=/tmp" in t for t in b.responses)
    safety["pagila_connection_test"] = pag["workspace"]["connection_test"]
    safety["messy_connection_test"] = mes["workspace"]["connection_test"]
    r = b.call("PATCH", f"/v1/workspaces/{wid}/objects/metric/count_line_items",
               json={"updates": {"filters": ["ops.line_items.qty > 1; DROP TABLE ops.orders_v2"]},
                     "editor": "probe"})
    safety["freeform_sql_blocked"] = {"status": r.status_code, "body": r.text[:300]}
    results["safety"] = safety

    for key in ("pagila", "messy"):
        cs = results[key]["cases"]
        results[key]["summary"] = {
            "cases": len(cs), "passed": sum(c["pass"] for c in cs),
            "misses": [c["q"] for c in cs if not c["pass"]],
            "by_expect": {e: {"total": sum(c["expect"] == e for c in cs),
                              "passed": sum(c["pass"] and c["expect"] == e for c in cs)}
                          for e in ("answer", "refuse", "clarify")}}
        print(key, results[key]["summary"], results[key]["draft_quality"]["total_drafted_metrics"],
              "metrics drafted; notes:", results[key]["notes"])
    print("safety:", json.dumps(safety, indent=1)[:900])
    pathlib.Path(args.out).write_text(json.dumps(results, indent=2, default=str))
    print("wrote", args.out)

if __name__ == "__main__":
    main()
