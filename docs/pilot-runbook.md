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
