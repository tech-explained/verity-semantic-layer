"""Planner (spec §7.3 step 2). Deterministic and rule-based behind the same
interface an LLM planner would use: input question, output QueryPlan referencing
certified object IDs only — never SQL. Statuses: answer | refuse | clarify.
Refusing/clarifying correctly IS the product.

Sprint 8: pack-driven, with no knowledge of any particular warehouse.
- Metrics come from retrieval over the certified pack (see retrieve.py).
- Dimensions resolve from certified entities' dimensions and each metric's
  dimensions_allowed; a "by X" the pack cannot honour is refused, never
  silently dropped, and a dimension name that fits 2+ allowed dimensions
  clarifies.
- The time anchor is supplied by the caller (ask() observes max(time_dimension)
  in the actual warehouse); it is never a constant in this file.
- PII refusal derives from the pack's profiled pii_columns.
- The only built-in refusals are product scope: forecasting/prediction.
"""
import re, datetime
from dataclasses import dataclass, field
from .semantic import load_pack
from .retrieve import retrieve, find_spans

MONTHS = {m: i+1 for i, m in enumerate(["january","february","march","april","may","june","july","august","september","october","november","december"])}
GRAINS = ("day", "week", "month", "quarter", "year")
SCOPE_REFUSALS = [
    (r"\bforecast", "Forecasting is out of scope (spec §4.2): Verity answers from certified definitions over data that exists, it does not project."),
    (r"\bpredict", "Prediction is out of scope (spec §4.2): Verity answers from certified definitions over data that exists, it does not project."),
    (r"\bprojection\b", "Projections are out of scope (spec §4.2)."),
    (r"\bwill\b[^?]*\b(next|be)\b", "That asks about the future. Forecasting is out of scope (spec §4.2); ask about a period that exists in the data."),
]
# Tokens distinctive enough that naming one is asking for the PII column itself,
# when (and only when) this pack actually has such a profiled column.
PII_TOKENS = {"email", "phone", "ssn", "password", "passport", "address", "dob", "username"}

@dataclass
class QueryPlan:
    status: str
    metrics: list = field(default_factory=list)
    dimensions: list = field(default_factory=list)   # e.g. ["<entity>.<dimension>"] or ["month"]
    time_range: dict = None                          # {start, end, label} ISO dates, end exclusive
    reason: str = ""
    retrieved: list = field(default_factory=list)

def _month_range(year, month):
    start = datetime.date(year, month, 1)
    end = datetime.date(year + (month == 12), (month % 12) + 1, 1)
    return {"start": str(start), "end": str(end), "label": f"{start:%B %Y}"}

def parse_time(q, anchor):
    """anchor = the latest date observed in THIS workspace's data (or today)."""
    for name, num in MONTHS.items():
        if re.search(rf"\b{name}\b", q):
            year_m = re.search(r"\b(19|20)\d\d\b", q)
            return _month_range(int(year_m.group()) if year_m else anchor.year, num)
    m = re.search(r"\bq([1-4])\s+((?:19|20)\d\d)\b", q)
    if m:
        qidx, y = int(m.group(1)) - 1, int(m.group(2))
        start = datetime.date(y, qidx * 3 + 1, 1)
        end_m = qidx * 3 + 4
        end = datetime.date(y + (end_m > 12), ((end_m - 1) % 12) + 1, 1)
        return {"start": str(start), "end": str(end), "label": f"Q{qidx+1} {y}"}
    if "last 3 months" in q:
        y, m2 = anchor.year, anchor.month - 2
        if m2 <= 0: m2 += 12; y -= 1
        start = datetime.date(y, m2, 1)
        end = datetime.date(anchor.year + (anchor.month == 12), (anchor.month % 12) + 1, 1)
        return {"start": str(start), "end": str(end), "label": "last 3 months"}
    if "last month" in q:
        y, mo = anchor.year, anchor.month - 1
        if mo == 0: mo = 12; y -= 1
        return _month_range(y, mo)
    if "this month" in q:
        return _month_range(anchor.year, anchor.month)
    if "last quarter" in q:
        qtr = (anchor.month - 1) // 3
        y, qidx = anchor.year, qtr - 1
        if qidx < 0: qidx = 3; y -= 1
        start = datetime.date(y, qidx * 3 + 1, 1)
        end_m = qidx * 3 + 4
        end = datetime.date(y + (end_m > 12), ((end_m - 1) % 12) + 1, 1)
        return {"start": str(start), "end": str(end), "label": f"Q{qidx+1} {y}"}
    if "last year" in q:
        y = anchor.year - 1
        return {"start": f"{y}-01-01", "end": f"{y+1}-01-01", "label": str(y)}
    ym = re.search(r"\b((?:19|20)\d\d)\b", q)
    if ym and re.search(rf"\b(in|during|for)\s+{ym.group(1)}\b|\bthis year\b|per month in|by month in|by quarter in", q):
        y = int(ym.group(1))
        return {"start": f"{y}-01-01", "end": f"{y+1}-01-01", "label": str(y)}
    if "this year" in q:
        y = anchor.year
        return {"start": f"{y}-01-01", "end": f"{y+1}-01-01", "label": str(y)}
    return None

