"""Table-role classification + non-additive column detection (Sprint 10).

Deterministic, evidence-carrying, and deliberately boring: every role is
decided from signals the crawl already recorded (kind, row count, FK graph,
PK shape, column mix, profile distinct/min/max, time columns) with name
hints allowed only as *corroboration* — a hint is never the sole evidence
for a role, because `daily_sales` might be a fact and `customer_list`
might be the only customer table a pilot has. Each classification carries
the human-readable reason and the signals behind it, so the review queue
can show its work and a human can override a wrong call by certifying
anyway (demoted drafts are collapsed, never deleted).

Roles: fact | dimension | reference | junction | rollup | list_view |
aggregated_view | unpopulated | staging | view (a view whose shape did not
earn a stronger claim) | table (same honesty for tables).

The trap this module exists to avoid: suppressing views wholesale. A dbt
mart view (time column, keys, measures, many rows) classifies as a fact;
an aggregated sales view keeps its measures recommended; only the
denormalised list view that duplicates a base table is demoted, and it is
demoted *as a duplicate of a named table* when the evidence names one.
"""
import re

TIER_ORDER = {"recommended": 0, "review": 1, "probably_not": 2}
# Roles whose metrics are demoted as a class (each draft still carries its
# own reason; aggregated_view is NOT here — its measures are real).
DEMOTED_ROLES = {"list_view", "junction", "reference", "rollup",
                 "unpopulated", "staging"}

_AUDIT_TIME = ("last_update", "updated", "modified", "deleted", "archived",
               "loaded", "ingested", "_etl", "dw_create", "dw_update")
_KEY_SUFFIXES = ("_id", "_ref", "_key", "_uuid", "_guid", "_code", "_fk")
_MONEY = ("amount", "amt", "cost", "price", "sales", "revenue", "total",
          "balance", "fee", "gross", "net", "charge", "payment", "value",
          "spend", "income", "profit", "margin", "tax", "discount", "salary")
_QUANTITY = ("quantity", "qty", "units", "count", "volume", "weight_kg",
             "items", "num_of", "number_of")
_AGG_PREFIX = ("total_", "sum_", "avg_", "average_", "count_", "num_",
               "gross_", "net_")
_AGG_SUFFIX = ("_total", "_sum", "_avg", "_count", "_revenue", "_sales",
               "_amount", "_qty", "_quantity")
_LIST_HINTS = {"list", "info", "detail", "details", "directory", "roster"}
_ROLLUP_HINTS = {"rollup", "agg", "aggregate", "aggregated", "summary",
                 "daily", "weekly", "monthly", "quarterly", "yearly",
                 "snapshot", "cube"}
_STAGING_HINTS = {"stg", "staging", "raw", "tmp", "temp", "landing", "bronze"}
_FACT_HINTS = {"fact", "fct", "event", "events", "transaction", "transactions"}
_DIM_HINTS = {"dim", "dimension", "lookup", "master"}


def tokens(name):
    return [t for t in re.split(r"[^a-z0-9]+", str(name).lower()) if t]


def _prof(c):
    return c.get("profile") or {}


def _type(c):
    return (c.get("type") or "").lower()


def is_numeric(c):
    return any(k in _type(c) for k in ("int", "numeric", "decimal", "real",
                                       "float", "double", "money"))


def is_time(c):
    return any(k in _type(c) for k in ("timestamp", "datetime", "date")) or \
        c["name"].endswith(("_at", "_date", "_on"))


def is_event_time(c):
    return is_time(c) and not any(k in c["name"].lower() for k in _AUDIT_TIME)


def is_key_like(c):
    n = c["name"].lower()
    return bool(c.get("primary_key") or c.get("foreign_key")
                or c.get("candidate_key") or n in ("id", "sid", "fid", "uuid", "guid")
                or n.endswith(_KEY_SUFFIXES))


def _pii(c):
    return bool(_prof(c).get("pii_suspected"))


def people_shaped(table):
    """Person PII on the table (email/phone/dob/person-name class), from the
    crawl's flags. Geo/session flags alone do not make a table people."""
    person = {"email", "phone", "dob", "ssn", "passport", "birth", "username",
              "surname", "firstname", "lastname", "fullname"}
    hits = 0
    for c in table["columns"]:
        if not _pii(c):
            continue
        toks = set(tokens(c["name"]))
        if toks & person or ({"first", "last", "full", "given", "family"} & toks
                             and "name" in toks):
            hits += 1
    return hits >= 1


