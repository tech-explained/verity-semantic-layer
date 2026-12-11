# Sprint 8 unseen-warehouse benchmark — pre-registration

**Registered 2026-12-11T04:57:43+00:00, before any Sprint 8 code change**
(the repo was clean except `docs/sprint-8-plan.md`).

The frozen cases live in machine-readable form in
`packages/evals/sprint8_benchmark.json` — questions, the exact human
certification-session actions (entities/joins certified, metric labels,
synonyms, structured filters), and the independent SQL that computes every
expected value at run time. The runner reads that file, so there is no
transcription step where a question could quietly change.

Rules, as registered:

- Only Pagila's schema, row counts, and date ranges were inspected before
  registration. No benchmark answer values were looked at.
- No case may be edited after seeing results. Misses are reported as misses,
  including cases that embarrass the planner (e.g. an ambiguous dimension
  name, a multi-hop dimension that must refuse, a partitioned payment table
  whose foreign keys exist only on its partitions).
- Pagila: `github.com/devrimgunduz/pagila`, tag `pagila-v3.1.0`, commit
  `fef9675714cfba1756df4719b5e36075a7ddf90e`, PostgreSQL License. Latest
  `main` was not used: it requires pgvector and `uuidv7()` (Postgres 18-era)
  and the throwaway cluster is Postgres 16.2. The SQL was inspected before
  loading (standard pg_dump DDL + COPY-from-stdin data; no COPY PROGRAM,
  extensions, dblink, file access, or role creation) and loaded into a
  socket-only throwaway cluster.
- Messy fixture: synthetic, fixed seed, no FKs, status enums, soft deletes,
  a view, PII columns, and a `secret_hr` schema that is never allowlisted.
- Draft quality is reported as real counts: certifiable as-is / certifiable
  after edit / junk, with the classification rule stated in the results.