_STOPWORDS = {"what", "was", "were", "is", "are", "the", "a", "an", "of", "for",
              "in", "on", "by", "per", "how", "many", "much", "show", "me",
              "total", "give", "list", "get", "our", "my", "and", "or", "to",
              "last", "this", "month", "quarter", "year", "day", "week",
              "did", "do", "does", "have", "has", "with", "from", "all"}


def _content_tokens(text):
    return {t for t in re.split(r"[^a-z0-9]+", str(text).lower())
            if t and t not in _STOPWORDS}


def _nearest(question, candidates, limit=5):
    """Token-overlap neighbours for a REFUSAL message only. This never
    answers anything: exact-phrase matching decides what a question means
    (the Sprint 9 fix), and overlap here only picks which certified words
    the refusal teaches. No fuzzy guessing back in through the side door."""
    qt = _content_tokens(question)
    scored = []
    for name, words in candidates.items():
        ct = _content_tokens(words)
        # A shared stem counts half: "sales" should surface "sale" metrics
        # in the teaching list without ever matching them for an answer.
        score = len(qt & ct) + 0.5 * sum(
            1 for q in qt - ct for c in ct
            if len(q) >= 4 and len(c) >= 4 and (q.startswith(c[:4]) or c.startswith(q[:4])))
        if score:
            scored.append((-score, name))
    return [n for _, n in sorted(scored)[:limit]]


def _metric_vocabulary(pack, names):
    parts = []
    for n in names:
        m = pack["metrics"][n]
        syn = [s for s in (m.get("synonyms") or [])][:4]
        parts.append(f"{m.get('label', n)} ({n}"
                     + (f"; also: {', '.join(syn)}" if syn else "") + ")")
    return "; ".join(parts)


def _no_metric_refusal(question, pack):
    if not pack["metrics"]:
        return ("No certified metric matches this question. Certified metrics: "
                "(none yet) — certify a first metric from the review queue "
                "and Ask starts working.")
    candidates = {n: " ".join([n.replace("_", " "), str(m.get("label") or "")]
                              + [str(s) for s in m.get("synonyms") or []])
                  for n, m in pack["metrics"].items()}
    near = _nearest(question, candidates)
    shown = near or sorted(pack["metrics"])[:10]
    more = len(pack["metrics"]) - len(shown)
    return ("No certified metric matches this question — Verity matches "
            "certified labels and synonyms exactly and will not guess which "
            "metric you meant. "
            + ("Nearest certified vocabulary: " if near else "Certified metrics: ")
            + _metric_vocabulary(pack, shown)
            + (f"; and {more} more certified metric(s)" if more > 0 else "")
            + ". Ask with one of those phrases, or certify the metric this "
              "question needs.")

def _pii_refusal(q, pack):
    for ename, e in pack["entities"].items():
        for col in e.get("pii_columns") or []:
            bare = str(col).rsplit(".", 1)[-1]
            phrases = {bare.replace("_", " ")}
            phrases |= {t for t in bare.split("_") if t in PII_TOKENS}
            for p in phrases:
                if find_spans(q, p) or find_spans(q, p + "s") or find_spans(q, p + "es"):
                    return (f"{col} is a profiled PII/secret column in this workspace and no "
                            f"certified metric exposes it. Refused.")
    return None

def _dimension_index(pack):
    """'<entity>.<dim>' -> set of phrases a question might use for it."""
    index = {}
    for ename, e in pack["entities"].items():
        for d in e.get("dimensions", []) or []:
            dim_id = f"{ename}.{d['name']}"
            phrases = {d["name"].replace("_", " "),
                       f"{ename.replace('_', ' ')} {d['name'].replace('_', ' ')}"}
            if d.get("label"): phrases.add(str(d["label"]).lower())
            phrases |= {str(s).lower() for s in d.get("synonyms") or []}
            index[dim_id] = {p for p in phrases if p}
    return index

