# MVP Spec + Architecture — Verity (governed semantic layer & conversational analytics)

> Product name (Nov 30, 2026): **Verity**. This spec was originally drafted as a 'Codd-like' reference study; the product, codebase, and brand are original — Verity is not a Codd AI clone.

**Working name:** TBD — do not use "Codd" (trademark / confusion risk)
**Version:** 0.1 — Draft for Da's review
**Date:** 2026-11-25
**Reference product:** https://www.codd.ai/ — governed contextual semantic layer that powers trusted analytics and AI agents
**Author note:** This is an MVP spec, not an enterprise clone spec. Enterprise parity (SSO/SCIM, 20+ connectors, BI integrations, SOC 2 controls) is explicitly deferred.

---

## 1. Problem

LLMs can write SQL, but they don't know what your business words mean.

- "Revenue" = booked, billed, recognized, net of refunds? By order date or payment date?
- The definition lives in analysts' heads, old dashboards, dbt models, and wiki pages — incomplete, conflicting, and outdated.
- Result: plausible, wrong answers. No lineage, no audit, no way for a leader to trust the number.

Codd AI's bet, and ours: **the product is not the chat. The product is a governed, certified semantic layer that the chat (and APIs, and agents) are forced to go through.**

## 2. Product definition (one sentence)

> Connect one warehouse, auto-draft an ontology + data model + metric definitions from its schema and docs, let a human certify them in a confidence-sorted review queue, and answer natural-language questions *only* from certified definitions — with the SQL, definitions, and lineage shown on every answer.

If a metric isn't certified, the system says so. It never guesses.

## 3. Target user for MVP

| Persona | Job | Pain the MVP removes |
|---|---|---|
| Data / analytics lead (primary buyer-user) | Owns metric definitions for a team | Re-answering the same ad-hoc questions; metrics defined 5 different ways |
| Business user (primary consumer) | Asks questions in plain English | Waiting days for an analyst for a simple, governed answer |
| SME / domain expert (certifier) | Knows what the words really mean | Knowledge trapped in their head; no lightweight way to approve definitions |

**MVP design target:** one company, one warehouse, 1 data lead + 3–10 business users. Single-tenant deployment per customer is acceptable for MVP; multi-tenancy is a v2 architecture concern, not an MVP feature.

**Not the MVP user:** regulated enterprise IT requiring SSO, SCIM, VPC deployment, and audit certification on day one. That's the sales motion Codd is in ($25k/yr+ starting price in third-party listings) — we validate the core loop first.

## 4. Scope

### 4.1 In scope — MVP (must all work end-to-end)

1. **Connect:** Postgres and DuckDB first (dev/demo), Snowflake OR BigQuery second (pick one — see Open Decisions). Read-only credentials, encrypted at rest.
2. **Crawl & profile:** tables, columns, types, PK/FK hints, row counts, distinct counts, null rates, sample values (masked), recent query history if available.
3. **Auto-draft semantic layer (LLM pipeline):**
   - Ontology draft: entities, attributes, relationships
   - Data model draft: joins with grain + cardinality, with warnings on fan-out / chasm traps
   - Metric drafts: formula, filters, time grain, synonyms, owner suggestion
   - Every draft object carries: `confidence (0–1)`, `evidence[]` (schema / doc / query-history citations), `rationale`
4. **Certify (human-in-the-loop):** review queue sorted by *lowest confidence first*, accept / edit / reject, certification is versioned and attributed. Only `certified` objects are queryable.
5. **Ask:** conversational Q&A over certified objects only (see §7 query pipeline), with:
   - Answer + simple chart (bar/line/table auto-pick)
   - SQL used, metric definitions used, lineage — expandable on every answer
   - Refusal with reason when the question needs an uncertified / unknown metric
6. **Headless API:** `POST /v1/ask` and `GET /v1/metrics` with the same governed path as the UI. No separate, ungoverned SQL endpoint.
7. **Eval harness:** golden question set (see §11) runnable in CI; release is blocked below threshold.
8. **Audit log:** every question, plan, SQL, definitions used, user, timestamp — immutable append-only.

### 4.2 Explicitly out of scope — MVP

