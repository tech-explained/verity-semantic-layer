"""Sprint 8 tests: a warehouse Verity has never seen (SQLite, CI-safe), driven
through the API the UI calls — connect, inspect suggestions, edit (and be blocked
for free-form SQL / unobserved values), preview, certify, ask. Plus structural
ambiguity, PII refusal from the pack, ignored suggestions not changing SQL,
data-observed time anchor, and the two-join certification regression.
Run: python3 -m packages.query.test_sprint8"""
import pathlib, sqlite3, sys, tempfile
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import packages.connectors.workspaces as ws_mod
tmp = pathlib.Path(tempfile.mkdtemp())
ws_mod.WS_ROOT = tmp / "workspaces"
from fastapi.testclient import TestClient
from apps.api.main import app

db = tmp / "shop.db"
con = sqlite3.connect(db)
con.executescript("""
CREATE TABLE branches (branch_id INTEGER PRIMARY KEY, city TEXT, opened_on DATE);
CREATE TABLE members (member_id INTEGER PRIMARY KEY, email TEXT, tier TEXT,
                      branch_id INTEGER REFERENCES branches(branch_id), joined_on DATE);
CREATE TABLE loans (loan_id INTEGER PRIMARY KEY, member_id INTEGER REFERENCES members(member_id),
                    branch_id INTEGER REFERENCES branches(branch_id), status TEXT,
                    fee_amt REAL, fine_amt REAL, is_deleted INTEGER, loaned_on DATE);
CREATE VIEW loan_rollup AS SELECT status, sum(fee_amt) AS total_fees FROM loans GROUP BY status;
""")
con.executemany("INSERT INTO branches VALUES (?,?,?)",
                [(1, "Austin", "2020-01-01"), (2, "Dallas", "2021-01-01")])
con.executemany("INSERT INTO members VALUES (?,?,?,?,?)",
                [(i, f"m{i}@x.example", "gold" if i % 2 else "basic", 1 + i % 2, "2024-02-01")
                 for i in range(1, 21)])
rows = []
for i in range(1, 121):
    month = 1 + (i % 10)          # Jan..Oct 2026; max(loaned_on) in October
    rows.append((i, 1 + i % 20, 1 + i % 2,
                 "returned" if i % 5 else "lost", 10.0 + i, 2.0 + (i % 7),
                 1 if i % 17 == 0 else 0, f"2026-{month:02d}-15"))
con.executemany("INSERT INTO loans VALUES (?,?,?,?,?,?,?,?)", rows)
con.commit()
expect_fees = con.execute("SELECT sum(fee_amt) FROM loans WHERE status='returned' AND is_deleted=0").fetchone()[0]
expect_sep = con.execute("SELECT sum(fee_amt) FROM loans WHERE status='returned' AND is_deleted=0 "
                         "AND loaned_on >= '2026-09-01' AND loaned_on < '2026-10-01'").fetchone()[0]
expect_all_fines = con.execute("SELECT sum(fine_amt) FROM loans").fetchone()[0]
con.close()

c = TestClient(app)
r = c.post("/v1/connections", json={"name": "library", "type": "sqlite", "path": str(db)})
assert r.status_code == 200, r.text
ws = r.json(); wid = ws["id"]
assert "dsn" not in str(ws.get("connection", {})).lower() or ws["connection"].get("dsn") in (None, "***")
assert any("loan_rollup" in t for t in ws["tables"]), ws["tables"]  # view crawled

def ask(q):
    return c.post(f"/v1/workspaces/{wid}/ask", json={"question": q}).json()

# governance: nothing askable before certification
assert ask("sum loans fee amt")["status"] == "refuse"

detail = c.get(f"/v1/workspaces/{wid}/objects/metric/sum_loans_fee_amt").json()
sugg = detail["object"]["suggested_filters"]
status_sugg = [s for s in sugg if s["column"].endswith(".status")]
assert status_sugg and set(status_sugg[0]["observed_values"]) == {"returned", "lost"}, sugg
assert status_sugg[0]["confirmed"] is False
assert any(s["kind"] == "soft_delete" for s in sugg), sugg
assert detail["object"]["dimensions_allowed"], "dimensions must be populated"
assert detail["object"]["time_dimension"].endswith("loaned_on"), detail["object"]["time_dimension"]
pii_cols = [x for x in detail["columns"] if x["pii_suspected"]]
assert all(x["observed_values"] is None for x in pii_cols)

# free-form SQL and unobserved values are blocked, with reasons
r = c.patch(f"/v1/workspaces/{wid}/objects/metric/sum_loans_fee_amt",
            json={"updates": {"filters": ["loans.status='returned'; DROP TABLE loans"]}, "editor": "t"})
assert r.status_code == 422 and "free-form" in r.text, r.text
r = c.patch(f"/v1/workspaces/{wid}/objects/metric/sum_loans_fee_amt",
            json={"updates": {"filters": [{"column": "loans.status", "op": "in", "values": ["banana"]}]}, "editor": "t"})
