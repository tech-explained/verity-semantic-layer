# Verity — Sprint 8 Plan (drafted 2026-12-10, approved by Da same day, built; results in docs/benchmarks/sprint-8-results.md)

## Theme: a stranger's warehouse, a human in a browser

Sprints 0–7 proved the governance core on a demo pack we designed. A code
re-read on 2026-12-10 found the demo is still hiding inside the generic path:

1. **Planner is demo-shaped** (`packages/query/plan.py`)
   - Dimensions are hard-coded strings: `customer.region`, `customer.segment`,
     `product.category`, `month`. A real warehouse can group by nothing else.
   - `anchor=datetime.date(2025, 11, 27)` — "last month" is computed against
     the demo data's last date, for every workspace.
   - Clarify rules hard-code demo metrics ("profit → gross_margin?",
     "sales → net_revenue or gross_revenue?").
   - `semantic.py` PHRASES/REFUSE_RULES hard-code demo metrics and assume a
     customer table exists.
2. **A human cannot pilot it.** Workspaces have certify/reject endpoints but
   **no edit endpoint** — fixing a label, synonym, or status filter means
   hand-editing YAML on disk. The web UI (91 lines total) only talks to the
   demo pack. Drafts themselves say "certifier must add business filters
   before this means anything" — and then give the certifier no way to do it.
3. **Drafts are thinner than the profile data allows.** `dimensions_allowed`
   is always `[]`; time dimension is only detected if a column ends in `_at`;
   status/enum columns, soft-delete flags, and low-cardinality dimensions are
   profiled (distinct counts exist) and then ignored. No filter is ever
   *proposed*, even as an unconfirmed suggestion.
4. **Crawl is not warehouse-safe.** Postgres: `public` schema only, no views,
   exact `count(*)` + `count(distinct)` full scans on every column of every
   table, no statement timeout on crawl/profile, N+1 information_schema
   queries. SQLite identifiers are interpolated unquoted. Fine on 5 demo
   tables; a data lead would kill it on a real warehouse.

## Scope — in

### 1. Pack-driven planner (de-demo the query path)
- Dimensions resolved from the certified pack: entity attributes +
  `dimensions_allowed`, matched by name/label/synonyms. Month/quarter/year
  grains from the metric's `time_dimension`.
- Time anchor per workspace: max(time_dimension) observed at crawl/ask time,
  falling back to today — never a constant.
- Ambiguity is structural, not scripted: a phrase matching 2+ certified
  metrics → clarify, naming the actual candidates. Forecast/prediction
  refusal stays (it is product scope, not demo data); PII refusal derives
  from profiled PII-suspected columns, not the words "email"/"address".
- Demo PHRASES move into the demo pack's YAML synonyms where they belong.
  The 50-case golden set must stay green *through the generic path*.

### 2. Drafts that propose, never decide
- Enum detection (distinct ≤ 20, non-PII): propose status filters as
  **unconfirmed suggestions with the observed values** (e.g.
  `payments.status IN ('succeeded')` — values shown, human picks).
- Soft-delete detection (`deleted_at`, `is_deleted`, …) proposed the same way.
- Time dimension by column *type* (date/timestamp) + name ranking, not `_at`.
- `dimensions_allowed` populated from low-cardinality non-PII attributes on
  the metric's entity and one-hop FK entities.
- Nothing auto-certifies. A suggestion the human ignores must not change SQL.

### 3. Workspace edit API + real UI
- `PATCH /v1/workspaces/{wid}/objects/{kind}/{name}` — label, description,
  synonyms, filters (structured, validated against profiled columns/values),
  time dimension, dimensions. Free-form SQL filters are rejected.
- **Preview before certify:** compiled SQL + live result on the warehouse,
  read-only, timed out. Certifying blind is the failure mode this product
  exists to prevent.
- UI flow, no curl, no YAML: connect (with read-only-role warning) → review
  queue lowest-confidence first → edit + preview → certify/reject → ask, with
  SQL + definitions + lineage on every answer and refusals shown as refusals.

### 4. Warehouse-safe crawl
- Schema selection (allowlist, default non-system), views included and
  marked, approximate row counts (`pg_class.reltuples`) with exact counts
  only under a size cap, profiling caps + statement timeout + read-only
  transaction, batched information_schema queries, quoted identifiers in
  both dialects.
- DSN never returned by any endpoint (already masked — keep it tested);
  workspace credential file written 0600.

### 5. Unseen-warehouse benchmark (the gate, not an afterthought)
- **Pagila** (Postgres, FK-rich, a schema we did not design) as primary, plus
  a deliberately messy fixture: no FKs, status enums, soft deletes, multiple
  schemas, a view, PII columns.
- Questions pre-registered before tuning: answerable / must-refuse /
  must-clarify, with expected values computed by independent SQL.
- Report draft quality honestly: how many drafted metrics were certifiable
  as-is, certifiable after edit, or junk. That ratio IS the product metric.

## Scope — explicitly out (Sprint 9+ candidates)
Derived/ratio metrics in the generic compiler, multi-metric and multi-hop
questions, live BigQuery, Snowflake, SSO/multi-tenancy/RLS, MCP server, BI
embedding, LLM planner. Each is real; none matters if a human cannot get a
first trusted answer out of an unseen warehouse.

## Gates (all measured, none vibes)
- **G1 De-demo:** zero demo identifiers (`net_revenue`, `customer.region`,
  `2025-11-27`, …) in `packages/query/` outside tests, by grep in CI.
- **G2 Regression:** demo golden set 50/50 classification, 35/35 execution,
  through the pack-driven path.
- **G3 Unseen:** on Pagila, pre-registered set — every answerable question
  exact vs independent SQL, every must-refuse refused, every must-clarify
  clarified. No question edited after seeing results; misses reported.
- **G4 Human:** connect → first certified, previewed answer entirely in the
  browser, no curl/YAML, timed; target < 15 minutes for a first metric.
- **G5 Safety:** crawl against the messy fixture respects schema allowlist,
  timeouts, and caps; write-capable role warned; PII samples never returned;
  uncertified objects unaskable at every step (existing invariant, re-tested
  on workspaces).

## Sequence
1 (planner) → 2 (draft proposals) → 4 (crawl safety) → 3 (edit API, then UI)
→ 5 (benchmark last, questions written before step 1 starts tuning anything).
Single-commit push via Git Data API per the Nov 30 CI lesson; CI green before
calling it shipped; known-gaps.md and pilot-runbook.md updated to match
reality, including whatever the benchmark embarrasses us with.

## Open decision for Da
Real warehouse access beats Pagila if one exists that Verity may legally
read (not Schwab production — OBA/IP and data policy make that a hard no
without written clearance). Pagila + messy fixture is the no-waiting default.
