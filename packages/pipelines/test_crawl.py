"""Crawl/profiling tests on the SQLite demo DB. Run: python3 -m packages.pipelines.test_crawl"""
import pathlib, sqlite3, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from packages.pipelines.crawl import crawl_connection
from packages.query.ask import DB
from packages.query.build_demo_db import build
if not DB.exists(): build()
con = sqlite3.connect(DB)
g = crawl_connection(con, "sqlite", include_samples=True)
tables = {t["name"]: t for t in g["tables"]}
assert set(tables) == {"customers", "products", "orders", "order_items", "payments"}, tables.keys()
assert tables["payments"]["row_count"] == 467
orders_cols = {c["name"]: c for c in tables["orders"]["columns"]}
assert orders_cols["customer_id"]["foreign_key"] == {"table": "customers", "column": "id"}, orders_cols["customer_id"]
assert orders_cols["id"]["primary_key"] is True
cust_cols = {c["name"]: c for c in tables["customers"]["columns"]}
assert cust_cols["email"]["profile"]["pii_suspected"] is True
assert cust_cols["email"]["profile"]["samples"] == ["***masked***"], cust_cols["email"]["profile"]
pay_cols = {c["name"]: c for c in tables["payments"]["columns"]}
assert pay_cols["amount"]["profile"]["min"] is not None and pay_cols["amount"]["profile"]["distinct_count"] > 100
print("CRAWL/PROFILING TESTS PASSED:", len(g["tables"]), "tables profiled")