- More than 2 warehouse types; any write-back to the warehouse
- Tableau / Looker / Power BI embedding or sync
- Streamlit / app generation (Codd feature — v2 candidate)
- MCP server for external agents (v2 — API first, MCP wraps it cheaply later)
- Multi-tenancy, SSO/SAML, SCIM, row-level security *per end-user group* (MVP: two roles only — Admin/Certifier and Asker; warehouse credential is the security boundary, stated plainly to pilot users)
- Custom SQL compiler (see §8 decision — use Cube / MetricFlow)
- Forecasting, anomaly detection, "insights" generation — answers only

## 5. Success criteria — the MVP is done when

| Gate | Threshold |
|---|---|
| Golden-set accuracy | ≥ 85% exact-result match on 50 certified-scope questions (see §11) |
| Refusal correctness | ≥ 95% — questions outside certified scope are refused, not guessed |
| Certification speed | Data lead certifies a 30-metric draft pack in < 2 hours in a timed pilot session |
| Latency | p95 answer < 8s end-to-end on pilot warehouse (excluding warehouse queue time) |
| Trust check | In pilot, business users can correctly state *which definition* produced their number in 9/10 spot checks |

Accuracy without refusal correctness is a fail. A system that answers everything at 85% is worse than one that answers 70% and refuses the rest honestly.

## 6. Core user flows

### Flow A — Connect & draft (Day 1, ~30 min + review)
1. Admin adds warehouse connection (read-only role) → connection test → crawl starts
2. System profiles schema, optionally ingests docs (paste / upload Markdown, SQL files, dbt project zip — MVP doc ingestion is files, not live Confluence sync)
3. Draft pipeline runs → Review Queue shows counts: `42 entities · 118 dimensions · 31 metrics drafted, avg confidence 0.71`
4. Certifier works the queue lowest-confidence-first

### Flow B — Certify
For each object: evidence panel (why the system thinks this) → Edit formula / synonyms / description in YAML-backed form → Certify (creates version v1, records certifier + timestamp) or Reject (excluded, reason logged — rejection data improves prompts).

### Flow C — Ask
1. User asks: *"Revenue by region last quarter, vs the quarter before"*
2. System resolves "revenue" → certified metric `net_revenue` v3 (synonym match, shown to user)
3. If ambiguous (two certified metrics match): ask one clarifying question, do not pick silently
4. Answer renders: number/table/chart + "How this was calculated" panel (definitions, SQL, lineage, data freshness)

### Flow D — Correct the system
User / certifier flags a wrong answer → creates a review task linked to the exact plan + definitions used → fixing it means editing/certifying a definition (new version), never patching an answer. The flagged case is auto-added to the golden-set candidate list.

## 7. Functional requirements

### 7.1 Semantic layer — canonical object model

Every object: `id, name, label, description, synonyms[], owner, status (draft|in_review|certified|deprecated), version, confidence, evidence[], created_by (system|user), certified_by, certified_at`.

```yaml
# metrics/net_revenue.yml — the file is the source of truth, Git-versioned
name: net_revenue
label: Net Revenue
description: Recognized revenue net of refunds, by payment date.
synonyms: [revenue, sales, topline]
measure:
  agg: sum
  expr: payments.amount
  filters:
    - payments.status = 'succeeded'
    - payments.refunded = false
time_dimension: payments.paid_at
grains: [day, week, month, quarter]
dimensions_allowed: [customer.region, customer.segment, product.category]
owner: data-lead@company.com
status: certified
version: 3
confidence: 0.93
evidence:
  - type: query_history
    ref: "dbt model fct_payments — same filter set in 214 queries"
  - type: document
    ref: "finance-definitions.md §2.1"
```

Entities, dimensions, and joins follow the same pattern (`entities/*.yml`, `joins/*.yml`). Joins must declare `relationship: one_to_many | many_to_one | one_to_one`, `grain`, and `fanout_risk: none|possible|known`.

**Rule:** the YAML in Git is canonical. The DB holds an indexed, queryable projection of it. The UI edits YAML through an API — never the DB directly. This gives us diff, blame, rollback, and review for free — the same evidence-artifact discipline as Da's agentic SDLC harness: state advances only on a certified artifact, never on an agent saying "done."

### 7.2 Draft generation pipeline

Deterministic steps first, LLM steps only where judgment is needed:

1. `crawl` (deterministic) → schema graph JSON
2. `profile` (deterministic) → stats + masked samples
3. `entity_draft` (LLM, structured output) → entities/attributes from schema graph + naming
4. `join_draft` (deterministic FK + LLM assist) → joins, cardinality inferred from profiling (uniqueness checks), not guessed
5. `metric_draft` (LLM, structured output) → candidate metrics from: numeric measures × common aggregations, doc extraction, query-history mining (repeated aggregations = candidate certified metrics)
6. `score` → confidence per object from evidence strength (FK-backed join > name-similarity join; doc-backed metric > schema-only metric)
7. Output: draft pack in Git branch `semantic/draft-<date>` → Review Queue reads from it

