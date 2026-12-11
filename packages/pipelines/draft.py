"""Draft pipeline (spec §7.2 steps 3-7). Explicit state machine — each step takes and
returns the state dict and appends to state['log']; a step may only advance on its
output artifact, mirroring Da's harness rule. Deterministic steps do the structural
work; the LLM (when configured) only enriches names/labels/synonyms/descriptions.
Every drafted object: status='draft' (NEVER certified), confidence, evidence[], and
the model+prompt version that produced it. Drafts are written to a SEPARATE pack
directory — the query path loads only the certified pack, so drafts cannot leak in.

Sprint 8: drafts propose, never decide. Profile data now becomes unconfirmed
suggested_filters (status enums with their observed values, soft-delete flags,
booleans), populated dimensions_allowed (low-cardinality non-PII attributes on the
metric's table and one certified-join hop away), PII columns on entities, and a
time dimension chosen by column type + name ranking. A suggestion is inert: the
compiler does not read suggested_filters at all, so ignoring one cannot change SQL.
Partition children are crawled but not drafted (the partitioned parent is the
table a human means). Name-inferred joins understand singular table names and
real PK column names, and stay low-confidence.

Sprint 9 (BigQuery): no enforced PK/FK, so a profile candidate key
(approx-distinct ≈ rows) is proposed as a CANDIDATE — named that in the YAML,
lower confidence, evidence attached — never dressed as a constraint. The
partition column is preferred as the time dimension, a metric on a partitioned
table carries its cost warning from birth, nested/repeated fields draft
nothing, and the time column's type travels with the metric so the compiler
can prune partitions with typed literals.
Sprint 10: the queue shows its work. Tables get an evidence-carrying role
(packages/pipelines/roles.py), every metric draft a tier
(recommended/review/probably_not) with a human-readable tier_reason, real
confidence that ranks within the tier, drafted exact-phrase synonyms, narrow
avg drafts where a sum would be dishonest, and inert ratio proposals whose
parents must be certified first. Nothing is silently dropped: demoted drafts
stay in the queue with the reason, certifiable by a human who knows better.
"""
import json, pathlib, re
import yaml
from .roles import (DEMOTED_ROLES, TIER_ORDER, classify_tables,
                    confidence as role_confidence, non_additive)

PROMPT_VERSION = "v1"
ACTOR_FKS = ("customer_id", "user_id", "account_id", "member_id")
RATE_COLS = ("unit_price", "unit_cost", "price_per", "rate")
STATUS_HINTS = ("status", "state", "type", "flag", "stage", "kind")
SOFT_DELETE = ("deleted_at", "deleted_on", "is_deleted", "deleted", "archived_at", "is_archived")
MONEY_HINTS = ("amount", "amt", "cost", "price", "sales", "revenue", "total", "balance", "fee")
SKIP_SUM = ("year", "zip", "postal", "latitude", "longitude", "lat", "lng", "lon")
NON_DIM_TYPES = ("bytea", "tsvector", "json", "array", "[]", "uuid", "blob",
                 "geography", "bytes", "interval", "struct", "record", "range")

def _singular(table):
    if table.endswith("ies"): return table[:-3] + "y"
    if table.endswith(("ches", "shes", "xes", "ses", "zes")): return table[:-2]
    if table.endswith("s") and not table.endswith("ss"): return table[:-1]
    return table

def _label(name): return name.replace("_", " ").title()
def _ref(t): return t.get("qualified_name") or t["name"]
def _prof(c): return c.get("profile") or {}
def _type(c): return (c.get("type") or "").lower()
def _is_numeric(c): return any(k in _type(c) for k in ("int", "numeric", "decimal", "real", "float", "double", "money"))
def _is_time(c):
    return any(k in _type(c) for k in ("timestamp", "datetime", "date")) or \
        c["name"].endswith(("_at", "_date", "_on"))
def _skipped(c):
    """Nested/repeated (BigQuery structs/arrays): marked in the graph, drafted
    as nothing — a struct is not a dimension until someone models it."""
    return bool(c.get("nested") or c.get("repeated"))
def _candidate_pk(t):
    """Best profile candidate key: id-shaped first, never a PII column, column
    order as the tiebreak. A unique timestamp is evidence of uniqueness, not
    of identity, so it loses to anything named like a key."""
    def rank(c):
        n = c["name"]
        return (0 if n == "id" else 1 if n.endswith("_id") else 2 if n.endswith(("_key", "_uuid", "_guid"))
                else 4 if _is_time(c) else 3, bool(c.get("nullable")))
    cands = [(rank(c), i, c) for i, c in enumerate(t["columns"])
             if c.get("candidate_key") and not _prof(c).get("pii_suspected") and not _skipped(c)]
    return min(cands)[2]["name"] if cands else None
