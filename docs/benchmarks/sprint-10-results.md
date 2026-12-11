# Sprint 10 — tiered queue, PII, derived ratios: holdout results (2026-12-11)

Pre-registered 2026-12-11T18:57:03Z (`sprint-10-preregistration.md` +
`packages/evals/sprint10_benchmark.json`), before the AdventureWorks data was
downloaded and before any crawl, draft, or ask on it. Run the same day through
the real API the UI calls, read-only role. Sprint 10 code was already built and
green on training-visible schemas (Pagila / theLook / messy) when the holdout
was registered. Judge built the drafter; questions use certified labels.
Pre-registration stops goalposts moving; it is not an independent test.

**Headline: G1 queue quality FAIL, G2 PII FAIL, G3 derived PASS, G5 human NOT
RUN.** The queue and PII heuristics were tuned on underscore-named schemas and
AdventureWorks' concatenated names (`customerid`, `emailaddress`, `listprice`,
`salesorderdetail`) break exactly the assumptions Sprint 10 added. The derived
ratio lane, which does not depend on name guessing, passed live on both
Postgres and BigQuery. This is what a holdout is for: the training numbers
below looked finished, and they were overfit.

No drafter/planner tuning and no product code changes were made during or
after the holdout in this sprint. Fixing the failures below is Sprint 11 work,
and it needs a new holdout — AdventureWorks is training-visible now.

## Setup, safety, deviations

Microsoft AdventureWorks OLTP in the lorint Postgres port (@ b474991),
construct-checked before use: `uuid-ossp`/`tablefunc` extensions, 68 local
`\copy` imports, 3 plpgsql UPDATE functions, and **no** `COPY PROGRAM`,
dblink, role creation, shell, or network access; `install.sh` and the
Dockerfile were not used; the ruby script touched local CSVs only. Disposable
loopback-only Postgres cluster, unprivileged user, SELECT-only role for Verity
(write probe failed), separate from the Pagila trial. 68 tables, 19 main
views, 2 materialized views; the 68 shorthand convenience views
(`pe/hr/pr/pu/sa`) were present in the database and granted to the read-only
role, and the schemas allowlist excluded them — graph schemas were the 5 main
ones only (`humanresources, person, production, purchasing, sales`). As
pre-registered, that is the easier queue; nothing here claims
convenience-schema robustness.

**Author-error amendment (logged in the pre-registration after crawl, before
the certification session and any case):** `install.sql` drops calculated
columns after import — `linetotal` (both detail tables),
`purchaseorderheader.totaldue`, `customer.accountnumber`, `salesordernumber`
do not exist live — and the current Microsoft zip's dates are cranked to
2022–2025. Four frozen cases are therefore invalid (June 2013, 2× line
revenue, line-revenue category trap), excluded from the product score with
the denominator shown; four clearly-labelled supplementary post-crawl cases
test the same shapes and never enter the frozen score.

## G1 Queue quality — FAIL, both percentages

Crawl: 89 entities, 91 joins (all FK, 0.95), **254 drafted metrics** (89
count / 133 sum / 14 avg / 18 ratio proposals / **0 actor distincts** —
`customerid` is not `customer_id`, the naming-shape risk named in the
pre-registration, realised exactly). Judged under the frozen rule:
**3 as-is / 84 after-edit / 167 junk.**

| tier | n | as-is | after-edit | junk | junk % |
|---|---|---|---|---|---|
| recommended | 56 | 2 | 36 | 18 | **32.1% (gate ≤15% — FAIL)** |
| review | 140 | 1 | 44 | 95 | 67.9% |
| probably_not | 58 | 0 | 4 | 54 | 93.1% |

Junk landing in `probably_not`: **54/167 = 32.3% (gate ≥80% — FAIL)**. The
demoted tier is accurate (93% junk) but tiny; `review` is the swamp. A pilot
user opening this queue meets a recommended tier that is one-third junk and a
140-item review pile that is two-thirds junk. That is not a queue worth
reviewing, and the sprint theme is not delivered on unseen data.

Sensitivity: even flipping every borderline recommended call in the drafter's
favour (history counts, min/max quantities) leaves ≥11/56 ≈ 20% junk. The
gate fails under any honest judging we can construct.

**Recall.** Revenue was not hidden: `sum_salesorderheader_totaldue`/`subtotal`
and the order count are all recommended, time dimension correctly
`orderdate`, and real revenue tops the queue (confidence 0.935). But
`salesorderdetail` (121,317 rows, the line-item fact) was classified
**dimension** — it has no event date of its own, only `modifieddate` — so
units and line count sit in review, no ratio was proposed for it, and its time
dimension is `modifieddate`. Four real metrics were demoted to `probably_not`,
all with a stated, human-overridable reason, and **every stated reason was
wrong**: territory `salesytd`/`saleslastyear` sums and the fiscal-view
`salestotal` sum ("money on a dimension — catalogue"), and `count_store`
(701 stores, called "reference/lookup"). The technical recall gate (stated
reason, overridable) passes; the reasons would mislead the human they are
shown to. A reason string that is confidently wrong is worse than no reason.

