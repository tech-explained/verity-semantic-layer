# Verity — Known Gaps (disclosed to pilot users, per spec §10)

Updated Sprint 8 (2026-12-10). Benchmark evidence: `docs/benchmarks/sprint-8-results.md`.

**Security/identity**
- No SSO/SAML or SCIM. Auth is a single optional API key (`VERITY_API_KEY`) + two roles by convention. Single-tenant only.
- Row-level security per end-user group is NOT enforced; the warehouse credential is the security boundary. Use a read-only role scoped to the schemas you mean to expose — Verity warns if the role can write, but does not block.
- Workspace DSNs are stored in a local `connection.json` (mode 0600, gitignored, never returned by any endpoint). Production must replace this with a secret-manager reference.
- PII detection is name-based profiling, not content scanning. A column called `notes` full of emails will not be flagged, and a bare `name` column is deliberately not PII (category names are not people) — so `include_samples=True` on a view like Pagila's `customer_list` would sample real person names. Samples are off by default; leave them off on people data. Low-cardinality non-PII columns expose their observed values to reviewers (that is what makes filter suggestions useful); PII-suspected columns never do.

**Query coverage — the biggest gap**
- The generic compiler handles ONE certified single-table metric (sum/count/count_distinct/avg/min/max, structured filters, time grains, one-hop certified-join dimensions). **Derived/ratio metrics, multi-metric questions, and multi-hop dimensions refuse in real workspaces.** The demo pack answers those shapes only through a quarantined demo registry compiler (`packages/demo/`) — do not mistake the demo for workspace capability.
- The planner is deterministic phrase matching over certified labels/synonyms. A question phrased outside the certified vocabulary refuses, however reasonable it is. There is no LLM planner yet, and no filter-in-question support ("revenue for web orders" will not add a channel filter — filters live in definitions).
- One grouping dimension per question. No top-N, no comparisons between periods, no cohort logic.

**Draft quality (measured, Sprint 8)**
- Pagila: 8 of 37 drafted metrics certifiable as-is, 9 after edit, 20 junk (list-view and reference counts, sums of lengths/durations/flags/catalogue prices, an unpopulated materialized view). Messy fixture: 0 / 6 / 4 of 10. Expect to reject half the queue. `*_ref`-style keys are not recognised as keys yet; views are drafted like tables.
- Join inference without FKs is naming-convention only (0.55 confidence) and needs human confirmation. No join is proposed for `customer_ref`-style columns at all — correctly, a metric that needs that join refuses until someone models it.
- The benchmark questions were pre-registered but author-written; there has been no independent or human trial yet. G4 timing was scripted through the UI's endpoints, not a person with a stopwatch.

**Connectors**
- Postgres and SQLite are real (schema allowlist, views, partitions marked, approximate counts, profiling caps, statement timeouts, read-only transactions). BigQuery is crawl/profile-complete but verified with a fake client only, with no workspace/Ask execution and no profiling caps. No Snowflake.
- Profiling caps mean very large tables get counts and structure, not distinct/enum profiles — suggestions and dimensions will be thinner there, and the graph says so (`profile_skipped`).
- LLM enrichment needs an API key; without one, drafting is deterministic (fully functional, plainer labels).

**Platform**
- No BI-tool embedding (Tableau/Looker), no MCP server, no scheduled re-crawl or drift detection — if the warehouse schema changes, certified definitions are not re-validated automatically.
- Audit logs are append-only JSONL files, not a tamper-evident store.
- The web UI was verified over HTTP (built app, live API, all routes) but not driven in a real browser by a human in Sprint 8.

**What is NOT a gap**
- Governance: only certified definitions are queryable, previews certify nothing, ignored suggestions cannot change SQL, free-form SQL filters are rejected, every answer carries definitions (name+version) + SQL + lineage, out-of-scope questions refuse, ambiguity clarifies, fan-out dimensions recorded on a definition are blocked. The product query path contains no warehouse-specific identifiers (CI greps for them), the demo golden set runs 50/50 through the pack-driven path, and the pre-registered unseen-warehouse benchmark passed 21/21 (Pagila) and 14/14 (messy fixture) with values exact against independent SQL.
