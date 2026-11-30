# Verity — Known Gaps (disclosed to pilot users, per spec §10)

**Security/identity**
- No SSO/SAML or SCIM. Auth is a single optional API key (`VERITY_API_KEY`) + two roles by convention. Single-tenant only.
- Row-level security per end-user group is NOT enforced; the warehouse credential is the security boundary.

**Query coverage**
- Two compilers: a registry compiler for the demo pack's rich shapes (payments/orders families, derived AOV/refund-rate, item-grain margin; SQLite + Postgres dialects), and a generic compiler (Sprint 7) that builds SQL from any certified single-table metric's YAML — so a freshly certified draft (count_*, sum_*, distinct_*, avg) is answerable immediately, including one-hop dimension grouping via a certified join. Derived metrics and multi-metric cross-family questions still need registry entries.
- Connections (Sprint 7): `POST /v1/connections` tests, crawls, and drafts a Postgres or SQLite warehouse into its own workspace with its own packs. Postgres workspace files store the DSN locally (workspaces/ is gitignored) — production must use a secret-manager reference instead. BigQuery is crawl/profile-complete but was verified with a fake client, not a live GCP project, and has no workspace/Ask execution yet.
- LLM enrichment and LLM planning need an API key; without one, drafting is deterministic and planning is rule-based (both fully functional, less flexible phrasing).

**Platform**
- No BI-tool embedding (Tableau/Looker), no Streamlit app generation, no MCP server — all v2 candidates in the spec.
- Audit logs are append-only JSONL files, not a tamper-evident store.
- The GitHub Actions workflow is written and its steps are verified locally; it has not run on GitHub until the repo's first push.

**What is NOT a gap**
- Governance: only certified definitions are queryable, every answer carries definitions (name+version) + SQL + lineage, out-of-scope questions refuse, and fan-out joins are blocked. That core is complete and tested (50-case golden set at 100%, execution-verified).
