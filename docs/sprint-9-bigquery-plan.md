# Verity — Sprint 9 Plan: BigQuery, cost-first (drafted 2026-12-11, awaiting Da's go-ahead)

> **Status 2026-12-11, offline integration:** Da gave the go-ahead; backend,
> UI, pre-registered theLook benchmark + runner, and docs are built and
> integrated, fake-client verified only (165 BigQuery checks, 56 runner
> checks, full CI suite green locally, UI builds). **No live GCP login,
> query, or console access has happened.** Gates: G1 cost / G2 safety proven
> offline against fakes (dry run + cap on every path, refusals execute
> nothing, allowlist + read-only door, PII counts only, trial 403) but their
> live halves — job-history proof, actual bytes billed, $0-inside-free-tier,
> public-dataset write probe — are NOT RUN. G3 unseen NOT RUN (cases frozen
> in `docs/benchmarks/sprint-9-preregistration.md`; draft ratio unknown).
> G4 regression green offline (demo 50/50 + 35/35, de-demo grep clean, trial
> locks 403 BigQuery; live Pagila part skipped locally without a DSN, as in
> CI). G5 human NOT RUN. One plan correction from pre-registration: theLook
> is almost certainly far under the 1 GB default cap, so G1's over-cap proof
> is a separately labelled 100,000-byte tiny-cap scenario, not an events
> full scan at defaults. Next step is Da's synchronous ADC login on his
> personal account, project/billing/quota checks, a preview-only crawl price,
> and his explicit approval of that number before anything bills. Local
> commit only until the live gates run; not pushed.

## Why BigQuery, why now
Da's UI trial (Sprint 8, Pagila) raised the real question: can Verity connect
to a BigQuery warehouse? Answer today is no — Sprint 5 left a fake-client
crawl/profile stub, the connect endpoint rejects BigQuery, there is no
workspace/Ask execution or dialect, and the stub's profiling (one full-scan
query per column, no caps, PII min/max) would be a cost bomb on a warehouse
that bills per byte scanned. Work dev regions are explicitly out — no
employer infrastructure, schema, or data, in any form, without written
clearance. This sprint runs on Da's personal GCP project and public data only.

Pricing facts (Google, checked 2026-12-11): on-demand $6.25/TiB scanned in
US, first 1 TiB/month free per account, 10 MB minimum per table referenced,
LIMIT does not reduce scan cost, cached/failed queries free. Dry runs
estimate bytes before execution; `maximum_bytes_billed` fails a query
*without charge* if the estimate exceeds the cap. Those two primitives are
the sprint's spine: **Verity never runs a BigQuery query it has not priced,
and never without a cap.**

## Theme: every answer shows its SQL, its definitions — and its price
Cost transparency is not a guardrail bolted on; it is the feature. A semantic
layer that refuses uncertified questions should also refuse unbudgeted ones.

## Scope — in

### 1. Cost engine (before any connector code)
- Every query path (profile, preview, ask) goes through one executor:
  dry run → estimated bytes → check against per-query cap and workspace
  budget → execute with `maximum_bytes_billed` set → record actual
  `total_bytes_billed` in the audit log and the answer lineage.
- Defaults, conservative: 1 GB per query, 10 GB per crawl, configurable per
  workspace by the certifier, never by the question. Over cap = refusal with
  the estimate shown ("this would scan 4.2 GB; cap is 1 GB"), never a
  silent trim. Row-level-security tables dry-run as 0 bytes — treat 0 as
  unknown, not free, and rely on the cap.
- Project-level daily quota documented in the runbook as the backstop Google
  itself recommends; Verity's caps are the first line, quota is the floor.

### 2. Warehouse-safe crawl + profiling (rewrite, not patch)
- Metadata via API + INFORMATION_SCHEMA: datasets allowlist (explicit, no
  project-wide crawl), tables/views/materialized views, partitioning and
  clustering fields, nested/repeated fields marked and skipped honestly
  (structs are not dimensions until someone models them).
