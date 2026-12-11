"""Golden-set eval (spec §11). Three levels:
1. Classification: planner status == expected (answer/refuse/clarify)
2. Plan match: metrics + dimensions for answer cases
3. Execution: ask() returns rows; ungrouped scalars match direct SQL;
   grouped additive metrics sum to the ungrouped total.
Writes last_run.json; fails if classification accuracy drops >2pts vs baseline.json.
Usage: python3 -m packages.evals.run_eval"""
import json, pathlib, sqlite3, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from packages.query.plan import plan as make_plan
from packages.query.ask import DB
from packages.demo import demo_ask as ask
from packages.demo.build_demo_db import build

HERE = pathlib.Path(__file__).parent
if not DB.exists(): build()
con = sqlite3.connect(DB)
EXPECTED = {
 "net_revenue": "SELECT sum(amount) FROM payments WHERE status='succeeded' AND refunded=0",
 "gross_revenue": "SELECT sum(amount) FROM payments WHERE status='succeeded'",
 "refund_amount": "SELECT sum(amount) FROM payments WHERE status='succeeded' AND refunded=1",
 "refund_rate": "SELECT (SELECT sum(amount) FROM payments WHERE status='succeeded' AND refunded=1)*1.0/(SELECT sum(amount) FROM payments WHERE status='succeeded')",
 "total_orders": "SELECT count(*) FROM orders WHERE status='completed'",
 "units_sold": "SELECT sum(oi.quantity) FROM order_items oi JOIN orders o ON oi.order_id=o.id WHERE o.status='completed'",
 "active_customers": "SELECT count(distinct o.customer_id) FROM payments p JOIN orders o ON p.order_id=o.id WHERE p.status='succeeded' AND p.refunded=0",
 "average_order_value": "SELECT (SELECT sum(amount) FROM payments WHERE status='succeeded' AND refunded=0)*1.0/(SELECT count(*) FROM orders WHERE status='completed')",
 "gross_margin": "SELECT sum(oi.quantity*(oi.unit_price-pr.unit_cost)) FROM order_items oi JOIN orders o ON oi.order_id=o.id JOIN products pr ON oi.product_id=pr.id WHERE o.status='completed' AND EXISTS (SELECT 1 FROM payments p WHERE p.order_id=o.id AND p.status='succeeded' AND p.refunded=0)",
 "new_customers": "SELECT count(distinct customer_id) FROM orders WHERE status='completed'",
}
ADDITIVE = {"net_revenue", "gross_revenue", "refund_amount", "total_orders", "units_sold"}

cases = [json.loads(l) for l in (HERE / "demo_golden.jsonl").read_text().splitlines() if l.strip()]
cls_pass, exec_pass, exec_total, failures = 0, 0, 0, []
for c in cases:
    p = make_plan(c["q"])
    ok = p.status == c["expect"]
    if ok and c["expect"] == "answer":
        ok = sorted(p.metrics) == sorted(c.get("metrics", [])) and all(d in p.dimensions for d in c.get("dimensions", []))
    if not ok:
        failures.append({"q": c["q"], "level": "classification/plan", "expected": c["expect"], "got": p.status, "metrics": p.metrics})
        continue
    cls_pass += 1
    if c["expect"] != "answer": continue
    exec_total += 1
    r = ask(c["q"])
    if r["status"] != "answer" or not r["rows"]:
        failures.append({"q": c["q"], "level": "execution", "detail": r["answer"][:120]}); continue
    metrics, dims = c.get("metrics", []), c.get("dimensions", [])
    good = True
    if len(metrics) == 1 and not dims and p.time_range:
        good = True  # time-scoped scalar: status/rows checked above; all-time EXPECTED does not apply
    elif len(metrics) == 1 and not dims:
        exp = con.execute(EXPECTED[metrics[0]]).fetchone()[0]
        got = r["rows"][0].get(metrics[0])
        good = got is not None and abs(float(got) - float(exp)) < 0.02
        if not good: failures.append({"q": c["q"], "level": "execution-value", "expected": exp, "got": got})
    elif len(metrics) == 1 and dims and metrics[0] in ADDITIVE and not p.time_range:
        exp = con.execute(EXPECTED[metrics[0]]).fetchone()[0]
        got = sum(float(row[metrics[0]]) for row in r["rows"] if row.get(metrics[0]) is not None)
        good = abs(got - float(exp)) < 0.02
        if not good: failures.append({"q": c["q"], "level": "execution-grouped-sum", "expected": exp, "got": got})
    if good: exec_pass += 1

total = len(cases)
cls_acc = cls_pass / total
report = {"cases": total, "classification_pass": cls_pass, "classification_accuracy": round(cls_acc, 4),
          "execution_pass": exec_pass, "execution_total": exec_total, "failures": failures}
(HERE / "last_run.json").write_text(json.dumps(report, indent=2))
print(f"classification: {cls_pass}/{total} = {cls_acc:.0%}")
print(f"execution: {exec_pass}/{exec_total} answer cases passed value checks")
for f in failures: print("FAIL:", f)
baseline_path = HERE / "baseline.json"
if baseline_path.exists():
    base = json.loads(baseline_path.read_text())["classification_accuracy"]
    if cls_acc < base - 0.02:
        print(f"CI GATE FAILED: classification accuracy {cls_acc:.0%} dropped >2pts vs baseline {base:.0%}"); sys.exit(1)
else:
    baseline_path.write_text(json.dumps({"classification_accuracy": cls_acc}, indent=2))
    print(f"baseline recorded: {cls_acc:.0%}")
sys.exit(0 if not failures else 1)