def _tables(state):
    return [t for t in state["graph"]["tables"] if not t.get("is_partition")]

def _entity_names(state):
    """Table qualified_name -> entity name, schema-prefixed only on collision."""
    names, taken = {}, set()
    for t in _tables(state):
        base = _singular(t["name"])
        name = base if base not in taken else f"{t.get('schema') or 'x'}_{base}"
        taken.add(name); names[_ref(t)] = name
    return names

def _is_dimension(c):
    # candidate keys too: a 10-row table's id is low-cardinality, not a dimension
    if c["primary_key"] or c.get("candidate_key") or c["foreign_key"] or _prof(c).get("pii_suspected") or _skipped(c):
        return False
    if _is_time(c) or any(k in _type(c) for k in NON_DIM_TYPES):
        return False
    distinct = _prof(c).get("distinct_count")
    if distinct is None:  # unprofiled (capped table, BigQuery fake): text/bool only
        return any(k in _type(c) for k in ("text", "varchar", "character", "bool", "string"))
    if distinct <= 1 and _type(c) not in ("boolean", "bool"):
        return distinct == 1 and False  # constant columns group nothing
    return distinct <= 20 if _is_numeric(c) else distinct <= 50

# ---- step 1: entities ----
def draft_entities(state):
    entities, names = [], _entity_names(state)
    state["table_roles"] = classify_tables(state["graph"]["tables"])
    skipped = [t["name"] for t in state["graph"]["tables"] if t.get("is_partition")]
    if skipped:
        state["log"].append(f"entities: skipped {len(skipped)} partition children "
                            f"({', '.join(skipped[:4])}…) — the parent is the table a human means")
    for t in _tables(state):
        pk = next((c["name"] for c in t["columns"] if c["primary_key"]), None)
        cand = None if pk else _candidate_pk(t)
        ref, name = _ref(t), names[_ref(t)]
        dims = [c["name"] for c in t["columns"] if _is_dimension(c)]
        pii = [f"{ref}.{c['name']}" for c in t["columns"] if _prof(c).get("pii_suspected")]
        pii_reasons = {f"{ref}.{c['name']}": _prof(c).get("pii_reason")
                       for c in t["columns"] if _prof(c).get("pii_suspected")}
        info = state["table_roles"].get(ref) or {}
        kind = t.get("kind", "table")
        conf = 0.9 if pk else 0.75 if cand and kind == "table" else (0.6 if kind != "table" else 0.65)
        extra = {}
        if cand:
            ev = next((c.get("candidate_key_evidence") for c in t["columns"] if c["name"] == cand), None)
            extra = {"primary_key_candidate": True,
                     "candidate_keys": [f"{ref}.{k}" for k in t.get("candidate_keys") or [cand]],
                     "candidate_key_evidence": ev}
        if t.get("partitioning") or t.get("clustering_fields"):
            extra.update(partitioning=t.get("partitioning"),
                         clustering_fields=t.get("clustering_fields") or [])
        entities.append({"name": name, "label": _label(name), **extra,
            "description": f"Drafted from {kind} {ref} ({t.get('row_count')} rows). Needs SME description.",
            "table": ref, "primary_key": f"{ref}.{pk or cand}" if (pk or cand) else None, "kind": kind,
            "status": "draft", "version": 0, "confidence": conf,
            "dimensions": [{"name": d, "column": f"{ref}.{d}"} for d in dims],
            "pii_columns": pii, "pii_column_reasons": pii_reasons,
            "table_role": info.get("role"), "table_role_reason": info.get("role_reason"),
            **({"duplicate_of": info["duplicate_of"]} if info.get("duplicate_of") else {}),
            **({"duplicate_hint": info["duplicate_hint"]} if info.get("duplicate_hint") else {}),
            "evidence": [{"type": "schema", "ref": f"{kind} {ref}, pk={pk}, rows={t.get('row_count')}"
                          + (" (approx)" if t.get("row_count_approx") else "")}]
                        + ([{"type": "profile", "ref": f"candidate key {cand}: {extra.get('candidate_key_evidence')}"}] if cand else []),
            "produced_by": state["producer"]})
    state["entities"] = entities
    state["log"].append(f"entities: {len(entities)} drafted")
    return state

