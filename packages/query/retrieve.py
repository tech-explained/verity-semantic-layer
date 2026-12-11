"""Retrieval over certified objects only (spec §7.3 step 1). Sprint 8: fully
pack-driven. The phrase index is built from the certified pack itself — each
metric's name, label, and synonyms, plus any ambiguous_phrases a certifier
recorded. There is no built-in vocabulary for any particular warehouse.

Longer phrases claim their text span first, so a qualified phrase ("gross X")
does not also trigger the bare word inside it. Ambiguity is structural:
- the same span claimed by 2+ certified metrics (a synonym two certifiers
  both used) -> an ambiguous hit naming every candidate;
- a span matching a metric's ambiguous_phrases -> an ambiguous hit.
The planner turns ambiguous hits into a clarification, never a guess.
Uncertified objects are never in the index, so they can never be retrieved.
"""
import re
from .semantic import load_pack

def find_spans(q, phrase):
    """Word-boundary spans of `phrase` in lower-cased `q` (flexible whitespace)."""
    phrase = " ".join((phrase or "").lower().split())
    if not phrase:
        return []
    pat = r"(?<![a-z0-9_])" + r"\s+".join(re.escape(w) for w in phrase.split(" ")) + r"(?![a-z0-9_])"
    return [(m.start(), m.end()) for m in re.finditer(pat, q)]

def metric_phrases(name, m):
    out = []
    for p in [name.replace("_", " "), m.get("label") or ""] + list(m.get("synonyms") or []):
        p = " ".join(str(p).lower().split())
        if p and (p, "metric") not in out:
            out.append((p, "metric"))
    for p in m.get("ambiguous_phrases") or []:
        p = " ".join(str(p).lower().split())
        if p:
            out.append((p, "ambiguous"))
    return out

def retrieve(question, pack=None):
    pack = pack or load_pack()
    q = question.lower()
    matches = []  # (start, end, phrase, metric, kind)
    for name, m in pack["metrics"].items():
        for phrase, kind in metric_phrases(name, m):
            for start, end in find_spans(q, phrase):
                matches.append((start, end, phrase, name, kind))
    # Longest span first; ties keep every claimant of the same span together.
    matches.sort(key=lambda x: (-(x[1] - x[0]), x[0], x[2], x[3]))
    claimed, groups = [], {}
    for start, end, phrase, name, kind in matches:
        if (start, end) in groups:
            groups[(start, end)].append((phrase, name, kind))
            continue
        if any(start < c_end and end > c_start for c_start, c_end in claimed):
            continue  # inside a longer phrase that already claimed this text
        claimed.append((start, end))
        groups[(start, end)] = [(phrase, name, kind)]
    hits = []
    for (start, end), claimants in sorted(groups.items()):
        phrase = claimants[0][0]
        names = sorted({n for _, n, _ in claimants})
        recorded = sorted({n for _, n, k in claimants if k == "ambiguous"})
        direct = sorted({n for _, n, k in claimants if k == "metric"})
        if recorded and not direct:
            hits.append({"ambiguous": True, "phrase": phrase, "metrics": recorded,
                         "reason": "recorded_ambiguous", "score": 1.0, "span": [start, end]})
        elif len(direct) > 1:
            hits.append({"ambiguous": True, "phrase": phrase, "metrics": direct,
                         "reason": "shared_synonym", "score": 1.0, "span": [start, end]})
        elif direct and not any(h.get("metric") == direct[0] for h in hits):
            hits.append({"metric": direct[0], "phrase": phrase, "score": 1.0, "span": [start, end]})
    return hits