**Why recommended junk (18):** catalogue and history money on tables misroled
as facts. `product` reads "fact-shaped" (`sellstartdate` plus measures), so
sums of `listprice`/`standardcost` are recommended at confidence **0.917** —
just behind real revenue at 0.935 and above most real facts, so confidence
barely separates anything. Same shape: product cost/list-price history sums,
salesperson quota-history sum (history double-counting), product-vendor
standard price / last receipt cost / min-max order quantities,
purchase-order-detail `unitprice` sum (the sales-detail `unitprice` was
correctly demoted — the difference is only the role call, dimension vs fact),
bill-of-materials per-assembly quantity, special-offer min/max quantities,
and event-less fact counts (currency rate, the history tables).

**Why review junk (95):** views escape demotion. People-shaped views
(`vemployee`, `vindividualcustomer`, `vsalesperson`, store/vendor contacts,
fiscal views) classify as **dimension** and plain views as "view"; both land
in review. Only 2 list views, 2 false rollups, and 1 unpopulated object were
demoted. 17 id sums/avgs sit in review (`sum_vemployee_businessentityid` and
kin — keys without an `_id` suffix, and view columns carry no PK/FK flags).
28 junk counts. Sums of `revisionnumber`, `status`, `expmonth`/`expyear`,
`creditrating`, `discountpct`, `emailpromotion`, `bin`, `bomlevel`,
`fiscalyear`, `YearOpened`, and all-NULL fiscal 2012/13/14 columns.
`vemployeedepartment(history)` are false-positive rollups ("pre-summed
measures (businessentityid)", one carrying a double-count warning against
`billofmaterials`) — right tier, nonsense reason. **95 metrics carry
`modifieddate` as their time dimension**; employee's is `birthdate`.
Low-distinct numeric measures (`bonus`, `salesytd`, `shipbase`,
`revisionnumber`, `expyear`) are offered as dimensions.

What worked, for scale: junctions, references, and unpopulated objects demote
cleanly with good reasons; rate/percent/catalogue demotion works *when the
role call is dimension*; ratio proposals were mostly sane (15/18 real shapes,
including sales and purchase-order average-order-value). None of that rescues
the gate.

## G2 PII — FAIL

Core must-flag checklist: **32/89 caught** (one pre-registered column does not
exist live and left the denominator). Caught: `firstname`/`lastname`/
`fullname`/`postalcode` everywhere, including quoted `"Name.First"`,
`"EMail"`, `"Addr.PostalCode"`. **Missed 57, one cause — token matching needs
underscores:** `emailaddress`, `passwordhash`, `passwordsalt`, `phonenumber`,
`birthdate`, `cardnumber`, `nationalidnumber`, `loginid`, `accountnumber`,
`creditcardapprovalcode`, `addressline1/2`, `spatiallocation`,
`shoppingcartid`, `middlename`, `reviewername`, `telephonenumber`, `street`,
`yearlyincome`, resume/demographics/contact-info XML, and the same columns
re-exposed through views. Sensitive-context columns: 0/22. Must-not-flag:
**0/29 false positives** — every bare business `name` was correctly left
alone — plus two false positives beyond the checklist
(`vstorewithcontacts.name`, `vvendorwithcontacts.name`: business names on
people-shaped views, the bare-name-on-a-people-table rule firing on the wrong
name). Flagged columns stayed counts-only; no leaks of what was flagged.

Read that plainly: on a real, famous schema, Verity's PII detection missed
the password hash, the card number, the national ID, and the email address,
because they are spelled without underscores. Name-based detection was already
a disclosed gap; this is it failing at the centre, not the edge. The latent
consequence is worse than the score: unflagged PII columns were profiled
(distinct counts; text min/max not stored), and a low-cardinality
`emailaddress`-shaped column could be offered as a dimension. None did here,
but the counts-only invariant is broken in principle for anything the
detector misses.

AdventureWorks has no latitude/longitude, no `session_id`, and no bare-`name`
people table, as pre-registered — the Sprint 10 PII classes built for the
theLook misses remain **unproven live**. The human override path is
API-tested offline; no must-not-flag false positive existed here to override,
so it was not manufactured.

## Questions — 16/19 valid frozen cases (+3/4 supplementary)

Answers exact against independent SQL: total due 123,216,786.1159; by month
(38 groups); data-anchored last month 2,108,405.7877; by territory (10
groups); order count 31,465; units 274,914; the derived ratio below.
Supplementary June 2024 exact (5,707,181.0854).

