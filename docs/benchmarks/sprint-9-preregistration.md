# Sprint 9 BigQuery benchmark — pre-registration

**Registered 2026-12-11T17:15:14+00:00, before any Sprint 9 cost-engine,
BigQuery crawl, dialect, or UI code was changed or tuned** (the repo was clean
except the untracked `docs/sprint-9-bigquery-plan.md`), and **before any live
access to the dataset** — no GCP login, query, or console inspection was
attempted. The schema was verified as far as public web documentation allows;
sources and uncertainties are in the JSON.

The frozen cases live in machine-readable form in
`packages/evals/sprint9_benchmark.json` — questions, the exact human
certification-session actions, the independent BigQuery SQL that computes every
expected value at run time, the cost gates, the tiny-cap scenario, the safety
checks, and the draft-quality judging rule. The runner reads that file, so
there is no transcription step where a question could quietly change.

Dataset: `bigquery-public-data.thelook_ecommerce` — 7 tables (orders,
order_items, products, users, events, inventory_items, distribution_centers),
queried in place from Da's personal GCP billing project. Personal GCP / public
data only; no employer infrastructure, schema, or data in any form.

## What is frozen

- **22 main cases: 13 answer / 7 refuse / 2 clarify**, plus a separate
  **2-case tiny-cap scenario**. Questions use the certified labels specified
  in the human session (Completed Sales, Completed Order Count, Purchasing
  Customers, Registered User Count, Event Count), because the planner is still
  deterministic phrase matching and this benchmark does not pretend otherwise.
- Answerable: totals, a fixed month (March 2024), anchor-relative last
  month / last quarter (anchor = max of the metric's time dimension observed
  in the warehouse, never today), by month, by quarter, one-hop dimensions
  (products.category; users.traffic_source, which also exists on events and
  must resolve to the usable hop), an own-table dimension on the PII-shaped
  users table, exact count-distinct, and the events table under the default
  cap. Every answerable case carries independent BigQuery standard SQL
  (fully qualified, half-open TIMESTAMP bounds) and a tolerance: counts exact,
  FLOAT64 sums one cent absolute or 1e-9 relative, per group, identical key
  sets.
- Must-refuse: user email (PII), event IP addresses, forecast, an uncertified
  draft (`sum_inventory_items_cost`), a metric that does not exist, multi-hop
  distribution-center name, and events.browser (a real dimension with no
  certified join path). A refusal for the wrong reason is a miss.
- Must-clarify: one structural case with nothing planted — "Completed order
  count by gender", where orders.gender and users.gender are both allowed
  dimensions named gender — and one certifier-recorded case, bare "revenue",
  because Complete-only, gross, and shipped-inclusive sales are different
  numbers on this dataset.
- The human session: connect with only theLook allowlisted, defaults left
  untouched (1 GB per query, 10 GB per crawl), see the crawl dry-run cost
  preview and approve the budget once, a pre-certification unaskable probe,
  certify all 7 entities and the name-inferred joins if present (all low
  confidence; `inventory_items.product_distribution_center_id` is expected to
  miss name inference and is not rescued by hand), edit and certify exactly
  five metrics with the labels, synonyms, descriptions, and structured status
  filters in the JSON, preview at least Completed Sales with its price shown.

## Cost, honestly scaled

Secondary sources put order_items at ~13.6 MB full-scan; the whole dataset is
almost certainly far under the 1 GB default per-query cap, so an "over-cap
events scan" at defaults would be theatre. The over-cap gate is therefore a
separate, explicitly labelled scenario: same certified pack, per-query cap
**100,000 bytes exactly** (below BigQuery's 10 MB minimum billed per table, on
purpose), "Event count by event type" and "Completed sales by month" must
refuse with the dry-run estimate and the cap shown, before billing, proven by
before/after job history (no new billed job attributable to the refused
question; attribution by labels/query_id if the product sets them, else tight
timestamp window plus query text; if attribution is impossible, inconclusive,
not passed). The default-cap answers to the same questions are the control. If
a dry-run estimate comes back 0 or under the tiny cap, the gate is not proven
and the cap is not lowered mid-run to manufacture a pass. A 100 kB crawl-budget
attempt must likewise stop at the cost preview without profiling.