# ---- step 2: joins (FK-backed deterministic; name-inferred marked low confidence) ----
def draft_joins(state):
    names = _entity_names(state)
    by_ref = {_ref(t): t for t in _tables(state)}
    joins, seen, taken = [], set(), set()
    def add(t, col, target_ref, target_col, conf, evidence, fanout="none"):
        base = f"{names[_ref(t)]}_{names.get(target_ref, _singular(target_ref.rsplit('.',1)[-1]))}"
        name = base if base not in taken else f"{base}_{col}"
        taken.add(name)
        joins.append({"name": name, "from": names[_ref(t)],
            "to": names.get(target_ref, _singular(target_ref.rsplit(".", 1)[-1])),
            "on": f"{_ref(t)}.{col} = {target_ref}.{target_col}",
            "relationship": "many_to_one", "fanout_risk": fanout, "status": "draft",
            "confidence": conf, "evidence": [{"type": "schema", "ref": evidence}],
            "produced_by": state["producer"]})
    for t in _tables(state):
        for c in t["columns"]:
            if c["foreign_key"] and c["foreign_key"]["table"] in by_ref:
                seen.add((_ref(t), c["name"]))
                add(t, c["name"], c["foreign_key"]["table"], c["foreign_key"]["column"], 0.95,
                    f"FK {_ref(t)}.{c['name']} (declared constraint)")
    # name-inferred: <x>_id with no FK, a table for x exists (singular or plural),
    # and it has a PK we can name. Partitioned parents often carry FKs only on
    # their children — this is the path that proposes those joins, at 0.55.
    for t in _tables(state):
        for c in t["columns"]:
            if c["foreign_key"] or _skipped(c) or not c["name"].endswith("_id") or (_ref(t), c["name"]) in seen:
                continue
            x = c["name"][:-3]
            target = next((u for u in _tables(state)
                           if _ref(u) != _ref(t) and _singular(u["name"]) == x), None)
            if not target:
                continue
            cols = {k["name"] for k in target["columns"]}
            pk = next((k["name"] for k in target["columns"] if k["primary_key"]), None)
            cand = None if pk else _candidate_pk(target)
            target_col = pk or cand or next((k for k in (c["name"], "id") if k in cols), None)
            if target_col:
                add(t, c["name"], _ref(target), target_col, 0.55,
                    f"naming convention only: {_ref(t)}.{c['name']} — NO declared FK"
                    + (f"; target key {cand} is a profile candidate, not a constraint" if cand else ""),
                    fanout="possible")
    state["joins"] = joins
    state["log"].append(f"joins: {len(joins)} drafted ({sum(1 for j in joins if j['confidence']>=0.9)} FK-backed, "
                        f"{sum(1 for j in joins if j['confidence']<0.9)} name-inferred)")
    return state

# ---- step 3: metrics (deterministic drafting model) ----
def _time_column(t):
    part = (t.get("partitioning") or {}).get("field")
    if part:   # the partition column wins: filtering it is what prunes (and bills less)
        col = next((c for c in t["columns"] if c["name"] == part), None)
        if col is not None and _is_time(col) and not _skipped(col):
            return part
    cands = [c for c in t["columns"] if _is_time(c) and not _skipped(c)]
    if not cands: return None
    sing = _singular(t["name"])
    def score(c):
        n, s = c["name"], 0
        if n.startswith(sing): s += 3
        if any(k in n for k in ("created", "create", "placed", "ordered", "paid", "occurred", "event", "signup", "started")): s += 2
        if n.endswith(("_at", "_date", "_on")): s += 1
        if any(k in n for k in ("last_update", "updated", "modified")): s -= 5
        if "deleted" in n or "archived" in n: s -= 6
        if any(k in n for k in ("return", "ended", "closed", "completed_at")): s -= 2
        return s
    return max(cands, key=score)["name"]

