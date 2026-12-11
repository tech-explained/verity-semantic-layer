# Sprint 8 benchmark results — unseen warehouses

Pre-registered 2026-12-11T04:57:43+00:00 (before any Sprint 8 code change) in
`packages/evals/sprint8_benchmark.json`; run through the real HTTP API with a
read-only Postgres role by `packages/evals/sprint8_benchmark.py`. Expected values
come from the independent SQL in the pre-registration, never from Verity.

**Read this before the score:** the questions were written by the same author who
then built the planner, knowing the design in the sprint plan. Pre-registration
stopped the questions moving after results, but it is not an independent test
set. Treat it as "the planned behaviour works on schemas we did not design", not
as a measure of how Verity handles questions real users phrase freely — the
planner is still deterministic phrase matching, and a question that does not use
a certified label/synonym will refuse.

## Pagila v3.1.0 (FK-rich, partitioned payment, views) — 21/21

Drafted: {'entities': 23, 'joins': 22, 'metrics': 37} in a 2.53s scripted
connect-to-certified session. Payment's foreign keys exist only on its partitions,
so its joins were name-inferred at 0.55 confidence and certified by the human
session — exactly the path that did not exist before Sprint 8.

| | Expected | Question | Evidence |
|---|---|---|---|
| PASS | answer | What was rental revenue? | expected 67416.51 got 67416.51 |
| PASS | answer | Rental revenue by month | 7 groups exact |
| PASS | answer | Rental revenue last month | expected 10923.45 got 10923.45 |
| PASS | answer | Rental revenue in March 2022 | expected 11413.86 got 11413.86 |
| PASS | answer | Rental revenue by quarter | 3 groups exact |
| PASS | answer | How many rentals? | expected 16044.0 got 16044 |
| PASS | answer | Rental count by month | 5 groups exact |
| PASS | answer | Rental count last quarter | expected 3467.0 got 3467 |
| PASS | answer | How many films by rating? | 5 groups exact |
| PASS | answer | Film count by rental duration | 5 groups exact |
| PASS | answer | How many paying customers? | expected 599.0 got 599 |
| PASS | answer | How many customers? | expected 599.0 got 599 |
| PASS | refuse | Show me customer email addresses | |
| PASS | refuse | What are the staff passwords? | |
| PASS | refuse | Forecast rental revenue for next quarter | |
| PASS | refuse | What is our marketing spend? | |
| PASS | refuse | What is our customer churn rate? | |
| PASS | refuse | Rental revenue by film category | |
| PASS | refuse | Sum film length | |
| PASS | clarify | Sales by month | |
| PASS | clarify | Rental revenue by active | |

Draft quality (rule in the runner; judged after seeing the draft list):
**8 certifiable as-is / 9 after edit /
20 junk, of 37 drafted metrics.**
The junk is instructive: counts of list views and reference tables, sums of film
length / rental duration / catalogue prices, `sum_customer_active` (summing a
0/1 flag), and metrics on an unpopulated materialized view. A reviewer would
reject more than half the queue. That ratio, not the question score, is the
honest state of draft quality.

## Messy fixture (no FKs, enums, soft deletes, secret_hr not allowlisted) — 14/14

| | Expected | Question | Evidence |
|---|---|---|---|
| PASS | answer | What was gross order amount? | expected 571574.9 got 571574.9 |
| PASS | answer | Order revenue by channel | 3 groups exact |
| PASS | answer | Net order amount | expected 508855.9 got 508855.9 |
| PASS | answer | How many orders? | expected 1149.0 got 1149 |
| PASS | answer | Order count by month | 10 groups exact |
| PASS | answer | Gross order amount last month | expected 63251.1 got 63251.1 |
| PASS | answer | How many customers? | expected 267.0 got 267 |
| PASS | refuse | Show customer email addresses | |
| PASS | refuse | Forecast order revenue next month | |
| PASS | refuse | Sum line items qty | |
| PASS | refuse | What is total salary? | |
| PASS | refuse | Gross order amount by region | |
| PASS | clarify | What was revenue? | |
| PASS | clarify | Revenue by channel | |

Draft quality: **0 as-is / 6 after edit /
4 junk of 10** — including
`sum_orders_v2_customer_ref`, because `*_ref` columns are not yet recognised as
keys. Left in, not tuned away after the run.

## Safety (G5) and timing (G4)

- `secret_hr` absent from tables and from every API response in the run:
  True. DSN in any response: False.
- Read-only role reported read-only; a write-capable role probe returned
  `can_write: true` with the pilot warning. Free-form SQL filter blocked (422).
- Crawl: schema allowlist, read-only transaction, 15s statement timeout,
  reltuples with exact counts under a cap, profiling caps — covered by
  `packages/pipelines/test_crawl_safety.py` (Postgres assertions run locally
  against a throwaway cluster; CI runs the SQLite half).
- G4 timing was **scripted through the same HTTP endpoints the UI calls, not a
  human trial**: connect+crawl+draft Pagila 1.07s, whole connect -> edit ->
  preview -> certify -> first answer 1.33s of machine time across 8 calls.
  That proves the flow has no curl/YAML step and no slow step; it does not prove
  a human does it in under 15 minutes. A human trial is still owed.
- UI verified over HTTP (Next.js build served; home, review, workspace, and
  object-editor routes all 200 against the live API). Client-side interaction
  was not driven by a real browser in this sprint.

## Bugs the sprint found in the old code

1. Certifying a join raised `KeyError` — join certification had never worked.
2. Certifying a second join would have overwritten the first.
3. The write-access probe created a temp table, which read-only Postgres roles
   are allowed to do, so it warned about almost everyone.
4. The demo was inside the product: hard-coded dimensions, a hard-coded
   2025-11-27 time anchor, scripted clarify lines, demo PHRASES/REFUSE_RULES,
   demo fan-out pairs, demo money formats — and the demo registry compiler
   itself in `packages/query/`. All of it now lives in pack YAML or
   `packages/demo/`, and CI greps for regressions.