- Profiling: ONE aggregate query per table (all columns), APPROX_COUNT_DISTINCT,
  null counts, enum values only for low-cardinality non-PII columns, no
  min/max or samples for PII-suspected columns, TABLESAMPLE/partition-pruned
  profiling for large tables with the sample basis recorded in evidence.
  Crawl shows a dry-run cost preview and asks for budget approval first.
- No PK/FK in BigQuery: candidate keys proposed from approx-distinct ≈
  row-count evidence, joins name-inferred at low confidence — and the draft
  report says so. Partition column preferred as time dimension; a certified
  metric on a partitioned table without a time filter gets a cost warning.

### 3. Workspace + Ask, BigQuery dialect
- `POST /v1/connections` type `bigquery`: billing project, dataset(s),
  location. Auth via ADC locally; hosted trial only with a dedicated service
  account (bigquery.jobUser on the billing project + dataViewer on the
  specific dataset, nothing wider), key in secret env, never repo/chat.
- Compiler dialect: backticked qualified names, DATE_TRUNC/TIMESTAMP_TRUNC
  grains, SAFE_DIVIDE, date/timestamp literal rules, partition pruning from
  certified time filters. Same governance: certified only, refusals refuse.
- UI: BigQuery connect form (project/dataset/location, budget fields with
  defaults visible), crawl cost preview + approve step, every answer and
  preview shows bytes scanned and estimated cost, over-cap refusal as a
  first-class state.

### 4. Benchmark: theLook e-commerce, pre-registered
- `bigquery-public-data.thelook_ecommerce` — 7 tables (orders, order_items,
  products, users, events, inventory_items, distribution_centers), synthetic
  but schema-real: status enums (Complete/Shipped/Returned/Cancelled),
  PII-shaped users table, a big events table to prove caps, no FKs anywhere.
  Queried in place from Da's personal billing project; nothing copied unless
  a gate needs it.
- Questions + expected SQL pre-registered before tuning, same rules as
  Sprint 8. Report draft-quality ratio vs Pagila's 8/9/20 — the FK-less
  penalty, measured. Report total bytes billed for the whole benchmark.

## Scope — explicitly out
Derived/ratio metrics (still), multi-hop, Snowflake, BigQuery ML/BI Engine,
streaming, cross-project joins beyond the allowlist, service-account key
management product (WIF is the real answer, later), LLM planner.

## Gates
- **G1 Cost:** no query in any test or benchmark runs without dry run + cap;
  a deliberately over-cap question (events full scan) refuses *before*
  billing, proven by job history; whole benchmark bytes billed reported and
  inside the free 1 TiB with room to spare; $0 actual.
- **G2 Safety:** dataset allowlist enforced (unallowlisted dataset invisible),
  PII columns get counts only, SA/ADC identity is read-only in practice
  (write attempt fails), uncertified unaskable, credentials in no response,
  log, or workspace file.
- **G3 Unseen:** theLook pre-registered set exact vs independent SQL,
  refusals refused, draft ratio reported honestly vs Pagila.
- **G4 Regression:** demo 50/50 + 35/35, Pagila path unchanged, G1 de-demo
  grep still clean, trial locks still 403 hostile connections (BigQuery
  trial alias only if Da wants the hosted trial extended — separate yes).
- **G5 Human:** Da connects theLook in the UI, sees the crawl price before
  approving it, certifies one metric, asks, and can state what the answer
  cost. Scripted first, human trial owed like Sprint 8's.

## Da-only prerequisites (before build starts)
1. Personal GCP project exists (or create one — sandbox needs no card, but
   querying public data from your own project and a service account may want
   a billing account even at $0 within free tier; we check first and stop if
   a card is demanded and Da says no).
2. Decide where it runs first: local/VM with ADC (his Google login, done by
   him) vs hosted trial with dedicated SA. Recommendation: local benchmark
   first, hosted only after gates pass.
3. Budget defaults accepted (1 GB/query, 10 GB/crawl) or his numbers.

## Sequence
Cost engine + tests → crawl/profile rewrite → dialect + workspace → UI →
pre-registered theLook benchmark (questions written before tuning) → docs,
single-commit push, CI green (BigQuery live tests marked and skipped in CI
without credentials; fake-client tests keep the contract honest).