def _singular(table):
    if table.endswith("ies"):
        return table[:-3] + "y"
    if table.endswith(("ches", "shes", "xes", "ses", "zes")):
        return table[:-2]
    if table.endswith("s") and not table.endswith("ss"):
        return table[:-1]
    return table


def _agg_named(name):
    n = name.lower()
    return n.startswith(_AGG_PREFIX) or n.endswith(_AGG_SUFFIX)


def _signals(t, fk_in, key_in):
    cols = [c for c in t["columns"] if not (c.get("nested") or c.get("repeated"))]
    rows = t.get("row_count")
    pk = [c["name"] for c in cols if c.get("primary_key")]
    fks = [c["name"] for c in cols if c.get("foreign_key")]
    keys = [c["name"] for c in cols if is_key_like(c)]
    # Key columns that point elsewhere: declared FKs, plus FK-shaped names
    # that are not this table's own identity (the FK-less warehouse case).
    own = {_singular(t["name"]) + "_id", t["name"] + "_id", "id"}
    out_keys = [c["name"] for c in cols
                if c.get("foreign_key")
                or (is_key_like(c) and not c.get("primary_key")
                    and c["name"].lower() not in own
                    and not c.get("candidate_key"))]
    numeric = [c for c in cols if is_numeric(c) and not is_key_like(c) and not _pii(c)]
    measures = [c["name"] for c in numeric
                if non_additive(c, t, rows) is None
                or non_additive(c, t, rows)[0] in ("catalogue_price", "duration", "rate")]
    strong = [c["name"] for c in numeric
              if any(k in c["name"].lower() for k in _MONEY + _QUANTITY)]
    event_times = [c["name"] for c in cols if is_event_time(c)]
    audit_only = bool([c for c in cols if is_time(c)]) and not event_times
    attrs = [c["name"] for c in cols
             if not is_key_like(c) and not is_time(c) and not is_numeric(c)]
    return {
        "kind": t.get("kind", "table"), "rows": rows, "columns": len(cols),
        "primary_key": pk, "foreign_keys_out": fks, "foreign_keys_in": fk_in,
        "key_like_in": key_in, "key_columns": keys, "outgoing_keys": out_keys,
        "numeric_columns": [c["name"] for c in numeric], "measures": measures,
        "strong_measures": strong, "event_time_columns": event_times,
        "audit_time_only": audit_only, "attribute_columns": attrs,
        "pii_columns": [c["name"] for c in cols if _pii(c)],
        "people_shaped": people_shaped(t),
        "candidate_key": any(c.get("candidate_key") for c in cols),
        "name_hints": sorted(set(tokens(t["name"])) & (
            _LIST_HINTS | _ROLLUP_HINTS | _STAGING_HINTS | _FACT_HINTS | _DIM_HINTS)),
    }


def _duplicate_candidate(t, sig, tables):
    """Cheap duplicate/derivation hint: column overlap + row-count match +
    name-token overlap against base tables. No view-SQL parsing (out of
    scope by plan); the hint names its evidence so a human can judge it."""
    cols = {c["name"].lower() for c in t["columns"]}
    best = None
    for u in tables:
        if u is t or u.get("kind", "table") != "table":
            continue
        ucols = {c["name"].lower() for c in u["columns"]}
        overlap = len(cols & ucols) / len(cols) if cols else 0.0
        rows, urows = sig["rows"], u.get("row_count")
        row_match = bool(rows and urows and abs(rows - urows) <= max(2, 0.05 * urows))
        name_match = _singular(u["name"]) in tokens(t["name"]) or \
            u["name"] in tokens(t["name"])
        score = overlap + (0.35 if row_match else 0) + (0.25 if name_match else 0)
        if best is None or score > best["score"]:
            best = {"table": u.get("qualified_name") or u["name"], "score": round(score, 3),
                    "column_overlap": round(overlap, 3),
                    "shared_columns": sorted(cols & ucols),
                    "row_count_match": row_match, "name_match": name_match,
                    "base_rows": urows}
    return best


