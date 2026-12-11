# Hosted trial — locked-down, single-user, $0-ish

A private online trial of the real product: same crawler, planner,
draft/edit/preview/certify flow and UI. Trial mode removes *reach*, not
behaviour. Built and tested locally 2026-12-11; **not yet deployed** — every
"verify at deploy" item below is a real unknown, not boilerplate.

## Architecture (one Vercel project, Vercel Services)

```
browser ── Vercel Authentication (All Deployments) ──▶ frontend/  Next.js
                                                          │  /api/backend/[...path]
                                                          │  (allowlisted proxy, adds
                                                          │   VERITY_API_KEY server-side)
                                                          ▼  BACKEND_URL service binding
                                                       backend/   FastAPI (PRIVATE —
                                                          │        no routing rule exposes it)
                                    ┌─────────────────────┼──────────────────────┐
                                    ▼                     ▼                      ▼
                          Postgres (Pagila,      Private Blob store,      /tmp workspaces
                          read-only role,        ONE object:              (hydrated copy,
                          env DSN only)          workspaces.zip           never the truth)
```

- **Services, not `api/*.py` + Mangum.** Current official path (CLI ≥ 62.1);
  the Python runtime loads the ASGI `app` itself, and a service with no
  routing rule stays private. `vercel.json` routes everything to the
  frontend; Python is reachable only through the binding.
- **Staging, not restructuring.** `infra/vercel/prepare.py` copies
  `apps/web` → `frontend/` and `apps/api` + `packages/` → `backend/` in
  `.vercel-stage/` (84 files, 0.3 MB; no node_modules, tests, evals, demo
  DB, caches, or env files). The repo's shape (`packages/` at root, API
  resolving `parents[2]`) fits neither service root directly, and moving
  product code for one host is the wrong trade.
- **Auth is deployment protection.** Vercel Authentication covering
  production is free on Hobby since 2026-09-09 — select **All Deployments**
  (Standard Protection leaves the production domain public). No app
  passcode: it would be a second, weaker identity system. `VERITY_API_KEY`
  is defence in depth only, injected by the Next.js proxy from server env;
  a key in `NEXT_PUBLIC_*` would ship to the browser and mean nothing.
  No shareable links, no protection exceptions.
- **State is one private Blob object** (`apps/api/state_sync.py`, official
  `vercel-blob` Python SDK pinned 0.6.3 — the REST surface is undocumented,
  so it is not hand-rolled). Hydrate on cold start, ETag re-check at most
  every `VERITY_STATE_CHECK_S` (2s), upload only when a request actually
  changed files, never `list`. Hobby allows 2,000 Advanced ops/month
  (uploads count; over = Blob unavailable 30 days): the full local smoke —
  connect, certify, edit, preview, three asks — cost **8 uploads of ~41 KB**.
  Asks persist too, because audit logs are a product promise. A stale
  instance's write is refused (409), not clobbered; a failed persist is a
  503, never a silent "saved". Check-then-put is not atomic (the Python SDK
  has no `if_match` on put), so two instances mutating in the same instant
  can still last-write-wins — acceptable for one user, and the reason this
  module gets replaced by a database before multi-user, not hardened.

## What trial mode locks (`VERITY_TRIAL=1`, `apps/api/trial.py`)

- `POST /v1/connections` accepts exactly `verity-trial://pagila`. Any other
  DSN, host, sqlite path, connection type, or alias-with-extras → 403.
  Schemas locked to `public`, samples locked off (and the response says so
  if the form asked otherwise). Max 3 workspaces, 64 KB bodies, 500-char
  questions, no `/docs`.
- The env DSN is used in memory for the crawl and resolved from env at
  ask/preview time. `connection.json` stores **the alias** — so state in
  Blob carries no credential, and password rotation is an env change. State
  sync additionally refuses to pack any workspace whose connection.json
  carries a real DSN. Driver errors are scrubbed of DSN, password, host and
  role before they reach a response.
- A workspace already on disk that is not the alias is invisible and 403 —
  restored state cannot smuggle reach back in.
- **The demo is off, reads included.** Mutations would write `semantic-demo/`
  on a read-only serverless filesystem; reads need a demo DB we deliberately
  don't bundle, append audit/flag logs, and would hand the trial user a
  pre-certified warehouse when starting from nothing is the point. The UI
  hides the demo card in trial; the connect form is deliberately the real
  one, unchanged — a simplified form would stop testing the thing the trial
  exists to test.

## Database: real Postgres, and why there is no SQLite fallback

`VERITY_TRIAL_DATABASE_URL` must be a real Postgres DSN for a **read-only
role** (the role, not app parsing, is the boundary; Verity also runs
read-only transactions with statement timeouts). There is no Vercel-native
Postgres any more — Neon via the Marketplace is the $0 path and it creates a
Neon account under Neon's terms, which only the owner can accept.

A bundled SQLite Pagila was considered and **rejected, not deferred
quietly**: Pagila is partitioned payments, 7 views, a materialized view, an
enum, domains, arrays, tsvector, PL/pgSQL. A SQLite conversion loses the
Postgres dialect, partition/view crawl behaviour, `pg_catalog` profiling,
types, and the read-only-role test — i.e. most of what Sprint 8 hardened and
what the trial is meant to exercise — while drafting different counts than
the measured 23/22/37. It would be a UI demo wearing a warehouse costume.
If no Postgres is available, the honest options are the local trial or
accepting Neon terms, not a fake.

