"""Sprint 7 tests: workspace flow (sqlite) — connect, draft, certify entities then a
draft metric, then ASK it via the generic compiler. Also: nothing is askable before
certification (governance holds in workspaces too)."""
import pathlib, sqlite3, sys
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from packages.query.build_demo_db import build as build_demo_db
from packages.connectors.workspaces import create_workspace, get_workspace, WS_ROOT
from packages.semantic.certify import certify
from packages.query.semantic import load_pack
from packages.query.ask import ask

def main():
    db = ROOT / "semantic-demo" / "demo.db"
    if not db.exists(): build_demo_db(db)
    ws_meta = create_workspace("test-shop", {"type": "sqlite", "path": str(db)})
    wid = ws_meta["id"]; ws = WS_ROOT / wid
    assert ws_meta["draft_counts"] == {"entities": 5, "joins": 4, "metrics": 8}, ws_meta["draft_counts"]
    # governance: ask before certification -> refuse (metric not certified)
    pack0 = load_pack(ws / "pack")
    r0 = ask("sum payments amount", pack=pack0, conn_spec={"type": "sqlite", "path": str(db)})
    assert r0["status"] in ("refuse", "clarify"), r0
    # certify entities first (metric validation needs known tables), then the metric
    for ent in ("customer", "order", "order_item", "payment", "product"):
        certify(ws / "draft-pack", ws / "pack", "entity", ent, "test")
    certify(ws / "draft-pack", ws / "pack", "metric", "sum_payments_amount", "test")
    certify(ws / "draft-pack", ws / "pack", "metric", "count_orders", "test")
    pack = load_pack(ws / "pack")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    expect_amt = con.execute("SELECT SUM(amount) FROM payments").fetchone()[0]
    expect_cnt = con.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    con.close()
    r1 = ask("sum payments amount", pack=pack, conn_spec={"type": "sqlite", "path": str(db)})
    assert r1["status"] == "answer", r1
    assert abs(r1["rows"][0]["sum_payments_amount"] - expect_amt) < 0.01, (r1, expect_amt)
    assert "generic" not in (r1["sql"] or "")  # SQL is real SQL; routing proven by value + non-registry metric
    r2 = ask("count orders by month", pack=pack, conn_spec={"type": "sqlite", "path": str(db)})
    assert r2["status"] == "answer", r2
    assert sum(row["count_orders"] for row in r2["rows"]) == expect_cnt, (r2, expect_cnt)
    print(f"WORKSPACE TESTS PASSED: {wid} — sum_payments_amount=${expect_amt:,.2f} via generic compiler; count_orders by month totals {expect_cnt}; pre-certification ask refused ({r0['status']})")

if __name__ == "__main__": main()
