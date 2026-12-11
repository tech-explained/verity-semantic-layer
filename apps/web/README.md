# Verity web UI

The browser flow for a human pilot: connect a warehouse (read-only role —
the UI warns before connecting and again if the role can write) → review
drafts lowest-confidence first → edit with a structured filter builder
(suggested filters are unconfirmed proposals; ignoring one changes no SQL)
→ preview the saved draft's SQL and result → certify or reject → ask, with
definitions, SQL, and lineage on every answer and refusals shown as
refusals. No curl, no YAML.

## Run

Start the API first (from the repo root):

```bash
uvicorn apps.api.main:app --port 8000
```

Then the web app:

```bash
cd apps/web
npm install
npm run build
npm run start        # http://localhost:3000
# or, for development:
npm run dev
```

**Port 3000 matters:** the API's CORS allowlist currently covers
`http://localhost:3000` only, so browser calls from another port will be
blocked by the browser even though the pages themselves serve fine.

## Configuration

- `NEXT_PUBLIC_VERITY_API` — API base URL, default `http://localhost:8000`.
  It is a `NEXT_PUBLIC_` variable, so it is baked in at build time:
  set it before `npm run build` if the API lives elsewhere.

## Routes

- `/` — connect form, existing workspaces, and the built-in demo Ask
- `/workspaces/[id]` — draft counts, certified set, review queue
  (lowest confidence first, kind filter), Ask for that workspace
- `/workspaces/[id]/objects/[kind]/[name]` — evidence, editor, structured
  filters, unconfirmed suggestions, draft preview, certify/reject
- `/review` — demo-pack review queue (certify/reject only)

## BigQuery (Sprint 9, cost-first)

Offered on `/` only when `/health` confirms this is not the hosted trial
(trial mode 403s BigQuery server-side and the option never renders).
There are no credential fields — auth is Application Default Credentials
on the API server. The flow is price-first: billing/data projects
(blank data project = billing; `bigquery-public-data` works), an explicit
dataset allowlist, location, and byte budgets with defaults visible and
exact bytes spelled out (1 GB/query, 10 GB/crawl, decimal) →
`POST /v1/connections/preview` shows every table's dry-run price,
skipped tables with reasons, unknown estimates capped (never "free"),
reserved total and list-price-equivalent USD with the server's pricing
basis → a human explicitly approves that exact ceiling. The server
re-prices on connect; a 422 carrying a fresh preview re-renders the
approval step at the new price and waits for a new click — nothing
auto-approves, and changing any form field clears the preview.

Answers, draft previews, and the crawl itself show bytes estimated and
billed, the cap, cache hits, per-query costs (time-anchor probes bill
too), and partition warnings. Over-cap is its own purple
`cost_refusal` state — estimate vs cap, the SQL that would have run,
the certified definitions — distinct from a governance refusal, with no
retry-with-bigger-cap button: budgets move only in the workspace's
BigQuery budget settings (`PATCH .../caps`), reviewed before/after and
audited. `can_write: null` renders as "write access not probed", never
read-only; candidate keys never render as primary keys. Non-BigQuery
results carry `cost: null` and render exactly as before.

The reviewer's name/email is asked once and remembered in `localStorage`
(`verity.reviewer`); it is sent as editor/certifier/reviewer so the audit
trail names a person. Blocked actions (422) show the API's reason verbatim.
Preview and certify are disabled while edits are unsaved, because both act
on the draft as saved on the server — you should never certify a definition
different from the one you previewed.