def classify_tables(tables):
    """{qualified_name: {role, role_reason, signals, duplicate_of, ...}} for
    every non-partition object. FK-in degree is computed over the whole
    graph first — a table many facts point at is dimension-shaped evidence
    no single table carries alone."""
    tables = [t for t in tables if not t.get("is_partition")]
    ref = lambda t: t.get("qualified_name") or t["name"]
    fk_in = {ref(t): 0 for t in tables}
    for t in tables:
        for c in t["columns"]:
            target = (c.get("foreign_key") or {}).get("table")
            if target in fk_in and target != ref(t):
                fk_in[target] += 1
    # FK-less warehouses: <x>_id columns elsewhere pointing at this table
    # by naming convention count as weaker incoming evidence.
    key_in = {ref(t): 0 for t in tables}
    for t in tables:
        for u in tables:
            if u is t:
                continue
            for c in u["columns"]:
                if c["name"].lower() == _singular(t["name"]) + "_id" \
                        and not c.get("foreign_key"):
                    key_in[ref(t)] += 1
    return {ref(t): _classify(t, tables, fk_in[ref(t)], key_in[ref(t)])
            for t in tables}


def _classify(t, tables, fk_in, key_in):
    sig = _signals(t, fk_in, key_in)
    name, kind, rows = t["name"], sig["kind"], sig["rows"]
    toks = set(tokens(name))
    dup = _duplicate_candidate(t, sig, tables) if kind != "table" else None

    def done(role, reason):
        out = {"role": role, "role_reason": reason, "signals": sig}
        if dup and role in ("list_view", "rollup", "aggregated_view"):
            out["duplicate_hint"] = dup
            if role == "list_view" and dup["score"] >= 0.5:
                out["duplicate_of"] = dup["table"]
        return out

    # --- unpopulated: 0 rows, or a materialized view the crawl could not
    # count because it has never been populated. Row count *unknown* alone
    # is not unpopulated (capped/skipped profiling looks the same).
    skipped = " ".join(str(_prof(c).get("profile_skipped") or "") for c in t["columns"])
    if rows == 0:
        return done("unpopulated", f"{name} holds 0 rows — a metric on it "
                                   "answers nothing until it is loaded")
    if kind == "materialized_view" and rows is None and "populat" in skipped:
        return done("unpopulated", f"{name} is an unpopulated materialized view "
                                   "(the crawl could not count it) — refresh it "
                                   "before certifying anything on it")

    pk, fks, keys = sig["primary_key"], sig["foreign_keys_out"], sig["key_columns"]
    measures, strong = sig["measures"], sig["strong_measures"]
    times, attrs = sig["event_time_columns"], sig["attribute_columns"]
    outgoing = sig["outgoing_keys"]
    agg_cols = [c["name"] for c in t["columns"]
                if is_numeric(c) and not is_key_like(c) and not _pii(c)
                and _agg_named(c["name"])]
    non_key = [c["name"] for c in t["columns"]
               if not is_key_like(c) and not (is_time(c) and not is_event_time(c))]

    # --- junction: identity IS the pair of foreign keys (composite PK of
    # FKs), or FK-less equivalent — two-plus keys, almost nothing else, no
    # measure, no event time. A surrogate PK plus two FKs (inventory) is
    # an entity, not a junction; that distinction is structural.
    if kind == "table" and not measures and not times:
        composite_fk_pk = len(pk) >= 2 and set(pk) <= set(fks)
        keyless_junction = (not pk and len(outgoing) >= 2 and len(non_key) <= 1
                            and not sig["candidate_key"])
        if composite_fk_pk or keyless_junction:
            return done("junction",
                        f"{name} is a junction: its identity is the keys "
                        f"({', '.join(pk or outgoing)}) with "
                        f"{len(non_key)} other column(s) and no measure — "
                        "it records that two things are related, not a quantity")

    # --- staging: hint AND structure (no one points at it, no declared
    # identity). A hint alone never demotes a table people join to.
    if toks & _STAGING_HINTS and not fk_in and not key_in and not pk:
        return done("staging",
                    f"{name} looks like a staging/raw table (name hint "
                    f"{sorted(toks & _STAGING_HINTS)}, no primary key, nothing "
                    "joins to it) — metrics belong on the modelled table "
                    "downstream of it")

    # --- rollup: grouped time grain. Structural core: an event-time
    # column, numeric measures, and NO row identity (no PK, no key
    # columns) — rows are groups, not things. Corroborated by a rollup
    # name hint, a *_by_* shape, or far fewer rows than a sibling table
    # sharing its time column. This is the double-counting bait: summing
    # a pre-summed column next to the fact it came from counts twice.
    if times and measures and not pk and not keys and not sig["candidate_key"]:
        siblings = [u for u in tables if u is not t and u.get("kind", "table") == "table"
                    and times[0] in {c["name"] for c in u["columns"]}
                    and u.get("row_count") and rows and rows < u["row_count"]]
        hint = bool(toks & _ROLLUP_HINTS) or "_by_" in name
        if hint or siblings or agg_cols:
            src = (f"; {rows} rows against {siblings[0]['row_count']} in "
                   f"{siblings[0].get('qualified_name') or siblings[0]['name']}, "
                   f"which shares its time column {times[0]}" if siblings else "")
            return done("rollup",
                        f"{name} is a pre-aggregated rollup: time grain "
                        f"({', '.join(times)}), pre-summed measures "
                        f"({', '.join(measures)}), and no row identity{src}. "
                        "DOUBLE-COUNT WARNING: certifying its sums alongside "
                        "the fact table they were rolled up from counts the "
                        "same rows twice")

    # --- aggregated view: pre-summed measure columns grouped by a few
    # attributes, no row identity. Its measures are real semantic sources
    # (a sales-by-store view IS where some warehouses keep revenue); only
    # counting its groups is junk. Checked before list views so a mart is
    # never demoted for having a friendly name.
    if kind != "table" and agg_cols and not pk and sig["columns"] <= 10 \
            and ("_by_" in name or not keys or len(keys) <= 1):
        return done("aggregated_view",
                    f"{name} is an aggregated {kind}: pre-summed measures "
                    f"({', '.join(agg_cols)}) grouped by "
                    f"{', '.join(a for a in attrs) or 'its dimensions'}, no row "
                    "identity — the measures are certifiable, the group "
                    "count is not a business metric")

    # --- fact: events/transactions. Event time plus outgoing keys or
    # measures, or a key-heavy measure table with no time (line items).
    # People-shaped tables are excluded first: a customer table has a
    # signup date and foreign keys and is still a dimension. Views can be
    # facts — a dbt mart view is the intended source, not junk.
    fact_hint = bool(toks & _FACT_HINTS)
    if not sig["people_shaped"]:
        if times and (outgoing or measures) and (pk or keys or sig["candidate_key"]
                                                  or fact_hint):
            return done("fact",
                        f"{name} is fact-shaped: event time "
                        f"({', '.join(times)}), "
                        f"{len(outgoing)} outgoing key(s)"
                        + (f", measures ({', '.join(measures)})" if measures else "")
                        + (f", {rows} rows" if rows is not None else "")
                        + (f" — a {kind}, and the shape says it is the modelled "
                           "source, not a copy" if kind != "table" else ""))
        if measures and len(outgoing) >= 1 and (pk or sig["candidate_key"]) \
                and (len(outgoing) >= 2 or strong) and len(attrs) <= 1:
            return done("fact",
                        f"{name} is fact-shaped without its own time column: "
                        f"measures ({', '.join(measures)}) at the grain of "
                        f"{', '.join(outgoing)} (line-item shape)")

    # --- list view: a denormalised copy. Needs at least two of: list/info
    # name hint, real column overlap with a base table, row count matching
    # a base table, name built from a base table's name. No aggregated
    # measure survived the checks above, and it has no PK of its own.
    if kind != "table" and not pk and dup:
        evidence = []
        if toks & _LIST_HINTS:
            evidence.append(f"name hint {sorted(toks & _LIST_HINTS)}")
        if dup["column_overlap"] >= 0.3:
            evidence.append(f"{dup['column_overlap']:.0%} of its columns are "
                            f"{dup['table']}'s ({', '.join(dup['shared_columns'][:5])})")
        if dup["row_count_match"]:
            evidence.append(f"{rows} rows, matching {dup['table']} "
                            f"({dup['base_rows']})")
        if dup["name_match"]:
            evidence.append(f"named from {dup['table']}")
        if len(evidence) >= 2 and not agg_cols:
            return done("list_view",
                        f"{name} is a denormalised list {kind}, probably a "
                        f"duplicate of {dup['table']}: " + "; ".join(evidence)
                        + ". Metrics belong on the base table, where filters "
                          "and joins mean something")

    # --- reference: small, measure-less, few attributes, pointed at (or
    # FK-shaped incoming keys) — the lookup a dimension joins to. People
    # tables and anything with an event time or a measure are dimensions,
    # however small. The row cap is generous because a city lookup is a
    # lookup at 600 rows too; shape does the work, size only vetoes.
    if (kind == "table" and not measures and not times and not sig["people_shaped"]
            and 1 <= len(attrs) <= 3 and (fk_in or key_in)
            and rows is not None and rows <= 5000 and len(non_key) <= 4):
        return done("reference",
                    f"{name} is a reference/lookup table: {rows} rows, "
                    f"{len(attrs)} attribute(s), no measure, no event time, "
                    f"{fk_in + key_in} table(s) point at it — counting lookups "
                    "is rarely a business metric")

    # --- dimension: an identity plus attributes. People, products,
    # places, accounts — counted in review, grouped by everywhere.
    if pk or sig["candidate_key"] or (keys and attrs) or sig["people_shaped"] \
            or (toks & _DIM_HINTS and attrs):
        why = ("people-shaped (person PII present)" if sig["people_shaped"]
               else f"identity ({', '.join(pk or keys[:2])}) plus "
                    f"{len(attrs)} attribute(s)")
        return done("dimension",
                    f"{name} is dimension-shaped: {why}"
                    + (f", {fk_in + key_in} table(s) point at it" if fk_in or key_in else "")
                    + (f", {rows} rows" if rows is not None else ""))

    if kind != "table":
        return done("view",
                    f"{name} is a {kind} whose shape earns no stronger claim "
                    f"({sig['columns']} columns, measures: "
                    f"{', '.join(measures) or 'none'}, keys: "
                    f"{', '.join(keys) or 'none'}) — a human should say what "
                    "it is before certifying metrics on it")
    return done("table",
                f"{name} matches no role shape confidently "
                f"({sig['columns']} columns, measures: {', '.join(measures) or 'none'}, "
                f"keys: {', '.join(keys) or 'none'}, event time: "
                f"{', '.join(times) or 'none'}) — drafted for review, not "
                "recommended on a guess")


