"""Sprint 7 Postgres execution test — runs only when VERITY_TEST_PG_DSN is set
(a live Postgres with the demo schema loaded). Verifies the registry compiler's
Postgres dialect end-to-end: net_revenue by month against direct SQL."""
import os, pathlib, sys
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
DSN = os.environ.get("VERITY_TEST_PG_DSN")
if not DSN:
    print("SKIP: VERITY_TEST_PG_DSN not set"); raise SystemExit(0)
import psycopg
from packages.demo import demo_ask as ask
con = psycopg.connect(DSN)
with con.cursor() as cur:
    cur.execute("SELECT COALESCE(SUM(amount),0) FROM payments WHERE status='succeeded' AND refunded=FALSE")
    expect = float(cur.fetchone()[0])
con.close()
r = ask("net revenue", conn_spec={"type": "postgres", "dsn": DSN})
assert r["status"] == "answer", r
assert abs(float(r["rows"][0]["net_revenue"]) - expect) < 0.01, (r, expect)
assert "strftime" not in r["sql"] and r["lineage"]["dialect"] == "postgres", r["sql"]
r2 = ask("net revenue by month", conn_spec={"type": "postgres", "dsn": DSN})
assert r2["status"] == "answer" and abs(sum(float(x["net_revenue"]) for x in r2["rows"]) - expect) < 0.01, r2
print(f"POSTGRES ASK TESTS PASSED: net_revenue=${expect:,.2f} (PG dialect, date_trunc month grouping)")
