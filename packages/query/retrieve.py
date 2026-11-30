"""Retrieval over certified objects only (spec §7.3 step 1).
Sprint 1: deterministic phrase/synonym scoring. Sprint 3+: embeddings over the same index.
Uncertified objects are never in the index, so they can never be retrieved.
Longer phrases claim their text span first, so 'gross revenue' does not also
trigger the bare 'revenue' -> net_revenue mapping inside it."""
from .semantic import load_pack, PHRASES

def retrieve(question, pack=None):
    pack = pack or load_pack()
    q = question.lower()
    claimed = []  # (start, end) spans already taken by a longer phrase
    hits = []
    for phrase, name in sorted(PHRASES, key=lambda x: -len(x[0])):
        start = q.find(phrase)
        if start == -1 or name not in pack["metrics"]:
            continue
        end = start + len(phrase)
        if any(start < c_end and end > c_start for c_start, c_end in claimed):
            continue
        if any(h["metric"] == name for h in hits):
            continue
        claimed.append((start, end))
        hits.append({"metric": name, "phrase": phrase, "score": 1.0})
    hits.sort(key=lambda h: q.find(h["phrase"]))
    if hits: return hits
    # Generic fallback (Sprint 7): match any certified metric in THIS pack by its
    # normalized name, label, or synonyms — this is what makes workspace packs
    # (count_orders, sum_payments_amount, ...) askable without demo phrase rules.
    for name, m in pack["metrics"].items():
        candidates = [name.replace("_", " "), (m.get("label") or "").lower()] + [s.lower() for s in (m.get("synonyms") or [])]
        for cand in candidates:
            if cand and cand in q:
                return [{"metric": name, "phrase": cand, "score": 0.9}]
    return []
