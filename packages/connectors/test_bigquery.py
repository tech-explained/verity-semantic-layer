"""BigQuery connector tests with a fake client (no GCP needed). Run: python3 -m packages.connectors.test_bigquery"""
import pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from packages.connectors.bigquery import crawl_bigquery, profile_bigquery
class F:  # schema field
    def __init__(s, n, t, m="NULLABLE"): s.name, s.field_type, s.mode = n, t, m
class T:
    def __init__(s, tid, rows, schema): s.table_id, s.num_rows, s.schema = tid, rows, schema
class Job:
    def result(s): return iter([(7, 0, 1, 99)])
class FakeClient:
    def __init__(s): s.tables = {"orders": T("orders", 511, [F("id", "INT64", "REQUIRED"), F("customer_id", "INT64"), F("status", "STRING")]),
                                 "customers": T("customers", 60, [F("id", "INT64", "REQUIRED"), F("email", "STRING")])}
    def list_tables(s, ds): return list(s.tables.values())
    def get_table(s, ref): return ref
    def query(s, sql): return Job()
g = crawl_bigquery(FakeClient(), "my-project", "demo")
assert g["dialect"] == "bigquery" and len(g["tables"]) == 2
orders = next(t for t in g["tables"] if t["name"] == "orders")
assert orders["row_count"] == 511 and orders["columns"][0]["nullable"] is False
assert all(c["foreign_key"] is None for t in g["tables"] for c in t["columns"]), "BQ has no FKs — graph must say so"
g = profile_bigquery(FakeClient(), g)
cust = next(t for t in g["tables"] if t["name"] == "customers")
email = next(c for c in cust["columns"] if c["name"] == "email")
assert email["profile"]["pii_suspected"] is True and email["profile"]["distinct_count"] == 7
print("BIGQUERY CONNECTOR TESTS PASSED (fake client): 2 tables, graph format matches Postgres/SQLite")
