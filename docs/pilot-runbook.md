# Verity — Pilot Runbook

## Day 0: setup (30 min)
1. `cp .env.example .env` — set `VERITY_API_KEY` (any long random string) and, if using LLM enrichment, `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` + `LLM_PROVIDER`.
2. `docker compose -f infra/docker-compose.yml up -d` (Postgres, Redis, Cube).
3. Install API deps in a venv: `pip install -r apps/api/requirements.txt httpx`.
4. Start API: `uvicorn apps.api.main:app --port 8000`. Start web: `cd apps/web && npm install && npm run dev` (port 3000).

## Day 1: connect, crawl, draft (data lead, ~1 hour)
1. Connect your warehouse in one call (Sprint 7): `POST /v1/connections` with `{"name": "prod", "type": "postgres", "dsn": "postgresql://readonly@host:5432/db"}` (or `"type": "sqlite", "path": "..."`). It tests the connection (and reports whether the role can write — use a read-only role), crawls the schema, and drafts a semantic layer into `workspaces/<id>/`. You get back draft counts and the review-queue size. Needs `pip install "psycopg[binary]"` for Postgres.
2. Nothing is queryable yet — the workspace's certified pack starts empty by design.

## Days 1-2: certification session (data lead + SME, target < 2 hours for ~17 drafts)
1. Review queue for your workspace: `GET /v1/workspaces/{id}/review-queue` — lowest confidence first. (The `/review` UI covers the demo pack; workspace queues are API-driven for now.)
2. Certify entities first (metric validation needs known tables), then metrics: `POST /v1/workspaces/{id}/review-queue/{kind}/{name}/certify`. Fix labels/filters in the draft YAML before certifying where needed — a draft like `sum_payments_amount` counts *all* payments until a certifier adds the status filter and a business name. Certification is versioned; re-certifying archives the previous version.
3. Ask: `POST /v1/workspaces/{id}/ask` — certified single-table metrics compile generically from their YAML (Postgres dialect when the connection is Postgres); out-of-scope questions refuse.

## Go-live checks
- [ ] `python3 -m packages.evals.run_eval` green on the demo pack
- [ ] `GET /v1/metrics` shows exactly the certified set — nothing more
- [ ] Ask 10 real questions; every answer shows definitions + SQL; out-of-scope questions refuse
- [ ] `GET /v1/audit` shows the session's queries and certification actions
- [ ] Known-gaps doc (docs/known-gaps.md) read and accepted by the pilot lead

## If something goes wrong
- Wrong answer: flag it in the Ask UI / `POST /v1/queries/{id}/flag`. Fix the *definition* (edit + re-certify), never the answer.
- Bad draft pack: delete the draft-pack directory and re-run `POST /v1/drafts/run`. Certified pack is never touched by drafting.
- Rollback a definition: restore the archived version from `pack/history/<kind>/<name>/v<n>.yml`.