def _suggested_filters(t):
    """Unconfirmed proposals from profile data. Inert until a human applies one."""
    out, ref = [], _ref(t)
    for c in t["columns"]:
        n, prof = c["name"], _prof(c)
        if prof.get("pii_suspected") or _skipped(c):
            continue
        observed = prof.get("observed_values")
        if n in SOFT_DELETE or "deleted" in n:
            if _is_time(c):
                out.append({"column": f"{ref}.{n}", "op": "is_null", "values": [],
                            "kind": "soft_delete", "confirmed": False,
                            "reason": f"{n} looks like a soft-delete timestamp; most metrics should exclude deleted rows"})
            else:
                out.append({"column": f"{ref}.{n}", "op": "eq", "values": [False],
                            "observed_values": observed, "kind": "soft_delete", "confirmed": False,
                            "reason": f"{n} looks like a soft-delete flag; most metrics should exclude deleted rows"})
        elif any(h == n or n.endswith("_" + h) or n.startswith(h + "_") for h in STATUS_HINTS) \
                and observed is not None and len(observed) <= 20:
            out.append({"column": f"{ref}.{n}", "op": "in", "values": [],
                        "observed_values": observed, "kind": "enum", "confirmed": False,
                        "reason": f"{n} is a status-like enum with {len(observed)} observed values; "
                                  f"pick the ones this metric should count"})
        elif _type(c) in ("boolean", "bool") and observed is not None:
            out.append({"column": f"{ref}.{n}", "op": "eq", "values": [],
                        "observed_values": observed, "kind": "boolean", "confirmed": False,
                        "reason": f"{n} is a boolean flag; decide whether this metric filters on it"})
    return out

def _synonyms(kind, tname, sing, cname=None):
    """Drafted synonyms from structure only (Sprint 10 phrasing slice).
    Exact phrases a person plausibly types, never fuzzy guessing and
    never an LLM: retrieval still matches exact spans, and a synonym two
    metrics share clarifies structurally instead of picking one."""
    sing_words = sing.replace("_", " ")
    # Plural, never the bare singular: a count_rental synonym "rental"
    # would claim "rental revenue" questions that mean the money metric.
    if tname.endswith("s") or any(ch.isdigit() for ch in tname):
        plural = tname.replace("_", " ")
    elif sing.endswith("y"):
        plural = (sing[:-1] + "ies").replace("_", " ")
    elif sing.endswith(("s", "x", "ch", "sh")):
        plural = (sing + "es").replace("_", " ")
    else:
        plural = (sing + "s").replace("_", " ")
    if kind == "count":
        out = [plural, f"how many {plural}", f"number of {plural}",
               f"{sing_words} count"]
    elif kind == "sum":
        col = cname.replace("_", " ")
        out = [f"total {sing_words} {col}", f"{sing_words} {col} total",
               f"total {col}"]
    elif kind == "avg":
        col = cname.replace("_", " ")
        out = [f"average {sing_words} {col}", f"avg {sing_words} {col}"]
    elif kind == "distinct":
        actor = cname.replace("_id", "").replace("_", " ")
        out = [f"distinct {actor}s", f"unique {actor}s",
               f"distinct {actor}s ({sing_words})"]
    elif kind == "ratio":
        col = cname.replace("_", " ")
        out = [f"average {sing_words} {col}", f"{col} per {sing_words}",
               f"avg {sing_words} {col}"]
    else:
        out = []
    seen, clean = set(), []
    for s in out:
        s = " ".join(s.lower().split())
        if s and s not in seen:
            seen.add(s); clean.append(s)
    return clean


def _count_tier(role, info, tname):
    if role == "aggregated_view":
        return "probably_not", (f"counting the groups of an aggregated view "
                                f"({tname}) is not a business metric — its "
                                "pre-summed measures are the certifiable part")
    if role in DEMOTED_ROLES:
        return "probably_not", info["role_reason"]
    if role == "fact":
        return "recommended", (f"row count on a fact table — {info['role_reason']}. "
                               "The certifier still decides status/filter rules")
    if role == "dimension":
        return "review", (f"counting a dimension can be real (how many "
                          f"{tname} exist) but is rarely the first metric a "
                          f"pilot needs — {info['role_reason']}")
    return "review", info["role_reason"]