assert r.status_code == 422 and "never observed" in r.text, r.text
r = c.patch(f"/v1/workspaces/{wid}/objects/metric/sum_loans_fee_amt",
            json={"updates": {"measure": {"agg": "sum", "expr": "loans.fine_amt"}}, "editor": "t"})
assert r.status_code == 422, r.text  # measures never change through edit

for ent in ("branch", "member", "loan"):
    rr = c.post(f"/v1/workspaces/{wid}/review-queue/entity/{ent}/certify", json={"certifier": "t"})
    assert rr.status_code == 200, rr.text
# regression: certifying a second join must not overwrite the first
q = c.get(f"/v1/workspaces/{wid}/review-queue").json()["queue"]
join_names = [x["name"] for x in q if x["kind"] == "join"]
for j in join_names:
    rr = c.post(f"/v1/workspaces/{wid}/review-queue/join/{j}/certify", json={"certifier": "t"})
    assert rr.status_code == 200, rr.text
assert c.get(f"/v1/workspaces/{wid}/metrics").json()["joins"] == len(join_names) >= 2

edits = {
    "sum_loans_fee_amt": {"label": "Loan Fees", "description": "Fees on returned, non-deleted loans.",
        "synonyms": ["fees", "income"], "format": "money",
        "filters": [{"column": "loans.status", "op": "in", "values": ["returned"]},
                    {"column": "loans.is_deleted", "op": "eq", "values": [0]}]},
    # fines: the human IGNORES every suggestion — SQL must stay unfiltered
    "sum_loans_fine_amt": {"label": "Loan Fines", "description": "All fines, unfiltered on purpose.",
        "synonyms": ["fines", "income"], "format": "money", "filters": []},
}
for name, upd in edits.items():
    rr = c.patch(f"/v1/workspaces/{wid}/objects/metric/{name}",
                 json={"updates": upd, "editor": "t"})
    assert rr.status_code == 200, rr.text

# preview before certify: real SQL + live value, still not askable
pv = c.post(f"/v1/workspaces/{wid}/objects/metric/sum_loans_fee_amt/preview", json={}).json()
assert abs(pv["rows"][0]["sum_loans_fee_amt"] - expect_fees) < 0.01, pv
assert "not certified" in pv["note"]
assert ask("loan fees")["status"] == "refuse", "preview must not make a draft askable"

for name in edits:
    rr = c.post(f"/v1/workspaces/{wid}/review-queue/metric/{name}/certify", json={"certifier": "t"})
    assert rr.status_code == 200, rr.text

r = ask("What were loan fees?")
assert r["status"] == "answer" and abs(r["rows"][0]["sum_loans_fee_amt"] - expect_fees) < 0.01, r
r = ask("Loan fees by city")            # one-hop certified join, pack-driven dimension
assert r["status"] == "answer" and abs(sum(x["sum_loans_fee_amt"] for x in r["rows"]) - expect_fees) < 0.01, r
r = ask("Loan fees by quarter")
assert r["status"] == "answer" and all("-Q" in x["grp"] for x in r["rows"]), r
r = ask("Loan fees last month")         # anchor = max(loaned_on) in Oct 2026 -> September
assert r["status"] == "answer" and abs(r["rows"][0]["sum_loans_fee_amt"] - expect_sep) < 0.01, r
r = ask("Loan fines")
assert r["status"] == "answer" and abs(r["rows"][0]["sum_loans_fine_amt"] - expect_all_fines) < 0.01, r
assert "status" not in r["sql"] and "is_deleted" not in r["sql"], \
    f"ignored suggestions changed SQL: {r['sql']}"
r = ask("What was income?")             # synonym shared by fees + fines
assert r["status"] == "clarify" and "sum_loans_fee_amt" in r["answer"] and "sum_loans_fine_amt" in r["answer"], r
assert ask("Show member email addresses")["status"] == "refuse"
assert ask("Loan fees by tier")["status"] in ("answer", "refuse")  # member is one hop; either way, no crash
assert ask("Loan fees by planet")["status"] == "refuse", "unknown grouping must refuse, not drop"
assert ask("Loan fees by branch city")["status"] == "answer", "entity-qualified exact dimension must still resolve"
r = ask("Loan fees by headquarters city")
assert r["status"] == "refuse", f"entity the pack cannot honour must refuse, not suffix-match city: {r}"
assert ask("Forecast loan fees next month")["status"] == "refuse"
print(f"SPRINT 8 TESTS PASSED: unseen SQLite warehouse via API — fees ${expect_fees:,.2f} "
      f"(filtered, previewed, by city/quarter), anchor-observed last month, ignored "
      f"suggestions inert, structural clarify, PII/free-form-SQL blocked, {len(join_names)} joins kept")