**The traps all held.** "By name" clarifies (`salesterritory.name` vs
`shipmethod.name`); "by department name" refuses with no substitution — the
Sprint 9 wrong-answer shape, now live-proven fixed on a schema it was not
fixed for; supplementary "units by product category name" (multi-hop)
refuses. Bare "sales" refuses and teaches the certified vocabulary instead
of guessing. Multi-metric, forecast, nonexistent metric, and uncertified
metric all refuse for the right reasons.

Misses, named: "show me emailaddress" and "passwordhash" refuse, but as *no
certified metric*, not as PII — scored as misses, wrong reason, and a direct
consequence of G2. "By status" refused because status is **constant 5** on
all 31,465 orders and the drafter correctly excluded a distinct-1 dimension;
the frozen case assumed variance, so it is scored a miss while the product
behaviour is arguably right.

One supplementary miss has teeth: "units sold by product color" refused
because **no detail→product join exists**. AdventureWorks' FK is composite —
`(specialofferid, productid)` → `specialofferproduct` — and Verity split it
into two single-column joins at 0.95 confidence (certifying either would fan
out wrongly) and never proposed product at all. A pilot's most natural
line-item grouping is unreachable, and the composite-FK split is a real bug,
not a heuristic miss: 0.95 is the confidence reserved for declared FKs, and
neither half of a composite key is one.

## G3 Derived ratios — PASS (live, both dialects)

Narrow v1 as scoped: ratio of two certified metrics on the same base table,
same time dimension, dimensions = intersection, filters may differ,
`NULLIF` on Postgres/SQLite and `SAFE_DIVIDE` on BigQuery, zero denominator =
null with its reason, stale parent refuses until re-confirmed. No cross-table,
no derived-of-derived, no question-time invention.

**Holdout (Postgres).** Average sales order value = `totaldue` ÷ order count:
preview exact, certified, **3,915.9951093564277 exact** against independent
SQL, by territory 10/10, by month 38/38, `NULLIF` in the compiled SQL,
lineage carrying both parents and versions. Cross-table (units ÷ order
count), uncertified-parent, and derived-of-derived all 422, naming the limit.
**Stale parent live:** the count was re-certified at v2 → the ratio refused
("STALE: denominator … re-certified at v2 after this ratio bound v1") →
re-confirm → exact again. No silent drift.