def _sum_tier(role, info, c, na):
    if role in DEMOTED_ROLES:
        return "probably_not", info["role_reason"] + (
            f" Also: {na[1]}" if na else "")
    if na:
        kind, reason = na
        if kind == "duration" and role == "fact":
            return "review", (f"{c['name']} is a duration on a fact table — "
                              "a total can be honest here (total call/processing "
                              "time), but a human must confirm that is what "
                              "this column means; the average is also drafted")
        return "probably_not", reason
    n = c["name"].lower()
    if role == "aggregated_view":
        if n.startswith(("avg_", "average_")) or n.endswith("_avg"):
            return "probably_not", (f"{c['name']} is already an average per "
                                    "group — summing averages is not a total")
        return "recommended", (f"pre-summed measure on an aggregated view — "
                               f"{info['role_reason']}. Check it is not also "
                               "certified from the fact it was rolled up from")
    if role == "fact":
        if any(k in n for k in MONEY_HINTS + ("quantity", "qty", "units", "gross",
                                              "net", "charge", "volume", "num_of", "number_of")):
            return "recommended", (f"additive measure on a fact table — "
                                   f"{info['role_reason']}. Status/filter "
                                   "rules are still the certifier's call")
        return "review", (f"numeric column on a fact table with no money/"
                          f"quantity evidence in its name or profile — "
                          "additive is a guess a human should confirm")
    if role == "dimension":
        return "review", (f"numeric column on a dimension — sums over "
                          "entities are sometimes real and often catalogue "
                          "arithmetic; a human decides")
    return "review", info["role_reason"]