Every query on every path — crawl profiling, cost preview, draft preview,
anchor observation, ask, and the runner's own expected SQL — is dry-run first
and executed only with `maximum_bytes_billed` set; the backstop is proven by
inspecting billed jobs' configuration, since a correct dry-run refusal never
reaches execution. A 0-byte dry run is unknown, not free. Total bytes are
reported itemised (Verity crawl/previews/anchors/asks, runner SQL separately,
combined), with cache hits named as cache hits. "$0" is claimed only as inside
the 1 TiB/month free tier, with the caveat that the tier is per account per
month: if prior same-month usage is not checked, the results say the bytes are
a small fraction of 1 TiB and the invoice was not verified.

## Mutability

theLook keeps adding rows and carries future-dated ones, so no answer value is
frozen here and none could be. Expected SQL and the Verity ask run interleaved
in the same session, both dry-run and capped (expected SQL cache-disabled).
On a mismatch, both sides re-run exactly once, immediately: agreement on the
second pair is reported as a mutation flake with all four values, anything
else is a miss. No third run, no tolerance widening.

## Safety, framed correctly

Allowlist only (graph, drafts, and every response contain just the 7 tables;
an out-of-allowlist table reference rejected before submission, fake-client
labelled as such). PII columns get counts only — no min/max, samples, or
observed values — and the full `pii_suspected` list is published and checked
by name against email, names, street address, postal code, latitude/longitude,
IP address, and session id, with every miss named. The write probe is against
the **public dataset only**: ADC as owner of Da's personal project may well
write to his own project, so the identity is never claimed globally read-only;
`CREATE TABLE` in `bigquery-public-data.thelook_ecommerce` must fail with
permission denied (run by the runner outside Verity, labelled as such), and the
product claim that matters under owner ADC — Verity's executor rejects
non-SELECT before submission — is tested separately. Credentials in no
response, log, or workspace file. Profiling shape is part of the gate: one
aggregate query per table, not a per-column storm that happens to stay cheap.

## Draft quality

The judging rule is frozen now (as-is / after edit / junk, definitions in the
JSON, every drafted metric classified exactly once, full list published,
status-enum fact metrics at best after-edit because Complete-vs-all is a human
decision). Reported against Pagila's **8 / 9 / 20 of 37** (21.6% / 24.3% /
54.1%, FK-rich) and the messy fixture's 0 / 6 / 4 of 10, with the FK-less
penalty described beyond the ratio — join confidence, candidate keys, missed
joins, distinct metrics that exist only because a join was inferred,
time-dimension picks — and the caveat that three different schemas are not a
controlled experiment.

## Rules, as registered

- Only public web documentation was inspected before registration (Google
  BigQuery docs example queries, a GoogleCloudPlatform schema adaptation used
  for column names only, and secondary schema listings; full citations in the
  JSON). Answer values visible in one article's search snippets were not used;
  no expected value comes from any source, and the dataset mutates anyway.
- Schema uncertainties are listed in the JSON, not smoothed over: no column is
  verified against the live dataset, types are partly inferred, status
  literals ('Complete', not 'Completed') are secondary-source only, date
  coverage and events size are unverified, and partitioning/clustering, nested
  fields, and row-level security are expected absent — so this benchmark
  probably does not prove partition pruning or nested-field skipping live, and
  the results must say so.
- The one permitted amendment, stated in advance: if the live crawl shows an
  identifier or status literal assumed from web docs is spelled differently,
  that spelling alone may be corrected in a dated amendment logged **before
  the first benchmark ask**, questions and definitions unchanged. Anything
  found after the first ask is a miss.
- No case may be edited after seeing results. Misses are reported as misses,
  including a distinct-customers metric that was never drafted, a gender
  dimension that never appeared, or a default cap the dataset is too small to
  stress.
- Same caveat as Sprint 8: the questions were written by the same side that
  will build the sprint, knowing the plan and the planner's design.
  Pre-registration stops the questions moving after results; it is not an
  independent test set. G4 regression and G5 (Da's own UI trial: connect, see
  the crawl price before approving, certify one metric, ask, state what the
  answer cost) are sprint gates outside these cases, and the scripted session
  here is not human evidence.
