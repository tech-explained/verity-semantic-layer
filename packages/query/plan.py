"""Planner (spec §7.3 step 2). Sprint 1 planner is deterministic and rule-based behind
the same interface an LLM planner will use in Sprint 3: input question, output QueryPlan
referencing certified object IDs only — never SQL.
Statuses: answer | refuse | clarify. Refusing/clarifying correctly IS the product."""
import re, datetime
from dataclasses import dataclass, field
from .semantic import load_pack, REFUSE_RULES
from .retrieve import retrieve

MONTHS = {m: i+1 for i, m in enumerate(["january","february","march","april","may","june","july","august","september","october","november","december"])}

@dataclass
class QueryPlan:
    status: str
    metrics: list = field(default_factory=list)
    dimensions: list = field(default_factory=list)   # e.g. ["customer.region"] or ["month"]
    time_range: dict = None                          # {start, end, label} ISO dates, end exclusive
    reason: str = ""
    retrieved: list = field(default_factory=list)

def _month_range(year, month):
    start = datetime.date(year, month, 1)
    end = datetime.date(year + (month == 12), (month % 12) + 1, 1)
    return {"start": str(start), "end": str(end), "label": f"{start:%B %Y}"}

def parse_time(q, anchor):
    """anchor = latest date in the demo data, so 'last month' is deterministic in tests."""
    for name, num in MONTHS.items():
        if name in q:
            year_m = re.search(r"20\d\d", q)
            return _month_range(int(year_m.group()) if year_m else anchor.year, num)
    if "last 3 months" in q:
        start = (anchor.replace(day=1) - datetime.timedelta(days=62)).replace(day=1)
        # snap: two months before anchor month
        y, m = anchor.year, anchor.month
        m2 = m - 2
        if m2 <= 0: m2 += 12; y -= 1
        start = datetime.date(y, m2, 1)
        end = datetime.date(anchor.year + (anchor.month == 12), (anchor.month % 12) + 1, 1)
        return {"start": str(start), "end": str(end), "label": "last 3 months"}
    if "last month" in q:
        y, m = anchor.year, anchor.month - 1
        if m == 0: m = 12; y -= 1
        return _month_range(y, m)
    if "last quarter" in q:
        qtr = (anchor.month - 1) // 3  # current quarter index; last quarter is one before
        y, qidx = anchor.year, qtr - 1
        if qidx < 0: qidx = 3; y -= 1
        start = datetime.date(y, qidx * 3 + 1, 1)
        end_m = qidx * 3 + 4
        end = datetime.date(y + (end_m > 12), ((end_m - 1) % 12) + 1, 1)
        return {"start": str(start), "end": str(end), "label": f"Q{qidx+1} {y}"}
    ym = re.search(r"\b(20\d\d)\b", q)
    if ym and ("this year" in q or "in " + ym.group() in q or "per month in" in q or "by month in" in q):
        y = int(ym.group())
        return {"start": f"{y}-01-01", "end": f"{y+1}-01-01", "label": str(y)}
    return None

def parse_dimensions(q):
    dims = []
    if "by region" in q or "per region" in q: dims.append("customer.region")
    if "by segment" in q or "by customer segment" in q: dims.append("customer.segment")
    if "by category" in q or "by product category" in q: dims.append("product.category")
    if "by month" in q or "per month" in q: dims.append("month")
    return dims

def plan(question, anchor=datetime.date(2025, 11, 27), pack=None):
    pack = pack or load_pack()
    q = question.lower()
    for kw, reason in REFUSE_RULES:
        if kw in q:
            return QueryPlan(status="refuse", reason=reason)
    if "profit" in q:
        return QueryPlan(status="clarify", reason="'Profit' is ambiguous here — do you mean gross_margin (net revenue minus product cost)? No certified net-profit metric exists.")
    if "margin" in q and "gross margin" not in q:
        return QueryPlan(status="clarify", reason="'Margin' is ambiguous without a qualifier — the certified metric is gross_margin. Should I use gross_margin?")
    if re.search(r"\bsales\b", q) and "gross sales" not in q and "net" not in q:
        return QueryPlan(status="clarify", reason="'Sales' could mean net_revenue or gross_revenue. Which certified definition should I use?")
    hits = retrieve(question, pack)
    if not hits:
        return QueryPlan(status="refuse", reason="No certified metric matches this question. Certified metrics: " + ", ".join(sorted(pack["metrics"])) + ".")
    metrics = [h["metric"] for h in hits]
    dims = parse_dimensions(q)
    tr = parse_time(q, anchor)
    return QueryPlan(status="answer", metrics=metrics, dimensions=dims, time_range=tr, retrieved=hits)