# ------------------------------------------------------- non-additive columns
_DURATION = {"duration", "length", "elapsed", "runtime", "minutes", "seconds",
             "hours", "millis", "milliseconds", "latency", "age_days"}
_RATE = ("unit_price", "unit_cost", "price_per", "cost_per", "_rate", "rate_",
         "_pct", "_percent", "_ratio", "_share", "exchange_rate")


def non_additive(c, table, rows=None, role=None):
    """(kind, reason) when SUM(column) is not a quantity, else None.

    Name lists alone were the Sprint 8 failure, so profile evidence does
    real work here: flags are distinct<=2 within 0/1, candidate keys are
    near-unique, and a sequence column is an integer ordinal whether it
    is near-unique (a global sequence) or resets per session/order (low
    distinct, still not additive — distinct ~= rows would miss exactly
    the per-session case). Role matters where it should: money on a
    dimension is a catalogue price, a duration on a fact may honestly
    total, so those two return their kind and let tiering decide.
    """
    n = c["name"].lower()
    toks = set(tokens(n))
    prof = _prof(c)
    distinct, mn, mx = prof.get("distinct_count"), prof.get("min"), prof.get("max")
    rows = rows if rows is not None else table.get("row_count")
    integer = "int" in _type(c)

    if c.get("candidate_key") and not c.get("primary_key"):
        return ("key", f"{c['name']} is a profile candidate key "
                       f"(distinct {distinct} of {rows} rows) — summing "
                       "identifiers is not a quantity")
    if n.endswith(("_ref", "_key", "_uuid", "_guid", "_fk")) or \
            (n.endswith("_code") and is_numeric(c)):
        return ("key", f"{c['name']} is key-shaped ({n.rsplit('_', 1)[-1]} "
                       "suffix) — it identifies rows elsewhere; summing "
                       "identifiers is not a quantity")
    if distinct is not None and distinct <= 2 and mn is not None and mx is not None \
            and 0 <= mn and mx <= 1 and is_numeric(c):
        return ("flag", f"{c['name']} is a 0/1 flag (distinct {distinct}, "
                        f"min {mn}, max {mx}) — certify a filtered count of "
                        "the rows where it is 1, not a sum of the flag")
    if _type(c) in ("boolean", "bool"):
        return ("flag", f"{c['name']} is a boolean — certify a filtered "
                        "count, not a sum of the flag")
    if toks & {"sequence", "seq", "ordinal", "rank", "ranking", "position"} \
            and (integer or is_numeric(c)):
        near = bool(rows and distinct and distinct >= 0.9 * rows)
        return ("sequence",
                f"{c['name']} is a sequence/ordinal "
                + (f"(near-unique: distinct {distinct} of {rows} rows) " if near
                   else f"(distinct {distinct} of {rows} rows — it resets "
                        "per session/order/group) " if distinct is not None else "")
                + "— position is not additive")
    if n in ("row_number", "row_num", "line_number", "line_no", "sort_order",
             "display_order", "seq_no", "seq_num"):
        return ("sequence", f"{c['name']} numbers rows within a group — "
                            "position is not additive")
    if "age" in toks or n.endswith("_years_old") or n == "years_old":
        who = "a person attribute" if people_shaped(table) else "a per-row attribute"
        return ("person_attribute",
                f"{c['name']} is {who} — the sum of ages means nothing; "
                "the average might")
    if toks & {"height", "bmi"} or n.endswith(("_cm", "_inches")):
        return ("person_attribute",
                f"{c['name']} is a per-row measurement — average it, "
                "do not sum it")
    if any(r in n for r in _RATE) or n == "rate":
        return ("rate", f"{c['name']} is a per-row rate/price — summing "
                        "rates across rows is not revenue; the average, or "
                        "rate x quantity modelled by a human, might be")
    if toks & _DURATION or n.endswith(("_minutes", "_seconds", "_hours", "_ms",
                                        "_days", "_duration", "_length")):
        return ("duration",
                f"{c['name']} is a duration/length per row — on a dimension "
                "its sum is catalogue arithmetic; the average is the "
                "honest draft")
    if role == "dimension" and any(k in n for k in _MONEY):
        return ("catalogue_price",
                f"{c['name']} is money on a dimension table — a catalogue "
                "price/cost per row, not money that moved. Summing the "
                "catalogue is not revenue; the average is drafted for review")
    return None