All LLM calls: structured/JSON-schema output, temperature 0, model + prompt version logged per object (needed for eval and for debugging bad drafts).

### 7.3 Query pipeline — the governed path

```
Question
  → 1. Retrieve: embed question, fetch top-k certified metrics/dimensions/entities
       (+ synonyms exact-match boost). Uncertified objects are NOT in the index.
  → 2. Plan (LLM, structured output): a QueryPlan JSON — metrics[], dimensions[],
       filters[], time_range, sort, limit — referencing object IDs only.
       Free-form SQL from the LLM is forbidden at this step.
  → 3. Validate plan (deterministic): all IDs exist + certified, dimensions allowed
       for those metrics, join path exists without known fan-out, filters type-check.
       Fail → refuse or clarify, with reason.
  → 4. Compile: QueryPlan → SQL via Cube / MetricFlow (see §8).
  → 5. Execute: read-only, statement timeout 30s, row cap 10k, cost guard.
  → 6. Answer (LLM, grounded): narrate ONLY the returned rows; attach chart spec,
       definitions used, compiled SQL, lineage, freshness.
  → 7. Log everything to audit log (question, plan, SQL, object versions, rows count).
```

Key invariant: **an answer can only cite object versions that were certified at query time.** Re-running history after a definition changes must show the old version — auditability depends on it.

### 7.4 Roles (MVP, deliberately minimal)
- **Admin/Certifier:** connections, draft runs, certify/edit/reject, eval runs, audit view
- **Asker:** ask, view own history, flag answers
- No anonymous access. Auth: email/password + sessions for MVP pilot; OIDC is v2.

## 8. Architecture

### 8.1 System diagram

```mermaid
flowchart TB
    subgraph Client["Client — Next.js (App Router, TypeScript)"]
        UI1[Ask UI - chat + chart]
        UI2[Review Queue UI]
        UI3[Connections / Admin UI]
    end

    subgraph API["API — FastAPI (Python 3.12)"]
        A1[Connections & Crawl Service]
        A2[Draft Pipeline Orchestrator - LangGraph]
        A3[Semantic Service - YAML/Git + projection]
        A4[Query Service - retrieve / plan / validate]
        A5[Eval Service]
        A6[Audit Log Writer]
    end

    subgraph Stores["Stores"]
        S1[(Postgres 16 + pgvector<br/>app data, projection, embeddings, audit)]
        S2[Git repo<br/>semantic YAML - canonical]
        S3[(Redis<br/>jobs, cache, sessions)]
    end

    subgraph External["External"]
        E1[Customer Warehouse<br/>Postgres / DuckDB / Snowflake or BigQuery<br/>READ-ONLY]
        E2[LLM API<br/>OpenAI or Anthropic - pluggable]
        E3[Cube / MetricFlow<br/>semantic compiler - sidecar]
    end

    UI1 --> A4
    UI2 --> A3
    UI3 --> A1
    A1 --> E1
    A2 --> E2
    A2 --> A3
    A3 --> S2
    A3 --> S1
    A4 --> S1
    A4 --> E2
    A4 --> E3
    E3 --> E1
    A5 --> A4
    A1 --> S3
    A2 --> S3
    API --> A6 --> S1
```

### 8.2 Component decisions

| Decision | MVP choice | Why / alternative rejected |
|---|---|---|
| Semantic compiler | **Cube (OSS, sidecar)** — fallback: dbt MetricFlow if pilot already lives in dbt | Writing a correct join/fan-out-safe SQL compiler is the #1 schedule trap. Cube gives a query API + caching; we keep our YAML as canonical and generate Cube schema from it. |
| Canonical store | **Git YAML** + Postgres projection | Diff/blame/rollback/review free; DB-only definitions are unauditable. |
| LLM orchestration | **LangGraph** for draft + query pipelines | Explicit state + retry + human gates; plain chains get unmaintainable at the certify step. |
| LLM provider | Pluggable interface, one provider at launch (OpenAI *or* Anthropic — Open Decision) | Prompts + structured outputs differ; supporting both on day 1 doubles eval surface. |
| Backend language | Python (FastAPI) | Data/profiling/LLM ecosystem; Da's Workday/GCP pipeline work is Python-adjacent. |
| Frontend | Next.js + Tailwind + Recharts (charts) | Fastest credible admin + chat UI; Codd's own site is Next.js — irrelevant, but the ecosystem fits. |
| Jobs | Redis + RQ (or Celery) | Crawl/draft/eval are async; no Kafka/RabbitMQ needed at MVP scale. |
| Deployment | Docker Compose (pilot) → single cloud VM / Fly / Render | K8s is out of scope until multi-tenancy. |
| Embeddings | Same provider as LLM, `pgvector` storage | No separate vector DB at MVP scale (<10k objects). |

