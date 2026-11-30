# Verity — the governed semantic layer for trusted AI analytics

**Verity** turns a warehouse's tribal knowledge into a governed, certified semantic layer,
then answers natural-language questions *only* from certified definitions — with the SQL,
definitions (name + version), and lineage shown on every answer. If a metric isn't
certified, Verity refuses. It never guesses.

Built as an original product (Sprints 0–7 complete): it implements the governed
semantic-layer pattern — auto-drafted ontologies/metrics with human-in-the-loop
certification — with its own architecture, codebase, and evaluation harness.
Full spec: `docs/mvp-spec-architecture.md`.

## Why Verity
- **Governance is the product:** only `status: certified` objects are queryable; drafts live in a separate pack and cannot leak into answers (tested).
- **Refusals are a feature:** out-of-scope questions refuse, ambiguous ones clarify, fan-out joins that would double-count are blocked with an explanation.
- **Evidence on every answer:** definitions used (name + version), compiled SQL, lineage, and an append-only audit log.
- **Measured, not vibes:** a 50-case golden set (35 answer / 10 refuse / 5 clarify) runs in CI with execution-level value checks; accuracy regressions >2pts fail the build.

## Quick start
```bash
cp .env.example .env            # optional: VERITY_API_KEY, LLM keys
pip install pyyaml              # core deps are deliberately light
python3 semantic-demo/generate_seed.py
python3 packages/semantic/validate.py semantic-demo/pack
python3 packages/query/build_demo_db.py
python3 -m packages.evals.run_eval        # 50-case golden gate
python3 -m packages.evals.pilot_e2e       # crawl -> draft -> certify -> ask, end to end
# API + UI
pip install -r apps/api/requirements.txt httpx
uvicorn apps.api.main:app --port 8000     # then cd apps/web && npm install && npm run dev
```

## How it works
1. **Crawl & profile** a warehouse (Postgres, SQLite/DuckDB, BigQuery) into a schema graph — PII samples masked, samples off by default.
2. **Draft** entities, joins, and metrics with confidence scores and evidence (deterministic drafting model; optional LLM enrichment of labels/synonyms only — never formulas).
3. **Certify** in a review queue sorted lowest-confidence first. Certification is versioned; re-certifying archives the prior version; rejections are kept with reasons.
4. **Ask** in plain English. The planner emits a QueryPlan referencing certified object IDs only (free-form LLM SQL is forbidden), a deterministic validator checks it, and the compiler executes read-only with timeout and row caps.

## Layout
`apps/` API (FastAPI) + web (Next.js) · `packages/semantic` pack model, validator, certification · `packages/query` governed Ask path · `packages/pipelines` crawl/profile/draft · `packages/connectors` BigQuery · `packages/evals` golden set + pilot e2e · `semantic-demo/` demo warehouse + certified pack + draft pack · `docs/` spec, pilot runbook, known gaps.

## Status & honesty
Sprints 0–7 are complete and locally verified end-to-end. Sprint 7 adds generic connections: `POST /v1/connections` points Verity at your own Postgres (or SQLite) warehouse — it tests the connection, crawls the schema, drafts a semantic layer into a per-workspace pack, and after certification answers questions against your data via a generic YAML-driven compiler (Postgres dialect included). Known gaps (no SSO, single-tenant,
compiler coverage for brand-new metric shapes, BigQuery verified with a fake client) are
listed in `docs/known-gaps.md` — read them before a pilot.