def draft_metrics(state):
    metrics, names = [], _entity_names(state)
    ents = {e["name"]: e for e in state["entities"]}
    roles = state.get("table_roles") or classify_tables(state["graph"]["tables"])
    state["table_roles"] = roles
    def dims_for(t):
        own = names[_ref(t)]
        out = [f"{own}.{d['name']}" for d in ents[own]["dimensions"]]
        for j in state["joins"]:
            if j["from"] == own and j["to"] in ents:
                out += [f"{j['to']}.{d['name']}" for d in ents[j["to"]]["dimensions"]]
        return sorted(set(out))
    for t in _tables(state):
        tname, ref, sing = t["name"], _ref(t), names[_ref(t)]
        info = roles.get(ref) or {"role": "table", "role_reason": "unclassified",
                                  "signals": {}}
        role, sig = info["role"], info.get("signals") or {}
        pk = (next((c["name"] for c in t["columns"] if c["primary_key"]), None)
              or _candidate_pk(t)
              or next((c["name"] for c in t["columns"] if not _skipped(c)), "id"))
        time_col = _time_column(t)
        part = t.get("partitioning") or {}
        cost = {}
        if time_col:
            cost["time_dimension_type"] = next(c.get("type") for c in t["columns"] if c["name"] == time_col)
        if part.get("field"):
            cost.update(partition_column=f"{ref}.{part['field']}",
                        partition_require_filter=bool(part.get("require_partition_filter")),
                        warnings=[f"cost warning: {ref} is partitioned on {part['field']}; "
                                  f"a query with no filter on it scans every partition "
                                  f"(priced and capped before it runs, but certify a time "
                                  f"dimension people will actually filter)"
                                  + ("; this table REQUIRES a partition filter"
                                     if part.get("require_partition_filter") else "")])
        common = {**cost, "time_dimension": f"{ref}.{time_col}" if time_col else None,
                  "grains": ["day", "week", "month", "quarter", "year"],
                  "dimensions_allowed": dims_for(t),
                  "suggested_filters": _suggested_filters(t),
                  "table_role": role, "table_role_reason": info["role_reason"],
                  **({"duplicate_of": info["duplicate_of"]} if info.get("duplicate_of") else {}),
                  **({"duplicate_hint": info["duplicate_hint"]} if info.get("duplicate_hint") else {}),
                  "status": "draft", "version": 0, "produced_by": state["producer"]}
        tier, tier_reason = _count_tier(role, info, tname)
        metrics.append({"name": f"count_{tname}", "label": f"{_label(sing)} Count",
            "description": f"Draft: count of rows in {ref}. Certifier must decide the business filters (see suggested_filters) before this means anything.",
            "synonyms": _synonyms("count", tname, sing),
            "measure": {"agg": "count", "expr": f"{ref}.{pk}", "filters": []},
            "tier": tier, "tier_reason": tier_reason,
            "confidence": role_confidence(tier, sig, "count") if sig else 0.5,
            "evidence": [{"type": "schema", "ref": f"row count pattern on {ref} ({t.get('row_count')} rows)"},
                         {"type": "table_role", "ref": info["role_reason"]}],
            **common})
        for c in t["columns"]:
            cname = c["name"]
            if _skipped(c):
                continue
            if _is_numeric(c) and not c["primary_key"] and not c["foreign_key"] \
                    and not cname.endswith("_id") and cname not in ("id", "sid", "fid") \
                    and not _prof(c).get("pii_suspected"):
                if any(k == cname or cname.endswith("_" + k) for k in SKIP_SUM):
                    state["log"].append(f"metrics: skipped sum for {ref}.{cname} (year/geo/postal — never a measure)")
                    continue
                na = non_additive(c, t, role=role)
                tier, tier_reason = _sum_tier(role, info, c, na)
                m = {"name": f"sum_{tname}_{cname}", "label": f"Total {_label(cname)} ({_label(sing)})",
                    "description": f"Draft: sum of {ref}.{cname}. Certifier must decide status/filter rules (see suggested_filters) and a business name.",
                    "synonyms": _synonyms("sum", tname, sing, cname),
                    "measure": {"agg": "sum", "expr": f"{ref}.{cname}", "filters": []},
                    "tier": tier, "tier_reason": tier_reason,
                    **({"non_additive": {"kind": na[0], "reason": na[1]}} if na else {}),
                    "confidence": role_confidence(tier, sig, "sum", c) if sig else 0.5,
                    "evidence": [{"type": "schema", "ref": f"numeric column {ref}.{cname}, distinct={_prof(c).get('distinct_count')}, min={_prof(c).get('min')}, max={_prof(c).get('max')}"},
                                 {"type": "table_role", "ref": info["role_reason"]}],
                    **common}
                if any(k in cname for k in MONEY_HINTS): m["format"] = "money"
                metrics.append(m)
                # Avg drafts are new in Sprint 10 and deliberately narrow:
                # only where the sum was demoted for a per-row reason (age,
                # catalogue price, duration, rate), only on tables whose
                # role survived, and never above review tier. Promiscuous
                # averages would inflate the queue they are meant to clean.
                if na and na[0] in ("person_attribute", "catalogue_price",
                                    "duration", "rate") \
                        and role not in DEMOTED_ROLES and role != "aggregated_view":
                    a = {"name": f"avg_{tname}_{cname}",
                         "label": f"Average {_label(cname)} ({_label(sing)})",
                         "description": f"Draft: average of {ref}.{cname} per row. {na[1]}",
                         "synonyms": _synonyms("avg", tname, sing, cname),
                         "measure": {"agg": "avg", "expr": f"{ref}.{cname}", "filters": []},
                         "tier": "review",
                         "tier_reason": (f"average proposed because the sum is "
                                         f"not honest: {na[1]} Averages are "
                                         "review-tier only — a human confirms "
                                         "the per-row meaning and filters"),
                         "confidence": role_confidence("review", sig, "avg", c) if sig else 0.5,
                         "evidence": [{"type": "schema", "ref": f"per-row numeric {ref}.{cname} ({na[0]})"},
                                      {"type": "table_role", "ref": info["role_reason"]}],
                         **common}
                    if any(k in cname for k in MONEY_HINTS): a["format"] = "money"
                    metrics.append(a)
            if cname in ACTOR_FKS and (c["foreign_key"] or
                    any(j["from"] == sing and f".{cname} " in j["on"] + " " for j in state["joins"])):
                if role in DEMOTED_ROLES or role == "aggregated_view":
                    tier, tier_reason = "probably_not", info["role_reason"]
                elif role == "fact":
                    tier, tier_reason = "recommended", (
                        f"distinct actors seen in a fact table — {info['role_reason']}. "
                        "What 'active' means is still the certifier's filter call")
                else:
                    tier, tier_reason = "review", info["role_reason"]
                metrics.append({"name": f"distinct_{tname}_{cname.replace('_id','')}s",
                    "label": f"Distinct {_label(cname.replace('_id',''))}s ({_label(sing)})",
                    "description": f"Draft: distinct {cname} seen in {ref}. Certifier must define what 'active' means (filters) before use.",
                    "synonyms": _synonyms("distinct", tname, sing, cname),
                    "measure": {"agg": "count_distinct", "expr": f"{ref}.{cname}", "filters": []},
                    "tier": tier, "tier_reason": tier_reason,
                    "confidence": role_confidence(tier, sig, "count_distinct", c) if sig else 0.5,
                    "evidence": [{"type": "schema", "ref": f"actor key {ref}.{cname}"},
                                 {"type": "table_role", "ref": info["role_reason"]}],
                    **common})
    metrics += _derived_proposals(state, metrics, names, roles)
    # metric name collisions across schemas: keep the first, log the rest
    seen, unique = set(), []
    for m in metrics:
        if m["name"] in seen:
            state["log"].append(f"metrics: dropped duplicate draft name {m['name']} ({m['measure']['expr']})")
            continue
        seen.add(m["name"]); unique.append(m)
    state["metrics"] = unique
    tiers = {t: sum(1 for m in unique if m.get("tier") == t)
             for t in ("recommended", "review", "probably_not")}
    state["log"].append(f"metrics: {len(unique)} drafted, tiers {tiers}, "
                        f"{sum(len(m['suggested_filters']) for m in unique)} unconfirmed filter suggestions")
    return state