### 8.3 Data model (app Postgres, abbreviated)

```
workspaces(id, name, created_at)
connections(id, workspace_id, type, host_ref, credential_secret_ref, status, last_crawled_at)
schema_snapshots(id, connection_id, crawled_at, graph_jsonb)
semantic_objects(id, workspace_id, kind, name, version, status, confidence,
                 yaml_path, projection_jsonb, certified_by, certified_at,
                 UNIQUE(workspace_id, kind, name, version))
review_tasks(id, object_id, action, reviewer, reason, created_at)
conversations(id, workspace_id, user_id, created_at)
queries(id, conversation_id, question, plan_jsonb, sql_text,
        object_versions_jsonb, row_count, latency_ms, status, created_at)
flags(id, query_id, user_id, reason, review_task_id)
eval_sets(id, workspace_id, name) / eval_cases(id, set_id, question, expected_sql_or_result, scope)
eval_runs(id, set_id, started_at, accuracy, refusal_accuracy, report_jsonb)
audit_log(id, workspace_id, actor, action, payload_jsonb, created_at) -- append-only
users(id, workspace_id, email, role, password_hash)
```

Credentials: never in Postgres plaintext — env/secret-manager reference only (`credential_secret_ref`), read-only warehouse role enforced + tested at connect time (attempt a write in a transaction, expect failure, roll back).

### 8.4 API contracts (MVP surface)

```
POST   /v1/connections                 -> test + save connection
POST   /v1/connections/:id/crawl       -> 202 {job_id}
POST   /v1/drafts/run                  -> 202 {job_id}   (draft pipeline)
GET    /v1/review-queue?sort=confidence_asc
PATCH  /v1/objects/:id                 -> edit draft (writes YAML, bumps draft version)
POST   /v1/objects/:id/certify         -> {version}      (gate: Admin/Certifier)
POST   /v1/objects/:id/reject          -> {reason}
POST   /v1/ask                         -> {answer, chart, sql, definitions[], lineage, query_id}
POST   /v1/queries/:id/flag            -> {review_task_id}
GET    /v1/metrics                     -> certified metrics only
POST   /v1/evals/run                   -> 202 {job_id}
GET    /v1/evals/runs/:id              -> {accuracy, refusal_accuracy, failures[]}
GET    /v1/audit?workspace_id=         -> Admin only
```

`/v1/ask` response must include `definitions[]` with `name + version` for every object used — clients (and future MCP wrapper) render trust from this, not from prose.

## 9. Prompts — principles (not full text)

- Every LLM step uses JSON-schema structured output; free text is never parsed.
- Draft prompts receive: schema subgraph + profiling stats + doc excerpts — never the whole warehouse dump (context cost + leakage).
- Query-plan prompt receives: retrieved certified objects only (full definitions, not summaries) + conversation's last plan if follow-up.
- Answer prompt receives: rows (capped, aggregated server-side if large) + definitions; instruction: cite numbers only from rows, say "the data returned does not show X" instead of inferring.
- Prompt versions live in Git (`prompts/<name>/vN.md`); object/query logs record which version produced them.

## 10. Security & governance (MVP-honest version)

- Read-only warehouse access, verified at connect; statement timeout + row caps on every query
- Secrets via environment / cloud secret manager; never logged; sample values in profiling are masked for columns matching PII patterns (email, phone, ssn, name heuristics) — and profiling samples are off by default, opt-in per connection
- LLM data exposure, stated plainly to pilots: schema + definitions + aggregated results go to the LLM API; raw row samples do not unless profiling samples are enabled
- Audit log append-only; object certification is attributed and versioned
- Known MVP gaps, disclosed to pilot users in writing: no SSO, no per-group row-level security, single-tenant only

