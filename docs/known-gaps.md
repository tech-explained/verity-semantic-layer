# Verity — Known Gaps (disclosed to pilot users, per spec §10)

**Security/identity**
- No SSO/SAML or SCIM. Auth is a single optional API key (`VERITY_API_KEY`) + two roles by convention. Single-tenant only.
- Row-level security per end-user group is NOT enforced; the warehouse credential is the security boundary.

**Query coverage**
- The Sprint 1 SQL compiler covers the demo pack's metric shapes (payments/orders families, derived AOV/refund-rate, item-grain margin). A newly certified draft metric with a new shape is governed and listed immediately, but compiling it may require a registry entry — first post-MVP item.
- One warehouse per workspace in the pilot flow; BigQuery connector is crawl/profile-complete but was verified with a fake client, not a live GCP project.
- LLM enrichment and LLM planning need an API key; without one, drafting is deterministic and planning is rule-based (both fully functional, less flexible phrasing).

**Platform**
- No BI-tool embedding (Tableau/Looker), no Streamlit app generation, no MCP server — all v2 candidates in the spec.
- Audit logs are append-only JSONL files, not a tamper-evident store.
- The GitHub Actions workflow is written and its steps are verified locally; it has not run on GitHub until the repo's first push.

**What is NOT a gap**
- Governance: only certified definitions are queryable, every answer carries definitions (name+version) + SQL + lineage, out-of-scope questions refuse, and fan-out joins are blocked. That core is complete and tested (50-case golden set at 100%, execution-verified).