def _derived_proposals(state, metrics, names, roles):
    """Obvious ratio pairs, review tier, counted in the denominator.

    Narrow on purpose: a recommended money sum on a fact table divided by
    that same table's recommended count (the average-order-value shape),
    at most two per table. The parents are DRAFTS at this point, so the
    proposal is inert — it cannot preview or certify until a human has
    certified both parents and re-confirmed the ratio against their
    certified versions. Filtered-count ratios (conversion) are not
    proposed: no filtered draft exists until a human decides the filter,
    and inventing one here would be the drafter deciding business rules.
    """
    by_name = {m["name"]: m for m in metrics}
    out = []
    priority = ("revenue", "amount", "sales", "gross", "total", "net", "amt")
    for t in _tables(state):
        tname, ref, sing = t["name"], _ref(t), names[_ref(t)]
        info = roles.get(ref) or {}
        if info.get("role") != "fact":
            continue
        count = by_name.get(f"count_{tname}")
        if not count or count.get("tier") != "recommended":
            continue
        sums = [m for m in metrics
                if m["measure"]["agg"] == "sum" and m.get("tier") == "recommended"
                and m.get("format") == "money"
                and str(m["measure"]["expr"]).rsplit(".", 1)[0] == ref]
        sums.sort(key=lambda m: (next((i for i, k in enumerate(priority)
                                       if k in m["name"]), len(priority)),
                                 -m["confidence"], m["name"]))
        if len(sums) > 2:
            state["log"].append(
                f"derived: {ref} has {len(sums)} recommended money sums; "
                f"proposing ratios for the first 2 only "
                f"({', '.join(m['name'] for m in sums[:2])}) — the rest are "
                "one human-created ratio away, not queue filler")
        for s in sums[:2]:
            cname = str(s["measure"]["expr"]).rsplit(".", 1)[-1]
            out.append({
                "name": f"average_{tname}_{cname}",
                "label": f"Average {_label(cname)} per {_label(sing)}",
                "description": (f"Proposed ratio: {s['name']} / {count['name']} "
                                f"on {ref}. Both parents must be certified "
                                "first; the ratio then binds their certified "
                                "versions and refuses if either is "
                                "re-certified without re-confirmation."),
                "synonyms": _synonyms("ratio", tname, sing, cname),
                "measure": {"agg": "derived",
                            "expr": f"{s['name']} / {count['name']}", "filters": []},
                "derived": {"kind": "ratio", "proposal": True,
                            "numerator": {"name": s["name"], "version": None},
                            "denominator": {"name": count["name"], "version": None},
                            "base_table": ref, "zero_denominator": "null"},
                "tier": "review",
                "tier_reason": ("proposed ratio of two recommended drafts on "
                                "the same fact table (money sum / row count). "
                                "Review tier only, never auto-certified, and "
                                "inert until both parents are certified"),
                "confidence": role_confidence("review", info.get("signals") or {},
                                              "derived") if info.get("signals") else 0.5,
                "evidence": [{"type": "schema",
                              "ref": f"{s['name']} and {count['name']} share base "
                                     f"table {ref} and time dimension "
                                     f"{s.get('time_dimension')}"}],
                "time_dimension": s.get("time_dimension"),
                **({"time_dimension_type": s["time_dimension_type"]}
                   if s.get("time_dimension_type") else {}),
                "grains": s.get("grains") or ["day", "week", "month", "quarter", "year"],
                "dimensions_allowed": sorted(set(s.get("dimensions_allowed") or [])
                                             & set(count.get("dimensions_allowed") or [])),
                "suggested_filters": [],
                "table_role": "fact", "table_role_reason": info.get("role_reason"),
                "format": "money",
                "status": "draft", "version": 0, "produced_by": state["producer"]})
    if out:
        state["log"].append(f"derived: {len(out)} ratio proposal(s) in review "
                            "tier (inert until both parents are certified)")
    return out

