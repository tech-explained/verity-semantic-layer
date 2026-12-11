"""Warehouse-safety crawl tests (Sprint 8). Run: python3 -m packages.pipelines.test_crawl_safety

SQLite assertions always run (quoted/weird identifiers, view marking, profiling
cap, PII never leaking observed values or samples, token-aware PII names).
Postgres assertions run only when VERITY_TEST_PG_DSN is set — CI has no
Postgres, so unset means a clean skip with exit 0. The DSN must point at a
SCRATCH database: the test creates and drops its own verity_ct_* schemas there
(and nothing else), never touching existing schemas.
"""
import os
import pathlib
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from packages.pipelines.crawl import _is_pii, crawl_connection


def cols(table):
    return {c["name"]: c for c in table["columns"]}


def by_qualified(graph):
    return {t["qualified_name"]: t for t in graph["tables"]}


# --------------------------------------------------------------- PII names
def test_pii_names():
    for name in ("email", "customer_email", "email_address", "phone", "phone_number", "ssn",
                 "password", "passport_number", "dob", "date_of_birth", "birth_date",
                 "first_name", "last_name", "full_name", "username", "user_name", "address",
                 "address2", "postal_code", "zip code", "customer_name", "tax_id", "e_mail"):
        assert _is_pii(name), f"{name} must be PII-suspected"
    for name in ("name", "title", "district", "status", "channel", "rating", "category_name",
                 "product_name", "filename", "hostname", "address_id", "customer_id",
                 "email_status", "address_type", "amount", "created_at", "region"):
        assert not _is_pii(name), f"{name} must NOT be PII-suspected"
    print("PII NAME TESTS PASSED")


# --------------------------------------------------------------- SQLite
def test_sqlite():
    with tempfile.TemporaryDirectory() as tmp:
        con = sqlite3.connect(pathlib.Path(tmp) / "messy.db")
        con.executescript("""
            CREATE TABLE category (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
            INSERT INTO category VALUES (1, 'Action'), (2, 'Drama');
            CREATE TABLE "order details!" (
                id INTEGER PRIMARY KEY,
                category_id INTEGER REFERENCES category(id),
                "unit price" REAL,
                status TEXT,
                email TEXT,
                first_name TEXT,
                "zip code" TEXT,
                placed_on DATE,
                is_paid BOOLEAN,
                attachment BLOB
            );
            INSERT INTO "order details!" VALUES
                (1, 1, 9.99, 'placed',    'a@example.com', 'Ana', '76210', '2026-01-03', 1, x'0102'),
                (2, 2, 19.50, 'shipped',  'b@example.com', 'Ben', '76210', '2026-01-05', 1, NULL),
                (3, 1, 9.99, 'cancelled', 'c@example.com', 'Cid', '75001', '2026-02-01', 0, NULL),
                (4, 2, 29.00, 'shipped',  NULL,            'Dee', '75001', '2026-02-02', 1, x'03');
            CREATE VIEW "v summary" AS
                SELECT status, count(*) AS n FROM "order details!" GROUP BY status;
        """)
        con.commit()

        g = crawl_connection(con, "sqlite", include_samples=True)
        assert g["dialect"] == "sqlite" and g["schemas"] == [] and g["crawl_notes"]
        tables = by_qualified(g)
        assert set(tables) == {"category", "order details!", "v summary"}, set(tables)

        orders = tables["order details!"]           # quoted identifier with space + bang
        assert orders["schema"] is None and orders["qualified_name"] == "order details!"
        assert orders["kind"] == "table" and orders["is_partition"] is False
        assert orders["row_count"] == 4 and orders["row_count_approx"] is False
        c = cols(orders)
        assert c["category_id"]["foreign_key"] == {"table": "category", "column": "id"}
        assert c["id"]["primary_key"] is True
        assert c["unit price"]["profile"]["min"] == 9.99 and c["unit price"]["profile"]["max"] == 29.0
        assert c["status"]["profile"]["observed_values"] == ["cancelled", "placed", "shipped"]
        assert c["placed_on"]["profile"]["min"] == "2026-01-03"
        assert c["placed_on"]["profile"]["max"] == "2026-02-02"
        assert c["attachment"]["profile"]["distinct_count"] is None       # blob: nulls only
        assert c["attachment"]["profile"]["null_count"] == 2
        assert "profile_skipped" in c["attachment"]["profile"]
        for pii in ("email", "first_name", "zip code"):
            p = c[pii]["profile"]
            assert p["pii_suspected"] is True, pii
            assert "observed_values" not in p and "min" not in p and "max" not in p, (pii, p)
            assert p["samples"] == ["***masked***"], (pii, p)
        assert c["email"]["profile"]["null_count"] == 1 and c["email"]["profile"]["null_rate"] == 0.25

        cat = cols(tables["category"])
        assert cat["name"]["profile"]["pii_suspected"] is False           # bare name is not PII
        assert cat["name"]["profile"]["observed_values"] == ["Action", "Drama"]

        view = tables["v summary"]
        assert view["kind"] == "view" and view["row_count"] == 3, view

        # Profiling cap: 4-row table over a 2-row cap is recorded, not scanned;
        # the 2-row table still profiles normally.
        g2 = crawl_connection(con, "sqlite", include_samples=True, profile_cap_rows=2)
        t2 = by_qualified(g2)
        for col in t2["order details!"]["columns"]:
            p = col["profile"]
            assert p["distinct_count"] is None and "profile_cap_rows 2" in p["profile_skipped"], col
            assert "observed_values" not in p
        assert cols(t2["order details!"])["email"]["profile"]["samples"] == ["***masked***"]
        assert cols(t2["category"])["name"]["profile"]["distinct_count"] == 2
        assert any("profiling skipped" in n for n in g2["crawl_notes"])
        con.close()
    print("SQLITE CRAWL SAFETY TESTS PASSED")