## Env vars (project, Production; server-only unless noted)

| Name | Value |
|---|---|
| `VERITY_TRIAL` | `1` |
| `VERITY_TRIAL_DATABASE_URL` | read-only Postgres DSN (owner-supplied; never the admin `DATABASE_URL` Neon injects) |
| `VERITY_WORKSPACES` | `/tmp/verity-workspaces` |
| `VERITY_STATE_SYNC` | `blob` |
| `VERITY_API_KEY` | long random string (proxy → backend; both services see project env) |
| `BLOB_READ_WRITE_TOKEN` and/or `BLOB_STORE_ID` | injected when the private store is connected (token may need ticking on) |
| `NEXT_PUBLIC_VERITY_API` | not needed — staging writes `/api/backend` to `frontend/.env.production` |
| `BACKEND_URL` | injected by the service binding; never set by hand |

Optional: `VERITY_STATE_CHECK_S` (default 2), `VERITY_STATE_PATHNAME`.

## Deploy steps (owner steps marked)

1. **Owner:** authenticate the CLI (`vercel login`, or a dashboard token in
   `VERCEL_TOKEN` if login discovery is filtered on this network). Test
   `vercel whoami` before anything else. CLI ≥ 62.1.
2. `python3 infra/vercel/prepare.py && cd .vercel-stage && vercel link`
   (create the project; Root Directory = the stage; Framework Preset =
   **Services** — `vercel project update --framework services`).
3. **Owner, before first deploy:** Project → Security → Deployment
   Protection → Vercel Authentication → **All Deployments**. Before, not
   after, or production is briefly public.
4. Private Blob store: `vercel blob create-store verity-trial --access private --yes`
   (access is fixed at creation and defaults public — always pass it), connect
   it to the project with the read-write token env enabled.
5. **Owner:** Postgres. Neon Marketplace Free (accept terms; stop if a $0
   checkout demands a card and decide, don't improvise), load Pagila with
   the admin connection once, create a SELECT-only role on `public` with
   `default_transaction_read_only=on`, and put **only** that DSN in
   `VERITY_TRIAL_DATABASE_URL`. Remove/ignore the auto-injected admin URL.
6. Set the env table above (`vercel env add … production` or dashboard).
7. `bash infra/vercel/deploy.sh`
8. Smoke as the owner: private window must hit Vercel login; signed in,
   `/api/backend/health` shows `trial:true, trial_database_configured:true,
   state_sync:"blob"`; connect the alias (expect 23 entities / 22 joins /
   37 metrics), certify one metric, ask, reload, ask again — then check the
   Blob store holds exactly one object.

Timeout headroom is a non-issue: local connect+crawl+draft was **1.14s**
(2.3s through the proxy, cold), Hobby Fluid functions get 300s / 2 GB, and
the stage is 0.3 MB against a 500 MB Python bundle. Neon scale-to-zero adds
a cold wake of roughly seconds to the first query after idle — feel, not
failure. The tight quotas are Blob Advanced ops (above) and Hobby's
personal/non-commercial terms: a private personal trial fits, customers
don't.

## Verify at deploy (genuinely unverified locally)

- Services config syntax + framework preset + protection CLI flags on the
  installed CLI (`experimentalServices` → `services` churned in 2026).
  Especially: `bindings` shape, `entrypoint: "main:app"`, and that
  `backend/requirements.txt` + `.python-version` are what the service reads.
- That the backend is truly not addressable from the internet (try), and
  that `BACKEND_URL` reaches the Next.js server runtime.
- Blob from a Python service: OIDC (`BLOB_STORE_ID`) vs token. Code needs no
  change either way; the token is the well-trodden fallback.
- Private Blob read-after-overwrite freshness. JS has `useCache:false`;
  Python SDK 0.6.3 `get_blob()` exposes no such flag. Mitigations in code:
  `cache_control_max_age=60`, head-ETag vs body-ETag retry. If head and body
  are cached identically, a cold instance can be up to ~60s stale — test by
  certifying, then immediately reloading a few times.
- Neon $0 checkout demanding a payment method; API reachability from the
  deploy network; phone SSO session behaviour.
- Env scoping across Services (does the frontend service see
  `VERITY_API_KEY`? does the backend see Blob vars?). If env is per-service,
  set each var where the table's consumer lives.

## Teardown

Order matters — deleting the project alone does not delete data. Verify
flags with `--help`; names churned.

```bash
vercel integration list
vercel integration resource delete <neon-resource>   # permanent: DB + data
vercel integration remove neon --yes
vercel blob empty-store <store-id> && vercel blob delete-store <store-id> --yes
vercel project delete <project-name>
# then: revoke any CLI token, confirm Storage/Integrations are empty in the
# dashboard, delete .vercel-stage/ locally
```

## Local evidence (2026-12-11)

`python3 -m apps.api.test_trial` — CI-safe guards plus, with
`VERITY_TRIAL_TEST_DSN` set to a read-only Pagila, the full flow: 48 checks,
alias-only (10 hostile connection shapes 403), demo 403 ×10, caps, no secret
in 37 responses or on disk, drafts 23/22/37, preview, certify, revenue
answered exact, by-month 7 groups, PII refused, state 40,728 bytes, and
after wiping the workspaces directory and re-hydrating, the same answer.
The staged frontend builds (relative API base in the bundle, no
localhost), and the staged proxy was run end-to-end locally: direct backend
without key 401, proxy 200, `/docs` 404, hostile DSN 403, alias connect
23/22/37.
