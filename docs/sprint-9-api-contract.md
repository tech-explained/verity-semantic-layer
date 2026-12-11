# Sprint 9 — BigQuery API contract (backend → UI)

Exact shapes as implemented and fake-client tested
(`packages/connectors/test_bigquery.py`, 165 checks). No live GCP has been
touched yet: byte numbers below are synthetic examples, field names and types
are real. Auth is Application Default Credentials on the server — **there are
no credential fields anywhere in this API**, unknown fields are a 422, and a
`dsn`/`path` sent with `type:"bigquery"` is refused out loud.

Trial mode: every BigQuery shape below is **403** (`trial_forbidden`), and a
BigQuery workspace on disk is invisible/unreachable. The hosted trial is not
extended. The UI should not offer BigQuery in trial mode at all.

The executor door is read-only in its own right, not just by "no endpoint
accepts raw SQL" (the benchmark lane probed it directly and it submitted
whatever it was handed; fixed same sprint). Before the dry run — zero client
calls on refusal — `validate_query` enforces: exactly one statement (one
trailing semicolon allowed), `SELECT` or `WITH ... SELECT` only, no bare
DML/DDL/scripting keyword anywhere, no table-valued function except
`UNNEST`, and, on an allowlisted executor (every product path, via
`executor_for_spec`), every table in a FROM/JOIN/comma-join position is a CTE
in scope or a fully-qualified `project.dataset.table` — or
`project.dataset.INFORMATION_SCHEMA.<view>` — inside the workspace's data
project and datasets. Unqualified and two-part references are refused (their
project would be the billing default), as is any dotted backticked path
pointing outside, in any position. Refusals raise `BigQuerySafetyError`
(a `ValueError`); compiler output never trips it, so no API shape changes —
a hypothetical trip surfaces through the existing refuse/422 sentences,
never as a billed query.

## The flow the UI should build

1. Connect form (projects, datasets, location, budget fields with defaults
   visible) → `POST /v1/connections/preview` → show per-table price + total.
2. Human approves → `POST /v1/connections` with
   `approved_crawl_budget_bytes` = the preview's `total_reserved_bytes`
   (or a higher deliberate number, up to `crawl_budget_bytes`). The server
   **re-prices**; if the data grew since the preview it returns 422 with a
   fresh `crawl_preview` inside — re-render the approval step from that,
   don't just toast an error.
3. Review/edit/preview/certify exactly as Sprint 8; previews and answers now
   carry `cost` + `warnings`, and over-cap is its own state
   (`status:"cost_refusal"`, HTTP 200 — it is an answer, not an error).
4. Raising a budget is `PATCH /v1/workspaces/{id}/caps`, deliberate and
   audited. A question never raises its own budget; don't build a
   "retry with bigger cap" button that hides that decision.

Defaults: `per_query_cap_bytes` 1,000,000,000 (1 GB),
`crawl_budget_bytes` 10,000,000,000 (10 GB), `location` `"US"`,
`data_project` defaults to `billing_project`. Bytes are decimal in display
copy from the backend ("4.20 GB"); USD is $6.25/TiB — every cost object
carries `pricing_basis` saying so, including the free first 1 TiB/month, so
the UI never has to hard-code pricing claims. Show USD as "list-price
equivalent", not "you were charged".

## `POST /v1/connections/preview`

Request (`name` optional here; `type` defaults to `"bigquery"`):

```json
{
  "type": "bigquery",
  "billing_project": "my-personal-proj",
  "data_project": "bigquery-public-data",
  "datasets": ["some_dataset"],
  "location": "US",
  "per_query_cap_bytes": 1000000000,
  "crawl_budget_bytes": 10000000000
}
```

`datasets` is a required explicit allowlist. `schemas` is accepted as an
alias if `datasets` is absent. Response 200 — dry runs only, no workspace
created, nothing billed:

```json
{
  "type": "bigquery",
  "billing_project": "my-personal-proj",
  "data_project": "bigquery-public-data",
  "datasets": ["some_dataset"],
  "location": "US",
  "per_query_cap_bytes": 1000000000,
  "crawl_budget_bytes": 10000000000,
  "tables": [
    {
      "qualified_name": "bigquery-public-data.some_dataset.sales",
      "dataset": "some_dataset", "name": "sales",
      "kind": "table",                  // table|view|materialized_view|external|snapshot
      "row_count": 1000,                // null for views
      "size_bytes": 50000000,           // null when metadata has none
      "partitioning": {"kind": "time", "type": "DAY", "field": "created_at",
                       "ingestion_time": false, "require_partition_filter": false},
      "clustering_fields": ["shop_id"],
      "columns": [{"name": "id", "type": "INT64", "nullable": false,
                   "nested": false, "repeated": false, "pii_suspected": false}],
      "profile": {
        "action": "profile",            // or "skip"
        "basis": "full",                // full|tablesample|null
        "sample_percent": null,         // number when tablesample
        "estimated_bytes": 40000000,    // null when unknown (0-byte dry run)
        "estimate_unknown": false,
        "reserved_bytes": 40000000,     // estimate, or full per-query cap if unknown; 0 if skipped
        "estimated_usd": 0.000227,
        "skip_reason": null,            // human sentence when action=skip
        "sql": "SELECT ... "            // the exact one profile query, or null
      }
    }
  ],
  "table_count": 3,
  "profile_query_count": 3,
  "total_estimated_bytes": 80000000,    // known estimates only
  "total_reserved_bytes": 80000000,     // ← the number to approve
  "unknown_estimate_count": 0,
  "estimated_usd": 0.000455,
  "estimated_usd_basis": "total_reserved_bytes (...)",
  "within_crawl_budget": true,
  "currency": "USD",
  "pricing_basis": "$6.25 per TiB scanned ...",
  "crawl_notes": ["..."],
  "approval_required": true,
  "note": "dry runs only — no workspace created, nothing billed. ..."
}
```

Skipped tables are normal and must be visible, with `skip_reason` (over the
per-query cap even sampled, requires a partition filter, empty, external,
dry-run/permission failure). `estimate_unknown:true` means BigQuery dry-ran
0 bytes (e.g. row-level security): display "unknown — capped at 1 GB", never
"free".