# --------------------------------------------------------------- Postgres
SETUP_SQL = """
DROP SCHEMA IF EXISTS verity_ct_in CASCADE;
DROP SCHEMA IF EXISTS verity_ct_out CASCADE;
DROP SCHEMA IF EXISTS verity_ct_slow CASCADE;
CREATE SCHEMA verity_ct_in;
CREATE SCHEMA verity_ct_out;
CREATE SCHEMA verity_ct_slow;
CREATE TYPE verity_ct_in.order_status AS ENUM ('placed', 'shipped', 'cancelled');
CREATE TABLE verity_ct_in.category (id integer PRIMARY KEY, name text NOT NULL);
INSERT INTO verity_ct_in.category VALUES (1, 'Action'), (2, 'Drama');
CREATE TABLE verity_ct_in.customers (
    id integer PRIMARY KEY, email text, first_name text, address2 text, postal_code text);
INSERT INTO verity_ct_in.customers VALUES
    (1, 'a@example.com', 'Ana', NULL, '76210'), (2, 'b@example.com', 'Ben', 'Apt 4', '75001');
CREATE TABLE verity_ct_in.orders (
    id integer PRIMARY KEY,
    customer_id integer REFERENCES verity_ct_in.customers(id),
    status verity_ct_in.order_status,
    amount numeric(5,2),
    created_at timestamptz,
    placed_on date,
    is_paid boolean,
    "zip code" text,
    payload jsonb,
    doc tsvector,
    tags text[],
    blob bytea
);
INSERT INTO verity_ct_in.orders VALUES
    (1, 1, 'placed',    9.99,  '2026-01-03 10:00+00', '2026-01-03', true,  '76210', '{"a":1}', 'x', '{a,b}', '\\x0102'),
    (2, 2, 'shipped',   19.50, '2026-01-05 10:00+00', '2026-01-05', true,  '76210', NULL, NULL, NULL, NULL),
    (3, 1, 'cancelled', 9.99,  '2026-02-01 10:00+00', '2026-02-01', false, '75001', NULL, NULL, NULL, NULL),
    (4, 2, 'shipped',   29.00, '2026-02-02 10:00+00', '2026-02-02', true,  '75001', NULL, NULL, NULL, '\\x03');
CREATE VIEW verity_ct_in.order_summary AS
    SELECT status, count(*) AS n FROM verity_ct_in.orders GROUP BY status;
CREATE MATERIALIZED VIEW verity_ct_in.order_totals AS
    SELECT status, sum(amount) AS total FROM verity_ct_in.orders GROUP BY status;
CREATE TABLE verity_ct_in.payments (id integer, paid_on date, amount numeric(5,2))
    PARTITION BY RANGE (paid_on);
CREATE TABLE verity_ct_in.payments_2026 PARTITION OF verity_ct_in.payments
    FOR VALUES FROM ('2026-01-01') TO ('2027-01-01');
INSERT INTO verity_ct_in.payments VALUES (1, '2026-03-01', 5.00), (2, '2026-03-02', 7.50);
CREATE TABLE verity_ct_out.secret_stuff (id integer PRIMARY KEY, email text);
INSERT INTO verity_ct_out.secret_stuff VALUES (1, 'never@example.com');
CREATE TABLE verity_ct_slow.normal (id integer PRIMARY KEY, status text);
INSERT INTO verity_ct_slow.normal VALUES (1, 'ok');
CREATE VIEW verity_ct_slow.slow_view AS SELECT 1 AS x FROM pg_sleep(3);
"""


