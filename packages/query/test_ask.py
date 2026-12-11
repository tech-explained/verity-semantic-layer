"""End-to-end Sprint 1 tests. Run: python3 -m packages.query.test_ask (from repo root).
Asserts governed answers match direct SQL on the demo DB, and refusals refuse."""
import sqlite3, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from packages.query.ask import DB
from packages.demo import demo_ask as ask
from packages.demo.build_demo_db import build
if not DB.exists(): build()
con = sqlite3.connect(DB)
direct_net = con.execute("SELECT round(sum(amount),2) FROM payments WHERE status='succeeded' AND refunded=0").fetchone()[0]
direct_orders = con.execute("SELECT count(*) FROM orders WHERE status='completed'").fetchone()[0]
con.close()

r = ask("What was net revenue?")
assert r["status"] == "answer" and abs(r["rows"][0]["net_revenue"] - direct_net) < 0.01, r
assert r["definitions"][0]["name"] == "net_revenue" and r["sql"], r
r = ask("How many orders did we complete?")
assert r["status"] == "answer" and r["rows"][0]["total_orders"] == direct_orders, r
r = ask("Revenue by region")
assert r["status"] == "answer" and len(r["rows"]) == 5 and abs(sum(x["net_revenue"] for x in r["rows"]) - direct_net) < 0.01, r
r = ask("What is our churn rate?")
assert r["status"] == "refuse", r
r = ask("Profit by region")
assert r["status"] == "clarify", r
r = ask("Net revenue by category")
assert r["status"] == "refuse" and "fan-out" in r["answer"], r
r = ask("What will revenue be next quarter?")
assert r["status"] == "refuse", r
print("ALL SPRINT 1 TESTS PASSED")
