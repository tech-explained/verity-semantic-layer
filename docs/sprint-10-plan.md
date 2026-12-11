# Verity — Sprint 10 Plan: a queue worth reviewing (drafted 2026-12-11, awaiting Da's go-ahead)

## Honest evaluation of the proposed scope

Parent proposed "draft quality + PII + derived metrics, in order of pain."
Checked against code and benchmarks, that order is right but the bundle needs
one cut and one reframing:

1. **Draft quality is correctly first** — it is what a pilot user hits at
   minute two, before any question is asked. But the fix is not mostly
   "draft fewer metrics." It is *tier and rank the queue with reasons*,
   because blindly suppressing the biggest junk class (views) would break
   real warehouses, where the dbt mart views ARE the intended source.
2. **PII is small and trust-critical** — a lane, not a sprint.
3. **Derived/ratio can share the sprint only in a narrow form**: ratio of two
   certified metrics on the same base table. Cross-table ratios (revenue on
   payments ÷ rentals on rentals), multi-metric questions, and multi-hop are
   a compiler project of their own and stay out. If the sprint must shrink,
   derived is the lane that drops whole — never half-built.
4. **The pain nobody listed: phrasing refusals.** After the queue, a pilot
   user's second wall is "my reasonable question refused because I didn't
   use the certified label." Sprint 10 takes the cheap deterministic slice
   (drafted synonyms, refusal messages that name the certified vocabulary)
   and explicitly not an LLM planner.

## Evidence: why the junk was junk (actual inventories, not vibes)

### Pagila — 20 junk of 37 (`packages/evals/sprint8_benchmark.py` judgments)
| Cause | Count | Examples |
|---|---|---|
| Metrics drafted on views / unpopulated matview | **13** | count_customer_list, count_film_list, count_nicer_but_slower_film_list, count_actor_info, count_staff_list, count_sales_by_store, count_sales_by_film_category, sum_film_list_length/price, sum_nicer_…_length/price, count+sum_rental_by_category (matview) |
| Reference/geo table counts | 3 | count_address, count_city, count_country |
| Non-additive base-table sums | 3 | sum_customer_active (0/1 flag), sum_film_length, sum_film_rental_duration |
| Junction count | 1 | count_film_category |

65% of Pagila junk is one cause: `draft_metrics` iterates every non-partition
object identically (`draft.py: _tables()`, kind only nudges confidence
0.8→0.6). Note the trap: two view metrics were judged *after_edit*, not junk
(sum_sales_by_store_total_sales, sum_sales_by_film_category_total_sales) —
aggregated sales views are real semantic sources. Suppressing views wholesale
trades junk for blindness.

### theLook — 5 junk of 18 (sprint-9-results)
Sum of sequence numbers, sum of ages, catalogue cost sum, catalogue retail
sum, 10-row reference count (borderline). No views in the dataset, so the
remaining causes show: **ordinal/sequence columns, person-attribute sums,
catalogue (per-row list) prices on dimension tables, tiny reference tables.**

### Messy — 4 junk of 10
3 of 4 are a **pre-aggregated rollup table** (count/sum_daily_order_rollup_*)
— double-counting bait, worse than junk if certified carelessly — plus
`sum_orders_v2_customer_ref` (`*_ref` keys unrecognised; draft.py excludes
`_id` only).

### Code facts that make the queue feel worse than the ratio
- **Confidence is decorative**: every count 0.8 (0.6 views), every sum
  0.75/0.85, distinct 0.7. It ranks nothing within a class.
- **The UI sorts lowest confidence first** (`apps/web/.../page.tsx:98`
  "Review queue — lowest confidence first"). A new user literally meets the
  junk first. That ordering made sense for an auditor; it is backwards for
  a pilot's first fifteen minutes.
- Rate columns are skipped only by name (`RATE_COLS`, `SKIP_SUM`); profile
  evidence already crawled (distinct counts, min/max, row counts, FK graph,
  table kind) is barely used in metric drafting.
- No table-role concept: fact / dimension / reference / junction / rollup /
  list-view / aggregated-view are all "tables with columns."
- PII (`crawl.py _is_pii`): token-aware name heuristic; `latitude/longitude`
  are in draft.py's SKIP_SUM but NOT in PII tokens; `session_id` is actively
  *exempted* by `_NON_PII_SUFFIXES` containing "id"; bare `name` deliberately
  not PII; free text (`notes`, `comment`, `description` on people tables)
  unflagged; IP caught on theLook only if named so.

## Theme: the queue shows its work

Same product rule as answers: every draft carries *why it was proposed, how
strong the evidence is, and — if demoted — why Verity thinks it's probably
not a metric*. Nothing is silently dropped; demoted drafts stay one click
away, because the drafter will sometimes be wrong and the human is the
certifier.

## Scope — in

