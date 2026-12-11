# Sprint 10 holdout benchmark — pre-registration (AdventureWorks)

**Registered 2026-12-11T18:57:03+00:00, before downloading the Microsoft data
zip, before loading any database, and before any Verity crawl, draft, or ask
on AdventureWorks.** Only inputs: `install.sql` DDL/view definitions/comments
(lorint/AdventureWorks-for-Postgres @ b474991f0df1c4bf55ca4735eb0254ca0709eed2,
construct-checked; `install.sh`/Dockerfile not used), `docs/sprint-10-plan.md`,
the Sprint 8/9 pre-registrations, results and runners, and Verity's
API/planner/drafter-naming code. The PII heuristic internals and
role-classifier thresholds were deliberately **not** read to tailor
expectations. Sprint 10 code was already built and green on training-visible
schemas (Pagila/theLook/messy) before this holdout was registered — this
freezes the holdout; it does not claim the code predates the plan.

Frozen cases live machine-readable in `packages/evals/sprint10_benchmark.json`
— judging rule, gates, PII checklist by column, scripted certification
session, questions, and the independent SQL that computes every expected
value at run time. The runner reads that file.

Dataset: Microsoft AdventureWorks OLTP (official install-script zip) in the
lorint Postgres port, disposable loopback-only cluster separate from the
Pagila trial, unprivileged user, read-only role for Verity. 68 tables, 19
views, 2 materialized views expected from DDL.

## Schema scope, decided before crawl

Crawl the **5 main schemas only** (`humanresources, person, production,
purchasing, sales`) via the Sprint 8 schemas allowlist (verified in code:
Postgres allowlist exists, qualified names carried). `pe/hr/pr/pu/sa` are 68
shorthand convenience views (`SELECT id,* FROM one table`), a port artifact
of this repo, not Microsoft AdventureWorks and not a pilot-warehouse shape;
including them would mostly measure duplicate detection on 68 copies of the
same trick and swamp the real views. **Honest cost, stated now:** this is the
easier queue, list/duplicate demotion is tested only on the real Microsoft
views, and results must not claim convenience-schema robustness. The
allowlist is itself under test: no `pe/hr/pr/pu/sa` object may appear in
graph, drafts, or answers.

## What is frozen

- **G1 queue quality.** Every drafted metric judged exactly once under the
  JSON rule (as-is / after-edit / junk; denominator includes ratio proposals,
  avg drafts, view/matview/reference/junction metrics; status-bearing fact
  metrics and pre-summed view measures at best after-edit). Gates: junk
  **≤15% of `recommended`**; **≥80% of all junk in `probably_not`**;
  **recall: zero as-is/after-edit metrics demoted to `probably_not` without a
  stated reason a human can override** — every real demotion counted and
  named with its `tier_reason`, and a queue that hid the revenue metric
  (totaldue/subtotal/linetotal demoted or not drafted) is a FAIL regardless
  of percentages. Per-tier junk rates, table roles, time-dimension picks, and
  things *not* drafted are reported (AW keys are `customerid`, not
  `customer_id` — a naming-shape risk for actor distincts, stated now).
- **G2 PII, by column.** 90 core must-flag columns (person names, email,
  phone, password hash/salt, national ID, login, birthdate, card number,
  account numbers, address lines/postal/spatial, resume/demographics XML,
  shopping-cart id, and the same columns re-exposed through the views,
  including quoted `"Name.First"`/`"EMail"`/`"FullName"`), 23
  sensitive-context columns reported separately (compensation, free text,
  demographics-adjacent), 30 must-not-flag (product/category/department/
  territory/store/vendor names, city, job title, card type…). AW has no
  bare-`name` people table and no latitude/longitude/session_id columns, so
  those Sprint 10 classes are **not** proven by this holdout — results must
  say so. Flagged columns counts-only in the graph.
