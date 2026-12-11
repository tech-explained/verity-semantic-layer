# Verity — the governed semantic layer for trusted AI analytics

**Verity** turns a warehouse's tribal knowledge into a governed, certified semantic layer,
then answers natural-language questions *only* from certified definitions — with the SQL,
definitions (name + version), and lineage shown on every answer. If a metric isn't
certified, Verity refuses. It never guesses.

Built as an original product (Sprints 0–8 complete; Sprint 9 BigQuery built and fake-client verified, live gates pending): it implements the governed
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
python3 packages/demo/build_demo_db.py
python3 -m packages.evals.run_eval        # 50-case golden gate
python3 -m packages.evals.pilot_e2e       # crawl -> draft -> certify -> ask, end to end
# API + UI
pip install -r apps/api/requirements.txt httpx
uvicorn apps.api.main:app --port 8000     # then cd apps/web && npm install && npm run dev
```

## How it works
1. **Crawl & profile** a warehouse (Postgres and SQLite live-verified; BigQuery cost-first and fake-client verified, live gates pending) into a schema graph — PII samples masked, samples off by default, BigQuery crawls priced and human-approved before a byte bills.
2. **Draft** entities, joins, and metrics with confidence scores and evidence (deterministic drafting model; optional LLM enrichment of labels/synonyms only — never formulas).
3. **Certify** in a review queue sorted lowest-confidence first. Certification is versioned; re-certifying archives the prior version; rejections are kept with reasons.
4. **Ask** in plain English. The planner emits a QueryPlan referencing certified object IDs only (free-form LLM SQL is forbidden), a deterministic validator checks it, and the compiler executes read-only with timeout and row caps.

## Layout
`apps/` API (FastAPI) + web (Next.js) · `packages/semantic` pack model, validator, certification · `packages/query` governed Ask path · `packages/pipelines` crawl/profile/draft · `packages/connectors` connections/workspaces/BigQuery · `packages/demo` demo-only wiring · `packages/evals` golden set + pilot e2e · `semantic-demo/` demo warehouse + certified pack + draft pack · `docs/` spec, pilot runbook, known gaps.

## Status & honesty
Sprints 0–8 are complete. Sprint 9 (BigQuery, cost-first) is integrated
offline as of 2026-12-11 and **not live-verified**: a priced/capped executor
(every query dry-run first, `maximum_bytes_billed` always set, over-cap
refusals showing the estimate), a read-only dataset-allowlisted safety door,
warehouse-safe crawl with a human-approved crawl price, dialect, workspace/
Ask, and UI — all against a fake client (165 backend + 56 runner checks), no
GCP project contacted. The pre-registered theLook benchmark
(`docs/benchmarks/sprint-9-preregistration.md`) has not run, so live accuracy,
actual bytes billed, and the FK-less draft-quality ratio are unknown, and the
human trial is owed. Do not read the BigQuery code as a proven connector yet.

Sprint 8 ("a stranger's warehouse, a human in a
browser") removed the demo from inside the product: the query path is fully
pack-driven (dimensions, synonyms, ambiguity, PII, formats, and time anchors
all come from the certified pack and the actual data; CI greps `packages/query/`
for demo identifiers), drafts propose unconfirmed status/soft-delete filters
with observed values, crawl is warehouse-safe (schema allowlist, read-only
transaction, timeouts, approximate counts, profiling caps), and the whole loop
— connect, review queue, edit with structured filters, preview SQL + live
result, certify, ask — is in the web UI with no curl and no YAML.

Measured on schemas we did not design, with questions pre-registered before the
sprint's code changed: Pagila 21/21 and a deliberately messy no-FK fixture
14/14, values exact against independent SQL (`docs/benchmarks/sprint-8-results.md`).
The same run is blunt about draft quality — 20 of 37 Pagila draft metrics were
junk a reviewer would reject — and the questions were author-written, so an
independent human trial is still owed. Derived/ratio metrics, multi-metric and
multi-hop questions still refuse in real workspaces (the demo answers those
shapes through a quarantined demo compiler in `packages/demo/`). Read
`docs/known-gaps.md` before a pilot.