## 11. Evaluation harness — build this in Sprint 2, not at the end

**Golden set:** 50 questions per pilot workspace, hand-written with the data lead:
- 35 in-scope (certified metrics) with expected result (stored query + tolerance)
- 10 out-of-scope (uncertified/unknown metric) — expected behavior: refusal
- 5 ambiguous — expected behavior: clarifying question

**Metrics per run:** result accuracy, refusal accuracy, clarification accuracy, p95 latency, avg objects retrieved vs. used.
**CI gate:** no merge to main if accuracy drops >2 points on the demo workspace golden set.
**Demo workspace:** a seeded DuckDB/Postgres dataset (e-commerce: orders, payments, customers, products) with a pre-certified semantic pack + its own golden set — this is the sales demo and the dev fixture in one.

## 12. Repo structure

```
repo/
  apps/
    web/                 # Next.js
    api/                 # FastAPI
  packages/
    semantic/            # YAML schemas, loader, validator, Cube generator
    connectors/          # postgres, duckdb, snowflake|bigquery
    pipelines/           # crawl, profile, draft (LangGraph graphs)
    query/               # retrieve, plan, validate, compile, answer
    evals/               # golden sets, runner, reporters
  semantic-demo/         # demo workspace YAML pack (canonical example)
  prompts/               # versioned prompts
  infra/
    docker-compose.yml
  docs/
    mvp-spec-architecture.md   # this file
```

## 13. Build plan — 10 weeks, 1 builder (Da + AI assistance)

| Sprint | Weeks | Deliverable | Exit check |
|---|---|---|---|
| 0 | 1 | Repo, Docker Compose, demo dataset + hand-written certified YAML pack (10 metrics) | YAML validates; Cube compiles all 10 metrics |
| 1 | 2–3 | Governed Ask path on the *hand-written* pack: retrieve → plan → validate → compile → answer + lineage UI | Demo golden set ≥85% on hand-written pack |
| 2 | 4–5 | Eval harness in CI; connections + crawl + profiling for Postgres/DuckDB | Crawl of demo + a real Postgres produces clean schema graph |
| 3 | 6–7 | Draft pipeline (entities → joins → metrics) + confidence scoring | Draft pack on demo data: ≥70% of drafts certifiable with edits < major rewrite |
| 4 | 8 | Review Queue UI + certify/version flow + flags → review tasks | Timed certification session with a friendly data lead |
| 5 | 9 | Second connector (Snowflake OR BigQuery), headless API hardening, audit view | Same golden flow passes on connector #2 |
| 6 | 10 | Pilot hardening: timeouts, cost guards, error states, pilot runbook, known-gaps doc | One external pilot workspace live end-to-end |

**Cut line if slipping:** second warehouse connector (Sprint 5) is the first cut — a Postgres-only pilot still validates the core loop. Never cut: eval harness, refusal behavior, lineage display. Those *are* the product.

## 14. Risks

| Risk | Mitigation |
|---|---|
| Draft quality too low → certification takes longer than hand-writing | Confidence sorting + evidence display; measure "certifiable with minor edits" rate in Sprint 3 as a go/no-go |
| Cube schema generation from our YAML becomes a second semantic model to maintain | Generator is one-way (YAML → Cube), generated files are build artifacts, never hand-edited |
| LLM cost per draft run on large schemas | Subgraph chunking by schema/domain; cache drafts by schema-snapshot hash — unchanged tables don't re-draft |
| Pilot expects enterprise security on day 1 | Known-gaps doc up front; pilot = design partner, not enterprise procurement |
| "Chat with data" accuracy skepticism (market has been burned) | Lead every demo with the refusal cases and the lineage panel, not the happy path |

## 15. Open decisions for Da

1. **Second warehouse:** Snowflake or BigQuery? (Pick where a design-partner pilot is most likely.)
2. **LLM provider at launch:** OpenAI or Anthropic — one only for MVP eval sanity.
3. **Build on Cube vs. dbt MetricFlow** if a pilot is already dbt-native — default is Cube; revisit only with a named pilot.
4. **Name + domain** — needs a trademark-quick-check before any public demo.
5. **Pilot source:** a friendly data lead with a Postgres warehouse and 30 messy metrics is worth more than any feature in §4. Who is candidate #1?

---

*Next step on approval: scaffold the repo in §12 with Sprint 0 — demo dataset, 10-metric YAML pack, and Cube wiring — before any UI work.*
