# Sprint 9 BigQuery — live theLook results (2026-12-11)

Pre-registered 2026-12-11T17:15:14Z (`sprint-9-preregistration.md`), run live
2026-12-11 ~18:17–18:20Z against `bigquery-public-data.thelook_ecommerce`
queried in place from a personal GCP project (id scrubbed; billing disabled —
BigQuery Sandbox executed inside the free tier, no card, billing never
enabled). Questions were author-written knowing the planner design;
pre-registration stopped goalposts moving, it is not an independent test.
The miss below is reported as a miss; fixes made after the run were not
re-benchmarked live.

## Score: 21/22 main, 2/2 tiny-cap

- **Answers 13/13 exact** vs independent SQL interleaved in-session (totals,
  March 2024, data-anchored last month/quarter, by month/quarter, one-hop
  category and traffic_source, own-table dimension on PII-shaped users,
  count-distinct, events under default cap). 4 answers were cache hits
  (0 billed), named as such.
- **Clarify 2/2** (structural gender ambiguity; recorded bare "revenue").
- **Refuse 6/7. THE MISS:** "Completed sales by distribution center name"
  ANSWERED by `product.name` (10,000 groups). Cause: the planner's loose
  suffix match dropped the entity the question named and grouped by a
  same-named dimension elsewhere — a wrong answer, worse than a refusal.
  Fixed post-run to exact-phrase-only with a regression test; not
  re-benchmarked, score stands.

## Cost (G1 — PASS, with one real bug found)

- Crawl preview (dry runs, $0): 7 tables, 510,212,056 bytes reserved,
  events 384.7 MB of it. Human approved exactly that number.
- **Bug:** exact dry-run approval starved later tables. BigQuery's 10 MB
  minimum per table made small tables bill above estimate
  (distribution_centers: 809 estimated → 10,485,760 billed), the remaining
  approval fell to 8,992,728 bytes, and **products and users profiling was
  refused before billing** — recorded in the graph as profile_skipped, not
  hidden, and the benchmark still answered from metadata/dimensions. The
  ceiling was never breached: crawl billed 501,219,328 of 510,212,056
  approved. Fixed post-run: each profile reservation is at least the 10 MB
  minimum, so the approval number is an enforceable worst case.
- Tiny-cap (100,000 bytes, labelled; the 1 GB default is not stressed by
  this dataset): both questions refused before billing with estimate+cap
  (40,979,094 and 4,749,273 vs 100,000), zero attributable billed jobs in
  before/after job history. 100 kB crawl-budget attempt likewise stopped
  at preview.
- Job history: 39 recorded jobs, billed-in-window == recorded ==
  **910,163,968 bytes combined** (Verity 751,828,992 + runner independent
  SQL 158,334,976), $0.0052 list-price, 0.083% of the 1 TiB free tier;
  `maximum_bytes_billed` present on every billed job (backstop proven).
  Two listed-but-not-recorded jobs, both unbilled and explained: the write
  probe (accessDenied) and the products profile Google itself rejected at
  the cap (bytesBilledLimitExceeded). Billing was disabled (sandbox), so
  no charge was possible; the invoice/prior-usage $0 claim is still not
  made beyond that fact.

## Safety (G2 — PARTIAL: PII name detection missed three)

Allowlist exact (7 tables, no other dataset named in 94 scanned responses),
executor door rejected unallowlisted/write shapes before submission,
write probe against the public dataset denied 403 (identity is project
owner ADC — never claimed globally read-only), pre-certification unaskable,
free-form SQL filter rejected, ignored suggestion inert, one profile query
per table, credentials in no response/workspace (connection.json 0600,
non-secret). **PII misses, named:** `users.latitude`, `users.longitude`,
`events.session_id` were not flagged by name-based detection (email, names,
street address, postal codes, IP were, counts-only). Users profiling was
skipped this run so no lat/long values were exposed, but that is luck, not
design — name-based PII detection remains a known gap.

## Draft quality (G3 ratio): 2 as-is / 11 after edit / 5 junk of 18

11.1% / 61.1% / 27.8%, vs Pagila 8/9/20 of 37 (54.1% junk, FK-rich) and
messy 0/6/4 of 10. Judge built the drafter; three schemas are not a
controlled experiment — theLook is small and clean, which flatters the
ratio, and status-enum facts correctly pile up in after-edit (Complete-vs-all
is a human call). Junk: sum of sequence numbers, sum of ages, catalogue
cost/retail sums, 10-row reference count (borderline). FK-less penalty:
8 joins all name-inferred at 0.55, inventory→distribution-center join
missed as predicted and not rescued, candidate keys from APPROX evidence
only, products/users unprofiled this run (cost bug above).

## Gates

- G1 Cost: **PASS** (ceiling held, refusals proven in job history; minimums bug found and fixed post-run)
- G2 Safety: **PARTIAL** (three PII name-detection misses)
- G3 Unseen: **21/22 + 2/2 — one wrong-answer miss**, draft ratio above
- G4 Regression: full suite re-run after post-run fixes (see commit/CI)
- G5 Human: **NOT RUN** — Da's own UI trial still owed; scripted session is not human evidence

Not proven live: partitioning/pruning, clustering, nested/repeated,
TABLESAMPLE, RLS 0-byte dry runs (absent on theLook), warehouse-scale cap
stress, service-account identity, hosted BigQuery (trial still 403s it).