Non-BigQuery `type` → 422 (Postgres/SQLite crawls aren't priced by the byte).

## `POST /v1/connections` (type bigquery)

Same fields plus required `name` and `approved_crawl_budget_bytes`
(`include_samples` is accepted and ignored-with-a-note: BigQuery sample
values are never fetched).

Success 200: the Sprint 7/8 workspace shape, plus `crawl_cost`:

```json
{
  "id": "shop-bq-a1b2c3", "name": "shop bq",
  "connection": {"type": "bigquery", "billing_project": "...", "data_project": "...",
                 "datasets": ["..."], "location": "US",
                 "per_query_cap_bytes": 1000000000, "crawl_budget_bytes": 10000000000,
                 "dsn": null},
  "connection_test": {"ok": true, "can_write": null, "note": "BigQuery via Application Default Credentials; write access not probed ..."},
  "schemas": ["some_dataset"], "crawl_notes": ["..."],
  "tables": ["bigquery-public-data.some_dataset.sales"],
  "crawl_cost": { "...cost object, below...": null,
                  "approved_crawl_budget_bytes": 80000000,
                  "crawl_budget_bytes": 10000000000,
                  "total_reserved_bytes": 80000000 },
  "draft_counts": {"entities": 3, "joins": 1, "metrics": 5},
  "avg_confidence": 0.71, "review_queue_count": 9
}
```

`can_write` is `null`, honestly: write access is not probed (probing means
attempting a write). Don't render null as "read-only ✓" — render the note.

Refusals, HTTP 422, both carrying the server's fresh preview:

```json
{"error": "crawl_approval_required", "detail": "a BigQuery crawl needs budget approval first: this one prices at up to 80.0 MB (3 profile queries). ...", "crawl_preview": { "...preview shape...": null }}
{"error": "crawl_budget_exceeded",  "detail": "re-priced on the server: this crawl would scan up to 80.0 MB, over what was approved (10.0 MB). Nothing was crawled or billed. ...", "crawl_preview": { "...": null }}
```

Approval cannot outvote `crawl_budget_bytes`; the ceiling is the smaller.
During the crawl each profile query is additionally clamped to the budget
that remains, so actual billed cannot pass the ceiling.

## The cost object (answers, previews, crawl, audit)

```json
{
  "currency": "USD",
  "pricing_basis": "$6.25 per TiB scanned (BigQuery on-demand, US, checked 2026-12-11). The first 1 TiB/month per billing account is free, so USD figures are list-price equivalents, not necessarily charges; a 10 MB minimum per table referenced may make tiny queries bill slightly more than the dry-run estimate. LIMIT does not reduce scan cost; cached and failed queries are free.",
  "per_query_cap_bytes": 1000000000,
  "query_count": 2,
  "estimated_bytes": 25000000,          // sum of known dry-run estimates; null if none known
  "estimate_unknown": false,
  "actual_bytes_billed": 25000000,      // null when nothing executed
  "actual_bytes_processed": 25000000,
  "estimated_usd": 0.000142,
  "estimated_usd_basis": "actual_bytes_billed",   // or "dry_run_estimate"
  "queries": [
    {"purpose": "time anchor",          // time anchor|answer query|draft preview|profile <table>
     "status": "executed",              // executed|refused|priced
     "sql": "SELECT MAX(t0.`created_at`) AS anchor FROM `...` AS t0",
     "dry_run": true,
     "dry_run_bytes_processed": 5000000,
     "estimated_bytes": 5000000, "estimate_unknown": false,
     "estimated_usd": 0.000028,
     "max_bytes_billed": 1000000000, "per_query_cap_bytes": 1000000000,
     "actual_bytes_billed": 5000000, "actual_bytes_processed": 5000000,
     "actual_usd_estimate": 0.000028,
     "cache_hit": false, "job_id": "job-…", "location": "US",
     "currency": "USD", "pricing_basis": "..."}
  ]
}
```

An Ask with a relative period ("last month") is **two** queries — the anchor
probe bills too, and `query_count`/`queries` say so. The headline number for
an answer is `actual_bytes_billed` (+ `estimated_usd`); `cache_hit:true`
queries bill 0. Non-BigQuery answers/previews carry `"cost": null` and
`"warnings": []`, so the UI can read the fields unconditionally.

## Ask — `POST /v1/workspaces/{id}/ask`

Unchanged request. Success adds `cost` and `warnings` (e.g.
`"cost warning: … is partitioned on created_at and this query has no filter
on it, so it scans every partition (still priced and capped before it
runs)."`). Governance refusals/clarifications also carry `cost` when an
anchor probe already billed bytes, else null.

Over cap — HTTP 200, first-class, **no `lineage`/`truncated` keys**:

```json
{
  "query_id": "a1b2c3d4",
  "status": "cost_refusal",
  "question": "sum sales amount",
  "answer": "Refused before billing: this answer query would scan 4.20 GB; the cap is 1.00 GB. Narrow it (a time filter prunes partitions) or have the workspace certifier raise the cap — the question never raises its own budget.",
  "definitions": [{"name": "sum_sales_amount", "version": 1, "label": "...", "description": "..."}],
  "sql": "SELECT SUM(t0.`amount`) AS `sum_sales_amount` FROM `...` AS t0 ...",
  "chart": null, "rows": [],
  "cost": { "...cost object; the refused query is in queries[] with status refused...": null },
  "refusal": {"kind": "over_cap", "reason": "…same sentence…",
              "estimated_bytes": 4200000000, "estimate_unknown": false,
              "estimated_usd": 0.02387, "cap_bytes": 1000000000,
              "per_query_cap_bytes": 1000000000, "purpose": "answer query"},
  "warnings": ["cost warning: ..."]
}
```

`refusal.purpose` can be `"time anchor"` (the probe itself was too expensive;
Verity refuses rather than guessing a period) and `kind` can be
`"budget_exhausted"`. An unknown-estimate query that BigQuery itself rejects
at `maximum_bytes_billed` is also `cost_refusal`, with the required bytes
filled in when BigQuery names them. Nothing in any of these paths executed
the refused query — the tests count executions.

## Draft preview — `POST /v1/workspaces/{id}/objects/metric/{name}/preview`

Unchanged request (`{"dimension": "month"|"entity.dim"|null}`). Success adds
`"status":"ok"`, `cost`, `warnings` (a preview reads all time, so a
partitioned metric warns every time — that's the point). Over cap: HTTP 200

```json
{"status": "cost_refusal", "sql": "...", "rows": [], "row_count": 0,
 "truncated": false, "cost": {"...": null}, "refusal": {"...": null},
 "warnings": ["..."], "answer": "Refused before billing: ...",
 "note": "refused before billing — the dry-run estimate is in cost/refusal"}
```

## Caps — `PATCH /v1/workspaces/{id}/caps`

```json
{"per_query_cap_bytes": 2000000000, "crawl_budget_bytes": 20000000000, "editor": "da"}
```

At least one cap; positive integers; unknown fields 422. Returns
`{workspace, connection, action:"caps_changed", by, before:{...}, after:{...}, at}`
and appends the same to the workspace audit log. Non-BigQuery workspace →
422. Note: there is no re-crawl endpoint in Sprint 9, so `crawl_budget_bytes`
here is stored policy; `per_query_cap_bytes` takes effect on the next query.

## Draft objects: new fields the review UI can show

- Metric: `time_dimension_type` (`TIMESTAMP|DATE|DATETIME|…`, server-set from
  the crawl and refreshed when `time_dimension` is edited — never send it),
  `partition_column`, `partition_require_filter`, `warnings: [..]` when the
  table is partitioned.
- Entity: `primary_key_candidate: true`, `candidate_keys: [qualified…]`,
  `candidate_key_evidence` ("approx distinct 1,000 ≈ 1,000 profiled rows, 0
  nulls (full basis) — candidate only, BigQuery enforces no PK"),
  `partitioning`, `clustering_fields`. Candidate keys must never render as
  "PK" without the word candidate.
- Join evidence names candidate target keys; name-inferred joins stay 0.55.
- `GET .../objects/metric/{name}` detail adds `partitioning`,
  `clustering_fields`, `profile_basis` (`{basis, sample_percent,
  profiled_rows, note}`) and `profile_skipped` for the metric's table.
- Qualified names are `data_project.dataset.table.column` everywhere
  (filters, time_dimension, exprs) — the Sprint 8 edit API works unchanged.

## Errors

| Case | HTTP | Body |
|---|---|---|
| Invalid config (bad project/dataset/cap, credentials sent, no allowlist) | 422 | `{"error":"blocked","detail":"…"}` |
| Unknown request field / wrong types | 422 | FastAPI `{"detail":[…]}` |
| Crawl unapproved / over budget | 422 | `{"error":"crawl_approval_required"\|"crawl_budget_exceeded","detail":"…","crawl_preview":{…}}` |
| GCP unreachable / no ADC / permission at connect or preview | 400 | `{"detail":"connection failed: <Type>: …"}` |
| BigQuery unreachable at Ask time | 200 | `status:"refuse"`, sentence naming ADC, nothing billed |
| Over-cap ask/preview | 200 | `status:"cost_refusal"` (above) |
| Trial mode, any BigQuery shape | 403 | `{"error":"trial_forbidden","detail":"…"}` |

## For the benchmark lane (not UI)

Independent SQL must go through the same door or the bytes report is fiction:

```python
from packages.connectors.bigquery import executor_for_spec, summarize_costs
ex = executor_for_spec(connection_spec)          # caps + table allowlist from the workspace
cols, rows, truncated, cost = ex.execute(sql, purpose="independent check")
# ex.history is every query, executed and refused; summarize_costs(ex.history, ex.per_query_cap_bytes)
```

Building `BigQueryExecutor` directly (the runner does, for
`use_query_cache=False`) must pass `data_project=..., datasets=[...]` too —
without them only statement safety applies, and half an allowlist is refused
at construction. Independent SQL must therefore be one SELECT with
fully-qualified allowlisted tables; CTEs, joins, subqueries, `UNNEST`,
`EXTRACT`, windows and keyword-bearing string literals all pass.

Live smoke (owner-run, skipped by default): `packages/connectors/test_bigquery_live.py`.

## Honest limits (backend, Sprint 9)

- No live GCP verification yet — fake client + real library signature checks
  only. First live run may surface API-shape surprises; the smoke script is
  where they should surface.
- The safety door is a tokenizer-lite, not a GoogleSQL parser (the google
  client ships none, and no heavy parsing dependency was added for one door).
  Strings/comments/backticked names tokenize properly, but the tradeoffs are
  deliberate and fail closed: a bare unquoted DML keyword as a column name is
  refused (backtick it, as the compiler does), a dotted backticked path with
  2+ dots must start inside the allowlist (so an unqualified struct path like
  `` `a.b.c` `` is refused), table-valued functions other than `UNNEST` are
  refused, and dataset ids match exactly (case-sensitive, as BigQuery treats
  them; project ids compare case-insensitively).
- Derived/ratio metrics still refuse (so no `SAFE_DIVIDE` is emitted yet),
  one metric / one dimension / one hop, as Sprint 8.
- Profiling does not partition-prune: require-partition-filter tables are
  structure-only, large tables TABLESAMPLE (distinct/enum numbers describe
  the sample) or skip. `APPROX_*` profile numbers are approximate and
  labelled; a rare enum value can be missed, which then blocks filtering on
  it at edit time until re-crawl/manual definition work exists.
- Unenforced PK/FK table constraints are not read; sharded `table_YYYYMMDD`
  sets crawl as many tables; external/snapshot tables are metadata-only;
  domain-scoped legacy project ids are refused; ingestion-time partitioning
  (`_PARTITIONTIME`) is recorded in metadata but not modelled as a column,
  so those tables get no partition cost warning yet.
- Timestamps compile in UTC. A business timezone is a certified-definition
  decision nobody has made yet, so the compiler does not invent one.
- Query cache is on for execution (dry runs always uncached): a cached answer
  legitimately bills 0 and says `cache_hit:true`.
- `connection.json` is still a local 0600 file — but for BigQuery it holds
  no secret at all, only projects/datasets/location/caps.