def _by_phrase(q):
    """The text after by/per, trimmed at time/qualifier words. None if absent."""
    m = re.search(r"\b(?:by|per)\s+([a-z][a-z0-9_ ]*)", q)
    if not m:
        return None
    tail = m.group(1).strip()
    tail = re.split(r"\b(?:in|last|this|for|during|vs|versus|over|between)\b", tail)[0]
    return " ".join(tail.split()).strip(" ?.,") or None

def resolve_dimensions(q, pack, metrics):
    """Returns (dimensions, error_status, error_reason). A by/per phrase that
    cannot be honoured is an error, never silently ignored."""
    tail = _by_phrase(q)
    if not tail:
        return [], None, ""
    if tail in GRAINS:
        return [tail], None, ""
    index = _dimension_index(pack)
    exact = [d for d, phrases in index.items() if tail in phrases]
    # Exact phrases only. A loose suffix match answered the live Sprint 9
    # benchmark's multi-hop grouping by silently dropping the entity the
    # question named and grouping by a same-named dimension elsewhere —
    # a wrong answer, the one outcome worse than a refusal.
    matches = exact
    if not matches:
        near = _nearest(tail, {d: d.replace(".", " ").replace("_", " ") + " "
                                + " ".join(phrases)
                                for d, phrases in index.items()})
        allowed_dims = sorted({d for name in metrics
                               for d in pack["metrics"][name].get("dimensions_allowed") or []})
        return [], "refuse", (
            f"'by {tail}' does not match any certified dimension in this "
            "workspace. Refused rather than guessing a grouping — exact "
            "phrases only, so a same-named dimension on another entity is "
            "never substituted. "
            + (f"Nearest certified dimensions: {', '.join(near)}. " if near else "")
            + (f"Dimensions allowed for {', '.join(metrics)}: "
               f"{', '.join(allowed_dims) or 'none'}; time grains: "
               f"{', '.join(GRAINS)}."))
    allowed = set()
    for name in metrics:
        allowed |= set(pack["metrics"][name].get("dimensions_allowed") or [])
    usable = sorted(d for d in matches if d in allowed)
    if not usable:
        return [], "refuse", (f"'by {tail}' ({', '.join(sorted(matches))}) is not an allowed "
                              f"dimension for {', '.join(metrics)} — no certified join path "
                              f"supports it. Refused rather than inventing one. "
                              f"Dimensions allowed here: "
                              f"{', '.join(sorted(allowed)) or 'none'}; time grains: "
                              f"{', '.join(GRAINS)}.")
    if len(usable) > 1:
        return [], "clarify", (f"'by {tail}' could mean {', '.join(usable)}. Which certified "
                               f"dimension should I group by?")
    return usable, None, ""

def plan(question, anchor=None, pack=None):
    pack = pack or load_pack()
    anchor = anchor or datetime.date.today()
    q = question.lower()
    for pat, reason in SCOPE_REFUSALS:
        if re.search(pat, q):
            return QueryPlan(status="refuse", reason=reason)
    pii = _pii_refusal(q, pack)
    if pii:
        return QueryPlan(status="refuse", reason=pii)
    hits = retrieve(question, pack)
    ambiguous = [h for h in hits if h.get("ambiguous")]
    if ambiguous:
        h = ambiguous[0]
        cands = "; ".join(f"{n} ({pack['metrics'][n].get('label', n)})" for n in h["metrics"])
        if h["reason"] == "recorded_ambiguous":
            reason = (f"'{h['phrase']}' is recorded as ambiguous in this workspace — the closest "
                      f"certified definition is {cands}. Is that what you mean, or should a "
                      f"different metric be certified for it?")
        else:
            reason = (f"'{h['phrase']}' matches more than one certified metric: {cands}. "
                      f"Which certified definition should I use?")
        return QueryPlan(status="clarify", reason=reason, retrieved=hits)
    if not hits:
        return QueryPlan(status="refuse", reason=_no_metric_refusal(question, pack))
    metrics = [h["metric"] for h in hits]
    dims, err_status, err_reason = resolve_dimensions(q, pack, metrics)
    if err_status:
        return QueryPlan(status=err_status, reason=err_reason, metrics=metrics, retrieved=hits)
    return QueryPlan(status="answer", metrics=metrics, dimensions=dims,
                     time_range=parse_time(q, anchor), retrieved=hits)