### 1. Table-role classification + tiered queue (the sprint)
Deterministic, evidence-carrying role per object, from signals already
crawled: kind (table/view/matview), row count, FK in/out degree, PK shape,
column mix (measures vs attributes), name hints (list/rollup/daily/agg/
summary/dim/fact/fct/stg — hints, never sole evidence), time column presence,
unpopulated (0 rows), junction shape (two FKs, ~no attributes), reference
shape (tiny, no measures, pointed at by FKs), rollup shape (time grain +
pre-summed measure names + far fewer rows than a sibling fact).
- **Three tiers**: `recommended` (fact counts/sums, actor distincts,
  aggregated-view measures with evidence), `review` (dimension counts,
  ambiguous), `probably_not` (list-view duplicates, junction/reference
  counts, rollup metrics with a double-count warning, unpopulated,
  non-additive sums) — each demotion with a human-readable reason string in
  the YAML and UI. Collapsed section in UI, never deleted, certifiable if
  the human insists (with the warning shown at certify time).
- **Non-additive detection beyond name lists**: flags (distinct ≤2 numeric,
  min/max 0/1), sequence/ordinal (name + near-unique monotonic-ish distinct
  ≈ rows), keys (`_ref`, `_key`, `_uuid`, `_guid`, `_code` numeric,
  candidate keys), person attributes (age on a people table — avg may be
  *proposed* in review tier, sum demoted), catalogue prices (money column
  on a dimension-role table → review tier as avg, sum demoted), durations/
  lengths (avg in review, sum demoted). Avg drafts are new — the compiler
  already supports avg; the drafter never proposed one.
- **Real confidence**: scored from role + evidence, used for ordering
  *within* tiers; UI defaults recommended-first. Confidence must be
  falsifiable: benchmark reports junk rate per tier.
- **Duplicate/derivation hints**: a list view whose columns ⊂ base table +
  joins is demoted *as a duplicate of X*, named. Cheap version only
  (name/column overlap); no view-definition SQL parsing this sprint.
- Bulk actions in UI: reject a tier/section, certify stays one-by-one
  (governance is the product; bulk-certify is out on principle).

### 2. PII expansion (small lane, hard gate)
- Geo: latitude/longitude/lat/lng/lon/coordinate/geo point — precise geo is
  PII; city/state/country/region stay dimensions.
- Session/device/visitor/cookie/fingerprint/advertising ids: flagged
  *despite* the `_id` exemption (phrase list checked before suffix guards,
  as tax_id already is). Ordinary FK ids stay non-PII.
- IP address variants (ip, ip_address, remote_addr), user_agent (review:
  fingerprinting), free-text on people-shaped tables (notes/comment/bio/
  message where the table also has person PII → suspected, counts-only).
- Bare `name`: keep non-PII globally, but flag when the table is
  people-shaped (has email/phone/dob PII) — customer_list.name is a person,
  category.name is not. Table context, not column name alone.
- Every flag carries its reason; human override at edit time (recorded,
  audited) — false positives must be fixable without code.
- Still name+context heuristics, still not content scanning. Known-gaps
  keeps saying so.

### 3. Derived metrics, narrow v1 (droppable lane)
- Ratio of two **certified** metrics only: same base table, same time
  dimension, dimensions = intersection of allowed, filters may differ
  (conditional aggregation: conversion = completed ÷ all). `SAFE_DIVIDE`
  on BigQuery, `NULLIF` guard on Postgres/SQLite. Zero denominator = null
  with the reason shown, never 0, never an exception page.
- Definition references metric name+version; lineage shows both parents and
  their SQL fragments; if a parent is re-certified at a new version the
  derived metric is flagged stale and refuses until re-confirmed (no silent
  drift — this is the governance story, not a nicety).
- Fan-out: dimension joins obey the stricter parent's rules; a join either
  parent blocks, blocks the ratio.
- Drafting: Verity may *propose* obvious pairs (revenue÷orders = average
  order value shape, filtered-count÷count) in review tier — never certifies,
  and proposed ratios count in the draft-quality denominator honestly.
- Explicitly not: cross-table ratios, derived-of-derived, arithmetic
  expressions, multi-metric questions, question-time "X per Y" invention.

