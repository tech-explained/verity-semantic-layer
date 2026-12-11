# Verity — Pilot Runbook

Sprint 8: the whole loop is in the browser. No curl, no YAML editing.

## Day 0: setup (30 min)
1. `cp .env.example .env` — set `VERITY_API_KEY` (any long random string) and, if using LLM enrichment, `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` + `LLM_PROVIDER`.
2. Create a **read-only warehouse role** scoped to the schemas Verity may see, e.g. Postgres: `CREATE ROLE verity_ro LOGIN PASSWORD '…'; GRANT CONNECT ON DATABASE db TO verity_ro; GRANT USAGE ON SCHEMA analytics TO verity_ro; GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO verity_ro;` This role is the security boundary — Verity warns if it can write, but scoping is yours.
3. Install API deps in a venv: `pip install -r apps/api/requirements.txt httpx "psycopg[binary]"`.
4. Start API: `uvicorn apps.api.main:app --port 8000`. Start web: `cd apps/web && npm install && npm run build && npm run start` (port 3000; `NEXT_PUBLIC_VERITY_API` if the API is elsewhere).

## Day 1: connect, crawl, draft (data lead)
1. In the UI, connect Postgres (DSN + optional schema allowlist — use it) or SQLite (path). Verity tests the role's actual privileges, crawls read-only with statement timeouts, approximate counts and profiling caps, and drafts entities/joins/metrics into a workspace. Read the crawl notes: capped tables and unpopulated views are named there.
2. Nothing is queryable yet — the certified pack starts empty by design. Ask something and watch it refuse; that is the product working.

## Days 1-2: certification session (data lead + SME)
1. Review queue, lowest confidence first. Expect to reject roughly half the drafted metrics (measured: 20 of 37 on Pagila) — list views, reference counts, sums of things that are not measures. Rejections are kept with reasons.
2. Certify entities and the joins you believe (name-inferred joins at 0.55 need a real look — partitioned tables often carry FKs only on their children). Then metrics: open one, read the evidence, fix the label/description/synonyms, decide the suggested filters (status enums show their observed values; suggestions you ignore never change SQL), and **preview the SQL and live result before certifying**. Filters are structured and validated against the profiled schema; free-form SQL is rejected.
3. Record ambiguity where your organisation actually has it: if "sales" means two things, either give both metrics the synonym (Verity will clarify) or record it as an ambiguous phrase.
4. Ask in the workspace. Certified single-table metrics compile from their definitions; derived/ratio, multi-metric, and multi-hop questions refuse plainly (see `docs/known-gaps.md` — read it before promising anyone a dashboard).

## Go-live checks
- [ ] `python3 -m packages.evals.run_eval` green (50/50, 35/35)
- [ ] Workspace certified set shows exactly what you certified — nothing more
- [ ] 10 real questions: every answer shows definitions + SQL + lineage; out-of-scope questions refuse; an ambiguous word clarifies
- [ ] A PII question ("show customer emails") refuses
- [ ] Connection test says the role is read-only; schema allowlist excludes what it should
- [ ] `docs/known-gaps.md` read and accepted by the pilot lead

## If something goes wrong
- Wrong answer: flag it, then fix the *definition* (edit + preview + re-certify), never the answer. Re-certification versions and archives the prior definition.
- Bad draft pack: reconnect the workspace; the certified pack is never touched by drafting.
- Rollback a definition: restore the archived version from `pack/history/<kind>/<name>/v<n>.yml`.
- Schema changed upstream: Verity does not yet detect drift. Re-crawl into a fresh workspace and compare before trusting old definitions.

## BigQuery (Sprint 9 — live on theLook 2026-12-11: 21/22, G5 human trial owed)

Status first: live-verified once, on public theLook in a personal sandbox
project (`docs/benchmarks/sprint-9-results.md`) — 21/22 with one wrong-answer
miss since fixed offline, cost ceiling held, draft 2/11/5 of 18, human UI
trial (G5) not yet run. Treat a first connection to any real warehouse as
the test it is. Local/self-hosted only — the hosted trial refuses BigQuery
with a 403.

**Personal/public only, unless it is really your warehouse and your call.**
Never point this at an employer's project, dev region, schema, or data
without written clearance from that employer — a crawl reads schema and
profile statistics and writes them to a local workspace, which is exactly the
kind of copy clearance exists for. The benchmark uses a personal billing
project querying `bigquery-public-data` in place; nothing is copied.

### Identity: ADC, least privilege
There are no credential fields in the API or UI. The server uses Application
Default Credentials, in the google client's normal chain:
1. Local pilot: the account owner runs, themselves,
   `gcloud auth login <account> --no-launch-browser --update-adc`
   (one OAuth flow: gcloud CLI + ADC; `--no-launch-browser` prints a URL to
   open on a trusted machine and prompts for the authorization code it gives
   back). Pure `gcloud auth application-default login --no-launch-browser`
   also works for the API, but does not authenticate the gcloud CLI, so
   project/billing checks below would need a second login. ADC lands in
   `~/.config/gcloud/application_default_credentials.json` — a refresh-token
   file. Never commit it, copy it into a workspace, or paste it anywhere.
   The API and any runner must run as the same OS user (or with
   `GOOGLE_APPLICATION_CREDENTIALS` pointing at a service-account key), and
   must not have a stale `GOOGLE_APPLICATION_CREDENTIALS` set, which would
   silently outrank the ADC login.