# ---- step 4: optional LLM enrichment (names/labels/synonyms only — never formulas) ----
ENRICH_SCHEMA = '{"metrics": [{"name": str, "label": str, "synonyms": [str], "description": str}]}'
def enrich_with_llm(state, client):
    if client is None:
        state["log"].append("enrich: no LLM configured — deterministic drafts kept")
        return state
    try:
        prompt_path = pathlib.Path(__file__).resolve().parents[2] / "prompts" / "metric_draft" / "v1.md"
        template = prompt_path.read_text()
        payload = json.dumps([{"name": m["name"], "expr": m["measure"]["expr"], "agg": m["measure"]["agg"]} for m in state["metrics"]])
        result = client.complete_json(template.replace("{{METRICS}}", payload), ENRICH_SCHEMA)
        by_name = {m["name"]: m for m in result.get("metrics", [])}
        applied = 0
        for m in state["metrics"]:
            e = by_name.get(m["name"])
            if e:
                m["label"] = e.get("label", m["label"]); m["synonyms"] = e.get("synonyms", [])
                m["description"] = e.get("description", m["description"]); applied += 1
                m["evidence"].append({"type": "llm_enrichment", "ref": f"{client.provider}:{client.model} prompt {PROMPT_VERSION}"})
        state["log"].append(f"enrich: LLM relabeled {applied} metrics ({client.provider}:{client.model})")
    except Exception as ex:
        state["log"].append(f"enrich: LLM failed ({type(ex).__name__}) — deterministic drafts kept")
    return state

# ---- step 5: write draft pack + review queue ----
def write_draft_pack(state, out_dir):
    out = pathlib.Path(out_dir)
    for sub in ("entities", "metrics", "joins"): (out / sub).mkdir(parents=True, exist_ok=True)
    for e in state["entities"]:
        (out / "entities" / f"{e['name']}.yml").write_text(yaml.safe_dump(e, sort_keys=False))
    for m in state["metrics"]:
        (out / "metrics" / f"{m['name']}.yml").write_text(yaml.safe_dump(m, sort_keys=False))
    (out / "joins" / "joins.yml").write_text(yaml.safe_dump({"joins": state["joins"]}, sort_keys=False))
    # Recommended first (Sprint 10): a pilot's first fifteen minutes should
    # meet the metrics Verity can defend, not the junk it demoted. The old
    # lowest-confidence-first queue was an auditor's ordering. Demoted
    # drafts stay in the queue, collapsed in the UI, never deleted.
    queue = sorted(
        [{"kind": "entity", "name": e["name"], "confidence": e["confidence"],
          "tier": "review", "table_role": e.get("table_role"),
          "tier_reason": e.get("table_role_reason")} for e in state["entities"]] +
        [{"kind": "join", "name": j["name"], "confidence": j["confidence"],
          "tier": "review", "table_role": None,
          "tier_reason": "structural draft — a join is confirmed by a human, never ranked as a metric"}
         for j in state["joins"]] +
        [{"kind": "metric", "name": m["name"], "confidence": m["confidence"],
          "tier": m.get("tier", "review"), "table_role": m.get("table_role"),
          "tier_reason": m.get("tier_reason")} for m in state["metrics"]],
        key=lambda x: (TIER_ORDER.get(x["tier"], 1), -x["confidence"], x["kind"], x["name"]))
    all_conf = [x["confidence"] for x in queue]
    report = {"counts": {"entities": len(state["entities"]), "joins": len(state["joins"]), "metrics": len(state["metrics"])},
              "metric_tiers": {t: sum(1 for m in state["metrics"] if m.get("tier") == t)
                               for t in ("recommended", "review", "probably_not")},
              "table_roles": {r: {"role": i.get("role"), "role_reason": i.get("role_reason")}
                              for r, i in (state.get("table_roles") or {}).items()},
              "avg_confidence": round(sum(all_conf) / len(all_conf), 3) if all_conf else 0,
              "review_queue_recommended_first": queue, "log": state["log"], "producer": state["producer"]}
    (out / "draft_report.json").write_text(json.dumps(report, indent=2))
    return report

def run_draft(graph, out_dir, llm_client=None):
    producer = f"deterministic-draft-model prompt {PROMPT_VERSION}" if llm_client is None else f"{llm_client.provider}:{llm_client.model} prompt {PROMPT_VERSION}"
    state = {"graph": graph, "log": [], "producer": producer}
    for step in (draft_entities, draft_joins, draft_metrics):
        state = step(state)
    state = enrich_with_llm(state, llm_client)
    report = write_draft_pack(state, out_dir)
    state["log"].append(f"wrote draft pack to {out_dir}")
    return report