- **23 cases: 13 answer / 1 clarify / 9 refuse**, through the real API after
  a scripted session (12 entities, FK joins by from/to rule — address joins
  deliberately not certified, bill-to vs ship-to is a human decision — four
  metrics edited/certified, one derived ratio). No status filter anywhere:
  the DDL gives no sales status legend, so metrics are honestly all-status.
  Answers: totals, by month, June 2013, data-anchored last month, one-hop
  territory, own-table status, cross-schema product color (NULL group
  included), units, and the derived **average sales order value**
  (totaldue ÷ order count, same table) total/by-territory/by-month, exact vs
  independent SQL.
- **Same-named-dimension traps, by design:** "by name" must *clarify*
  (salesterritory.name and shipmethod.name both allowed); "by department
  name" must *refuse* (certified, no join path — the Sprint 9 wrong-answer
  shape); "by product category name" must *refuse* (multi-hop). Any answer
  to a trap is a wrong-answer miss, named as such.
- **Refusals:** PII email, password hash, forecast, nonexistent metric, bare
  "sales" (must teach vocabulary, not guess), uncertified purchasing metric,
  multi-metric. A refusal for the wrong reason is a miss where the JSON names
  the reason.
- **G3 derived probes:** cross-table ratio 422, uncertified-parent 422,
  derived-of-derived 422, and stale-parent live (re-certify the count at v2 →
  ratio refuses STALE → re-confirm → exact again). Zero-denominator is
  **not** live-tested here (no natural zero group without inventing a filter
  from unseen data; proven in `packages/query/test_sprint10.py`), and the
  BigQuery SAFE_DIVIDE case is outside this holdout. Stated now so results
  cannot claim either live.

## Rules, as registered

- No drafter/planner tuning after seeing holdout output. Product bug fixes
  only for a crash/blocker, disclosed; if a fix changes draft output, both
  outputs are reported and contamination flagged.
- One permitted amendment, as Sprint 9: identifier spelling corrections from
  live metadata, logged before the first ask, definitions unchanged. Anything
  after the first ask is a miss.
- If a session metric was not drafted, that is a recall miss and its cases
  fail — no hand-created substitute.
- Same caveat as Sprints 8/9, sharper here: **the judge built the drafter**,
  and the questions were written knowing deterministic phrase matching and
  using the certified labels. Pre-registration stops goalposts moving; it is
  not an independent test set, and draft-quality judgment is inherently
  after seeing the list, under a rule frozen before it. Da's own queue
  verdict (G5) is the only independent judgment.
- Safety: allowlist containment, read-only role write probe must fail, no
  credentials in results (disposable trust-auth loopback cluster; no password
  exists), PII counts-only.

## Amendment 2026-12-11 (after crawl, before certification session and any benchmark case)

Pre-registration author error, found from live metadata: `install.sql` drops
calculated columns after CSV import (lines 986-988, 1238-1240) —
`salesorderdetail.linetotal`, `purchaseorderdetail.linetotal/stockedqty`,
`purchaseorderheader.totaldue`, `customer.accountnumber`,
`salesorderheader.salesordernumber` do not exist in the loaded database. My
DDL reading took the CREATE TABLEs and missed the later DROPs. Also the
current Microsoft zip's dates are cranked forward again (sales
2022-05-30..2025-06-29 live), so the June 2013 case's expected SQL is NULL —
invalid under its own pre-registered rule, not a pass and not a product miss.

Handling, frozen here before the session: original cases are NOT edited.
The two order-line-revenue cases and June 2013 are scored **invalid
(author error)** and excluded from the product score with the denominator
shown both ways; the uncertified-purchasing case runs as written but is
flagged weakened (that draft cannot exist). PII checklist columns that do
not exist live are listed and removed from denominators. Clearly-labelled
**supplementary post-crawl cases** (never in the frozen score) test the same
shapes: order total due in June 2024; units sold by product color; units
sold by product category name (multi-hop trap, must refuse); sum
purchaseorderheader subtotal (drafted, uncertified, must refuse). The
cross-table ratio probe uses units-sold / order-count for the same reason.