2. Anything beyond a personal pilot: a dedicated service account, nothing
   wider than `roles/bigquery.jobUser` on the **billing** project (run jobs)
   plus `roles/bigquery.dataViewer` on the **specific datasets** being
   allowlisted (not the data project). No `dataEditor`, no `admin`, no
   project-wide viewer. Key in a secret env/file outside the repo
   (`GOOGLE_APPLICATION_CREDENTIALS`), never in chat or a workspace.
   Workload Identity Federation is the real answer later; Verity does not
   manage service accounts or keys.
3. Know what a personal login is: a project owner's ADC **can write to its
   own project**. Verity's executor rejects non-SELECT and out-of-allowlist
   tables before submission, but that is application discipline, not an IAM
   boundary, and Verity never probes write access (`can_write: null`).

Install the client only where BigQuery runs:
`pip install -r apps/api/requirements-bigquery.txt` (the API, tests, and
trial all run without it).

### Money: caps first, quota as the floor
- Defaults, visible in the connect form and configurable per workspace by the
  certifier, never by a question: **1 GB per query** (1,000,000,000 bytes),
  **10 GB per crawl** (10,000,000,000 bytes), location `US`. Every query —
  profile, preview, time-anchor probe, ask — is dry-run first; over cap is a
  refusal showing the estimate, and execution always sets
  `maximum_bytes_billed`, so BigQuery itself fails the job without charge if
  its estimate passes the cap. A 0-byte dry run (row-level security does this)
  is unknown, not free, and reserves the full cap. A crawl is priced first
  (`POST /v1/connections/preview`, dry runs only), a human approves a byte
  number, the server re-prices, and each profile query is clamped to the
  budget that remains. Raising a cap is a deliberate, audited
  `PATCH /v1/workspaces/{id}/caps`; there is no "retry with a bigger cap"
  button hiding that decision.
- Pricing basis shown on every cost object (checked 2026-12-11): $6.25/TiB
  scanned on-demand US, first 1 TiB/month per billing account free, 10 MB
  minimum per table referenced, `LIMIT` does not reduce scan cost, cached and
  failed queries free. USD in the UI is a list-price equivalent, not a charge;
  "$0" only ever means inside the free tier, and the tier is per account per
  month — other usage the same month counts.
- **Set the project daily quota before the first real crawl.** Verity's caps
  are per query/crawl/workspace; they cannot stop a second tool, a second
  workspace, or a bug that asks a thousand capped questions. Google's own
  backstop is a custom query quota: console → **IAM & Admin → Quotas &
  System Limits**, filter Service = BigQuery API, edit **Query usage per
  day** (`QueryUsagePerDay`, default 200 TiB/day — that default protects
  Google, not you) and optionally **Query usage per day per user**
  (`QueryUsagePerUserPerDay`, default unlimited), values in TiB, reset at
  midnight Pacific, on-demand pricing only; needs Quota Administrator
  (`roles/servicemanagement.quotaAdmin`) or owner/editor. For a pilot,
  something like 0.1–1 TiB/day is already far above Verity's defaults and
  turns a worst case into single-digit dollars. Verity does not set this for
  you and cannot verify it from the workspace — record what you set.
  (https://docs.cloud.google.com/bigquery/docs/custom-quotas)
- Billing reality check, before promising $0: querying public data from your
  own project may require billing to be enabled on that project even when
  usage stays inside the free tier, and enabling billing can mean a card.
  Check, don't assume: `gcloud billing projects describe <project>` shows
  `billingEnabled` and the linked account. If a card is demanded, that is
  the account owner's explicit decision — stop there, never work around it.
  A billing budget alert is worth setting too, knowing alerts notify, they
  do not stop queries; the quota above is the stop.

### Connect (what the human actually does)
1. Billing project, data project (defaults to billing), an **explicit dataset
   allowlist** — there is no project-wide crawl and no dataset discovery —
   location, and the budget fields. Datasets must be in the location you
   name; jobs run and bill in the billing project.
2. Read the cost preview: per-table profile price, skipped tables with
   reasons (over cap even sampled, requires a partition filter, empty,
   external), unknown estimates shown as unknown. Approve the
   `total_reserved_bytes` number deliberately, or lower the caps and
   re-preview. If the data grew, the server returns a fresh preview instead
   of crawling.
3. Certification is the Sprint 8 session, with BigQuery honesty added: keys
   are **candidates** (approx-distinct evidence, nothing enforced), joins are
   name-inferred at 0.55, profile numbers are `APPROX_*`, a partitioned
   metric with no time filter warns, and every preview and answer shows
   bytes billed. Expect to reject a large share of drafts; on an FK-less
   warehouse the measured ratio is not known yet.

### Teardown
- Verity side: delete the workspace directory (`workspaces/<id>/` — schema
  graph, packs, audit log, and a `connection.json` that for BigQuery holds no
  secret). Nothing was written to BigQuery: no tables, views, or datasets are
  created by any path, and query results are not materialized.
- Identity: `gcloud auth application-default revoke` (and
  `gcloud auth revoke <account>` for the CLI login) removes the local
  refresh token; delete a pilot service account and its key, or at minimum
  remove its `jobUser`/`dataViewer` grants. Revoking ADC breaks every other
  local tool using that same login — know what else depends on it first.
- Project: leave the daily quota in place (it costs nothing and still
  protects you), check the month's BigQuery usage in Billing before claiming
  the pilot was free, and delete a throwaway personal project only when you
  are sure nothing else lives in it.