**BigQuery (theLook, in place, billed to `<billing-project>`; no re-crawl).**
Average completed item value = certified Completed Sales ÷ certified
Completed Items, both on `order_items`: raw **59.39911729071664, bit-equal**
(difference 0.0) to hand-written independent SQL of a different shape
(`WHERE`, not conditional aggregation; query cache disabled). Cache honesty:
the ungrouped answer job was a cache hit on the identical SQL the draft
preview had executed uncached minutes earlier; the grouped answer was
uncached end-to-end. **Zero denominator proven live, not just offline:**
grouping the Complete-filtered ratio by order-item status returned Complete
exact and Cancelled/Processing/Returned/Shipped as **null, each with its
reason** ("zero denominator (0) — shown as null with its reason, never as
0"), matching independent grouped SQL group-for-group including all four
nulls. That grouping is a contrived shape chosen to manufacture real zero
denominators inside caps; it proves the mechanism, not a pilot question.
Cross-table and stale-parent refusals both submitted **zero bytes** — the
stale ratio refused before compiling SQL. Every billed byte: **41,943,040
bytes total** (four uncached queries at BigQuery's 10 MB per-table minimum,
one cache hit at 0), inside the 1 GB per-query cap on every job, billing
disabled on the sandbox so no charge was possible. Job-history reconciliation
was not re-run for five jobs; the byte counts are the product/executor cost
objects, a weaker claim, labelled as such.

Not proven: a ratio grouped through a join or by time grain on BigQuery, the
differing-filter conversion shape on BigQuery (both parents here share the
Complete filter; conversion is offline-exact), and any human judgment. One
minor inconsistency found and not fixed this sprint: the derived **preview**
response's lineage has `sql_fragment: null` for both parents while the answer
lineage carries the fragments. The full preview SQL is shown, so nothing is
hidden, but the two lineage objects should agree.

## Training regression vs holdout — the overfit lesson

Labelled regression with known answers, same code, same sprint: **Pagila 0
junk in recommended and 19/20 junk in `probably_not`; theLook 5/5 junk
demoted; messy 4/4** (rollup demoted with its double-count warning). On the
schemas whose junk lists wrote the plan, Sprint 10 looks done. On the first
schema it had never seen, recommended is 32.1% junk against a ≤15% gate, only
32.3% of junk is demoted against ≥80%, and PII catches 32/89.

That contrast is the sprint's real result. The fixes were not wrong — tiers,
reasons, role classification, and demotion are the right machinery, and the
demoted tier is 93% accurate — but the *signals* were spelling-deep:
underscore tokens, `_id` suffixes, "has a date column ⇒ fact", "people-shaped
⇒ dimension". Three schemas that share a naming convention are not three
independent samples; they are one sample measured three times. Any future
draft-quality claim needs a holdout whose naming convention, view style, and
key shape differ from everything in training, registered before the code that
will be judged on it is tuned — and AdventureWorks can never be that holdout
again.

## Root causes, in order

1. **Concatenated-identifier blindness** — the single biggest cause, across
   PII tokens, key detection (`*id` sums and avgs), actor FKs (0 distincts
   drafted), and probably the rate/flag name hints. Identifiers need
   segmentation (`emailaddress` → email+address, `salesorderdetail` →
   sales+order+detail) before any token rule runs, and key detection must use
   PK/FK metadata and profile evidence, not suffixes.
2. **Role classifier date heuristics** — a dimension with dates reads as a
   fact (`product`, `employee`, `specialoffer`, `currencyrate`, the history
   tables) and a fact without its own event date reads as a dimension
   (`salesorderdetail`, `productinventory`). Presence of a date column is not
   evidence of events; which date, its cardinality, row count against FK
   parents, and measure mix have to carry the call. History tables
   (entity + effective date + value) are their own role and currently have
   none.
3. **Views bypass demotion** — people-shaped views classify as dimensions,
   plain views dump into review, and the rollup detector fires on
   `businessentityid`. View-ness has to be a first-class input to tiering,
   not something role classification can overwrite, while still not demoting
   the aggregated mart views a real pilot means to query.
4. **Composite FKs split** into single-column joins at declared-FK confidence
   (0.95). A correctness bug: either model composite joins or refuse to
   propose the halves, and say which.
5. **`modifieddate` as time dimension** on 95 metrics, `birthdate` for
   employee. Audit columns are not event time; a metric with no honest time
   dimension should say so instead of borrowing one.
6. Constant/all-NULL measures drafted (fiscal 2012–14); low-distinct numeric
   measures offered as dimensions; confidence that puts catalogue junk
   (0.917) just behind revenue (0.935) and above most real facts — ordering
   within a tier is still close to decorative where it matters most.

## What Sprint 11 must fix

- Identifier segmentation + metadata-driven key/PII detection, with the PII
  checklist re-registered by column on a **new** holdout in a different
  naming convention (AdventureWorks is training now; a green re-run on it
  proves only that the fixes fit the failure). PII misses of the
  password-hash/card-number class should be a hard gate, not a percentage.
- Role classification on evidence that survives spelling: history-table role,
  event-date vs audit-date vs effective-date, fact-without-own-date via FK
  parents and row counts, views tiered as views. Reasons must be true or
  absent — four wrong demotion reasons and two nonsense rollup reasons say
  the reason strings need the same gate as the tiers.
- Composite FKs: model them or refuse the halves; never 0.95 on a split key.
- Time-dimension honesty: no `modifieddate`/`birthdate` borrowing.
- The derived preview/answer lineage fragment inconsistency.
- G5, still owed and now more pointed: a human reviewing a fresh queue. After
  this holdout, nobody should claim the queue is a head start until a person
  says so on a schema the drafter has not seen.

Explicitly not a Sprint 11 shortcut: tuning token lists until AdventureWorks
passes. That is how Sprint 10 got here.

## Gates

- **G1 Queue quality (holdout): FAIL** — recommended 32.1% junk (≤15%),
  32.3% of junk in `probably_not` (≥80%); revenue not hidden and all four
  real demotions carried stated reasons, every reason wrong.
  Training regression green and labelled as such (Pagila 0 recommended junk,
  19/20 demoted; theLook 5/5; messy 4/4).
- **G2 PII: FAIL** — 32/89 core columns, 0/22 sensitive-context, 0/29
  must-not-flag false positives; latitude/longitude/session-id classes
  unproven live (absent from AdventureWorks, as pre-registered).
- **G3 Derived: PASS** — holdout ratio exact (3,915.9951093564277), grouped
  exact, stale-parent refusal and re-confirm live; BigQuery `SAFE_DIVIDE`
  bit-equal (59.39911729071664), zero-denominator nulls with reasons live,
  cross-table/stale refusals at zero bytes, 41,943,040 bytes billed total.
- **G4 Regression:** full CI suite (see commit/CI); the Sprint 9
  wrong-answer shape refuses live on the holdout, reported as the fix
  verifying, not a rescored benchmark. Questions 16/19 valid frozen cases,
  all traps correct, misses named above.
- **G5 Human: NOT RUN** — no person has reviewed the new queue or certified a
  ratio in the UI. Scripted sessions are not human evidence, and after G1/G2
  this gate matters more, not less.
