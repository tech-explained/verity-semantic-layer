# Verity — Pilot Runbook

## Day 0: setup (30 min)
1. `cp .env.example .env` — set `VERITY_API_KEY` (any long random string) and, if using LLM enrichment, `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` + `LLM_PROVIDER`.
2. `docker compose -f infra/docker-compose.yml up -d` (Postgres, Redis, Cube).
3. Install API deps in a venv: `pip install -r apps/api/requirements.txt httpx`.
4. Start API: `uvicorn apps.api.main:app --port 8000`. Start web: `cd apps/web && npm install && npm run dev` (port 3000).

## Day 1: connect, crawl, draft (data lead, ~1 hour)
1. Load the warehouse (demo: the bundled SQLite/Postgres demo; pilot: Postgres DSN or BigQuery project).
2. `POST /v1/crawl/demo` (or the pipelines CLI for Postgres/BigQuery) -> schema graph.
3. `POST /v1/drafts/run` -> draft pack + review queue.

## Days 1-2: certification session (data lead + SME, target < 2 hours for ~17 drafts)
1. Open the Review UI (`/review`): lowest confidence first.
2. For each draft: fix label/filters via PATCH, then Certify or Reject (with reason). Certification is versioned; re-certifying archives the previous version.
3. Spot-check with the golden questions for your workspace.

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