def confidence(tier, sig, agg, column=None, extra=0.0):
    """A score that ranks *within* a tier, from evidence actually present.

    Bands keep the tiers honest (recommended .70-.95, review .45-.69,
    probably_not .05-.44); inside a band, a profiled fact with an event
    time, declared keys and a money measure outranks an unprofiled
    numeric column on a shape we could not name. Sprint 8's decorative
    0.8/0.75/0.7 ranked nothing; this is falsifiable — the benchmark
    reports junk rate per tier and can check the ordering inside it.
    """
    lo, hi = {"recommended": (0.70, 0.95), "review": (0.45, 0.69),
              "probably_not": (0.05, 0.44)}[tier]
    s = 0.0
    s += 0.18 if sig["event_time_columns"] else 0.0
    s += 0.14 if sig["primary_key"] else 0.07 if sig["candidate_key"] else 0.0
    s += min(0.14, 0.05 * len(sig["foreign_keys_out"]))
    s += min(0.08, 0.03 * len(sig["outgoing_keys"]))
    rows = sig["rows"] or 0
    s += 0.12 if rows >= 10000 else 0.09 if rows >= 1000 else 0.05 if rows >= 100 \
        else 0.02 if rows else 0.0
    s += 0.10 if agg in ("sum", "count") else 0.06 if agg == "count_distinct" \
        else 0.03 if agg == "avg" else 0.0
    if column:
        n = column["name"].lower()
        s += 0.12 if any(k in n for k in _MONEY) else 0.08 if any(
            k in n for k in _QUANTITY) else 0.0
        if _prof(column).get("distinct_count") is not None:
            s += 0.06            # profiled, not guessed from the name alone
    if sig["kind"] != "table":
        s -= 0.05                # a view can be the source; it is one step removed
    s += extra
    return round(lo + max(0.0, min(1.0, s)) * (hi - lo), 3)