### 4. Phrasing, deterministic slice
- Drafted synonyms from structure (count_rental → "rentals", "how many
  rentals"; sum_payment_amount keeps human naming primary).
- Refusal messages name the nearest certified vocabulary ("no certified
  metric matches 'sales'; certified: Rental Revenue, …") — a refusal that
  teaches. Exact-phrase matching from the Sprint 9 fix stays; no fuzzy
  guessing back in through the side door.
- Re-benchmark the Sprint 9 wrong-answer miss case shape in regression
  (it was fixed, never re-run live; Sprint 10's holdout includes a
  same-named-dimension trap by design).

## LLM label enrichment — recommendation: OUT this sprint
Code already exists (`pipelines/llm.py`, `enrich_with_llm`: labels/synonyms/
descriptions only, sends metric name+expr+agg, OpenAI/Anthropic keys).
Against now: (a) labels are not the measured pain — junk and ranking are;
(b) Da's Gemini Pro is a consumer plan with no API, and wiring a consumer
web session into a product pipeline is a hack we won't ship; a real Gemini
lane means an API key decision; (c) privacy: schema metadata (table/column
names) is exactly what we told Da never to export from an employer warehouse
— for pilot users it needs explicit opt-in, a shown payload preview, and
per-workspace consent, which is a design lane, not a flag. Revisit Sprint 11+
as opt-in enrichment with payload preview, after deterministic synonyms set
the baseline it must beat.

## Explicitly out
Cross-table/multi-hop/multi-metric, question filters ("revenue for web
orders"), LLM planner, view-SQL parsing, Snowflake, SSO/RLS, drift
detection/re-crawl, bulk certify, content-scanning PII, hosted BigQuery
extension (separate Da yes + service account).

## Benchmark honesty: Pagila/theLook are now training-visible
We have seen their junk lists and this plan is written from them. Re-running
them proves the fixes work *on the cases that inspired them* — regression,
not evidence. So:
- **Holdout schema, pre-registered before crawl**: a view-rich Postgres
  schema Verity has never drafted (AdventureWorks PG port is the right shape
  — many views, reference tables, junctions; needs Da's external-SQL
  approval for the disposable cluster, same protocol as Pagila; fallback
  Chinook if licensing/source check fails). Pre-registration freezes: the
  judging rule, tier definitions, question set incl. a same-named-dimension
  trap and a derived-ratio case, and the gates below — before anyone sees
  its draft queue.
- Pagila + theLook + messy re-runs reported as **regression with known
  answers**, labelled that way in results.
- Judge still built the drafter; say so. Da's own queue verdict (G5) is the
  only independent judgment and the plan treats it as such.

## Gates (numbers, pre-registered)
- **G1 Queue quality (holdout)**: junk ≤15% of `recommended` tier; ≥80% of
  all junk lands in `probably_not`; **recall: zero as-is/after-edit metrics
  demoted to probably_not without a stated reason a human can override**
  (demotions of real metrics counted and named — a clean queue that hid the
  revenue metric is a FAIL). Regression schemas: Pagila recommended-tier
  junk ≤2, theLook ≤1, messy rollup demoted with double-count warning.
- **G2 PII**: holdout + theLook PII checklist pre-registered by column;
  latitude/longitude/session_id class caught; bare-name-on-people-table
  caught, category name not flagged; false positives listed, override path
  tested. Counts-only invariant unchanged.
- **G3 Derived (if lane runs)**: ratio exact vs independent SQL on holdout +
  one BigQuery SAFE_DIVIDE case inside caps; zero-denominator null shown;
  stale-parent refusal proven; uncertified/cross-table ratio refused.
- **G4 Regression**: demo 50/50 + 35/35, Sprint 8/9 question sets unchanged
  in outcome (Sprint 9 miss shape now refuses/clarifies — reported as the
  fix verifying, not a rescored benchmark), trial locks, de-demo grep, CI.
- **G5 Human**: Da reviews a fresh queue in the UI and answers the question
  Sprint 8 asked — head start or junk-sorting? — plus certifies one ratio if
  G3 ran. Hosted Pagila trial can carry the new queue without new hosting
  decisions; BigQuery UI trial still separate.

## Risks
- **Role classification overfit**: name hints tuned on three schemas.
  Mitigation: hints never sole evidence; holdout gate is the claim.
- **Demoting the mart**: a real pilot's dbt views demoted as "list views"
  kills trust faster than junk. Mitigation: aggregated-view evidence,
  reasons shown, one-click restore, recall gate above.
- **Derived scope creep**: cross-table requests will arrive immediately.
  The refusal must name the limit plainly.
- **Avg drafts inflate the queue** if proposed promiscuously — review tier
  only, counted in denominator.
- AdventureWorks source/licensing/external-SQL approval may fail; fallback
  named in pre-registration, not improvised mid-sprint.

## Da-only decisions
1. Derived narrow v1 in, or drop it and make Sprint 10 purely queue+PII?
2. Holdout: approve AdventureWorks PG into the disposable local cluster
   (same construct-check protocol as Pagila), or pick the fallback?
3. Bulk-reject yes / bulk-certify no — confirm that governance line.
4. G5: fresh hosted Pagila queue for your trial, or wait and trial the
   holdout queue instead?

## Sequence
Pre-register holdout + gates → role classification/tiering/confidence →
PII lane → UI tiers/bulk-reject/reasons → derived v1 (if in) → phrasing
slice → regression schemas → holdout run → results with per-tier junk rates
→ single-commit push + CI. Human trial after, on Da's schedule.