def test_postgres(dsn):
    import psycopg

    setup = psycopg.connect(dsn, autocommit=True)
    try:
        setup.execute(SETUP_SQL)

        def crawl(**kw):
            con = psycopg.connect(dsn)
            try:
                graph = crawl_connection(con, "postgres", **kw)
                assert con.execute("SELECT 1").fetchone() == (1,)   # connection left usable
                con.rollback()
                return graph
            finally:
                con.close()

        g = crawl(schemas=["verity_ct_in"], include_samples=True)
        assert g["schemas"] == ["verity_ct_in"], g["schemas"]
        assert any("read-only" in n for n in g["crawl_notes"]), g["crawl_notes"]
        assert any("statement_timeout" in n for n in g["crawl_notes"]), g["crawl_notes"]
        tables = by_qualified(g)
        assert not any("verity_ct_out" in k or "secret_stuff" in k for k in tables), \
            f"non-allowlisted schema leaked: {sorted(tables)}"
        assert set(tables) == {
            "verity_ct_in.category", "verity_ct_in.customers", "verity_ct_in.orders",
            "verity_ct_in.order_summary", "verity_ct_in.order_totals",
            "verity_ct_in.payments", "verity_ct_in.payments_2026"}, sorted(tables)

        orders = tables["verity_ct_in.orders"]
        assert orders["name"] == "orders" and orders["schema"] == "verity_ct_in"
        assert orders["kind"] == "table" and orders["row_count"] == 4
        assert orders["row_count_approx"] is False       # reltuples unknown/small -> exact
        c = cols(orders)
        assert c["customer_id"]["foreign_key"] == {"table": "verity_ct_in.customers", "column": "id"}
        assert c["id"]["primary_key"] is True and c["id"]["type"] == "integer"
        assert c["status"]["type"] == "order_status", c["status"]   # enum keeps its real name
        assert c["status"]["profile"]["observed_values"] == ["cancelled", "placed", "shipped"]
        assert c["amount"]["type"] == "numeric(5,2)"
        assert c["amount"]["profile"]["min"] == 9.99 and c["amount"]["profile"]["max"] == 29
        assert c["created_at"]["type"] == "timestamp with time zone"
        assert c["created_at"]["profile"]["min"].startswith("2026-01-03"), c["created_at"]["profile"]
        assert c["placed_on"]["profile"]["min"] == "2026-01-03"
        assert c["is_paid"]["profile"]["observed_values"] == [False, True]
        for exotic in ("payload", "doc", "tags", "blob"):
            p = c[exotic]["profile"]
            assert p["distinct_count"] is None and isinstance(p["null_count"], int), (exotic, p)
            assert "profile_skipped" in p and "observed_values" not in p, (exotic, p)
        assert c["zip code"]["profile"]["pii_suspected"] is True
        assert "observed_values" not in c["zip code"]["profile"]

        cust = cols(tables["verity_ct_in.customers"])
        for pii in ("email", "first_name", "address2", "postal_code"):
            p = cust[pii]["profile"]
            assert p["pii_suspected"] is True and "observed_values" not in p, (pii, p)
            assert p["samples"] == ["***masked***"], (pii, p)
        cat = cols(tables["verity_ct_in.category"])
        assert cat["name"]["profile"]["pii_suspected"] is False
        assert cat["name"]["profile"]["observed_values"] == ["Action", "Drama"]

        assert tables["verity_ct_in.order_summary"]["kind"] == "view"
        assert tables["verity_ct_in.order_summary"]["row_count"] == 3
        assert tables["verity_ct_in.order_totals"]["kind"] == "materialized_view"
        assert tables["verity_ct_in.payments"]["kind"] == "table"
        assert tables["verity_ct_in.payments"]["is_partition"] is False
        assert tables["verity_ct_in.payments"]["row_count"] == 2
        assert tables["verity_ct_in.payments_2026"]["is_partition"] is True
        assert tables["verity_ct_in.payments_2026"]["row_count"] == 2

        # Profiling cap: recorded, not scanned.
        g2 = crawl(schemas=["verity_ct_in"], profile_cap_rows=2)
        capped = by_qualified(g2)["verity_ct_in.orders"]
        assert all(col["profile"]["distinct_count"] is None
                   and "profile_cap_rows 2" in col["profile"]["profile_skipped"]
                   for col in capped["columns"])

        # Approximate counts: after ANALYZE, a tiny exact cap means reltuples wins.
        setup.execute("ANALYZE verity_ct_in.orders")
        g3 = crawl(schemas=["verity_ct_in"], exact_count_cap=1)
        approx = by_qualified(g3)["verity_ct_in.orders"]
        assert approx["row_count_approx"] is True and approx["row_count"] == 4, approx

        # Statement timeout: a 3s view under a 1s timeout yields row_count=None
        # plus notes, and the normal table in the same schema still crawls.
        g4 = crawl(schemas=["verity_ct_slow"], statement_timeout_s=1)
        t4 = by_qualified(g4)
        assert t4["verity_ct_slow.slow_view"]["row_count"] is None, t4["verity_ct_slow.slow_view"]
        assert any("slow_view" in n and "row count failed" in n for n in g4["crawl_notes"]), g4["crawl_notes"]
        assert "profile_skipped" in cols(t4["verity_ct_slow.slow_view"])["x"]["profile"]
        assert t4["verity_ct_slow.normal"]["row_count"] == 1
        assert cols(t4["verity_ct_slow.normal"])["status"]["profile"]["observed_values"] == ["ok"]

        # System schemas are never crawled, even when explicitly requested.
        g5 = crawl(schemas=["pg_catalog", "verity_ct_in", "no_such_schema"])
        assert g5["schemas"] == ["verity_ct_in"], g5["schemas"]
        assert any("pg_catalog" in n for n in g5["crawl_notes"])
        assert any("no_such_schema" in n for n in g5["crawl_notes"])
    finally:
        setup.execute("DROP SCHEMA IF EXISTS verity_ct_in CASCADE;"
                      "DROP SCHEMA IF EXISTS verity_ct_out CASCADE;"
                      "DROP SCHEMA IF EXISTS verity_ct_slow CASCADE;")
        setup.close()
    print("POSTGRES CRAWL SAFETY TESTS PASSED")


if __name__ == "__main__":
    test_pii_names()
    test_sqlite()
    _dsn = os.environ.get("VERITY_TEST_PG_DSN")
    if not _dsn:
        print("POSTGRES CRAWL SAFETY TESTS SKIPPED (VERITY_TEST_PG_DSN unset)")
    else:
        test_postgres(_dsn)
