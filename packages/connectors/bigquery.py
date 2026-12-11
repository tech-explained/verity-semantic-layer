"""BigQuery connector, cost-first (Sprint 9).

The spine, before any crawl code: **Verity never runs a BigQuery query it has
not priced, and never without a cap.** Every product query path — crawl
profiling, draft preview, Ask, and Ask's time-anchor probe — goes through the
one `BigQueryExecutor` here:

    dry run (free) -> estimated bytes -> cap check -> execute with
    maximum_bytes_billed set -> record actual total_bytes_billed/processed

- Over cap is a refusal that shows the estimate, never a silent trim and
  never an execution. BigQuery also fails a job *without charge* when its own
  estimate exceeds maximum_bytes_billed, which is what makes the cap a real
  floor rather than a hope: a dry run of 0 bytes (row-level-security tables
  do this) is treated as UNKNOWN, not free, and the cap still applies.
- Metadata is free and comes from the API (list_tables/get_table), not
  INFORMATION_SCHEMA queries — those bill bytes to learn what the API says
  for nothing, and a metadata query would be one more thing to cap.
- Datasets are an explicit allowlist. There is no project-wide crawl, no
  dataset discovery, and an unallowlisted dataset is simply invisible.
- The executor door itself is read-only, defense in depth behind "no endpoint
  accepts raw SQL": `validate_query` runs before the dry run, so a rejected
  statement makes zero client calls. One SELECT (or WITH ... SELECT) only —
  no DML/DDL/scripting, no multi-statement, no table-valued functions except
  UNNEST — and an executor built with a data-project/dataset allowlist (every
  product path, via `executor_for_spec`) refuses any table reference outside
  it, unqualified references included. It is a tokenizer-lite, not a GoogleSQL
  parser: strings, comments and backticked names are tokenized properly (a
  literal 'delete' or a `deleted_at` column is not a DELETE), but a bare
  unquoted DML keyword used as a column name is refused — backtick it, as the
  compiler always does.
- Billing project and data project are separate: public data is queried in
  place (billing_project = yours, data_project = e.g. bigquery-public-data).
  Jobs run — and bill — in the billing project; table names carry the data
  project. Nothing is copied.
- Profiling is ONE aggregate query per table (all columns), not the Sprint 5
  stub's full scan per column. APPROX_COUNT_DISTINCT, null counts, min/max
  for numeric/temporal non-PII only, and enum values via APPROX_TOP_COUNT in
  the same query — gated inside the SQL so values for a high-cardinality
  column never even leave BigQuery. PII-suspected columns get counts only:
  no min/max, no values, no samples, ever. Nested/repeated fields are marked
  and skipped (structs are not dimensions until someone models them).
- A crawl is priced before it is approved: `preview_connection` dry-runs
  every profile query and creates nothing; `crawl_bigquery` re-prices on the
  server and refuses if the estimate exceeds what was approved or the crawl
  budget. During the crawl each query's cap is also clamped to the budget
  that remains, so the approved number is a ceiling, not a forecast.

Auth is Application Default Credentials (the google client's default chain:
`gcloud auth application-default login` locally, or a service-account key
named by GOOGLE_APPLICATION_CREDENTIALS in the server env if one is present).
Verity never reads, stores, logs, or returns a credential; connection specs
hold only project/dataset/location/caps. The client is duck-typed and the
google library is imported lazily, so fake-client tests run in CI with no
credentials and no google-cloud-bigquery installed.

Known limits, stated plainly: unenforced PK/FK table constraints are not read
(candidate keys come from profile evidence instead); sharded `table_YYYYMMDD`
sets crawl as many tables; profiling does not partition-prune (a table that
requires a partition filter is recorded profile_skipped, and large tables
TABLESAMPLE or skip); APPROX_* profile numbers are approximate and say so.
"""
import re
from types import SimpleNamespace

from packages.pipelines.crawl import _is_pii, _jsonable, apply_pii_context

DEFAULT_PER_QUERY_CAP_BYTES = 1_000_000_000     # 1 GB, conservative on purpose
DEFAULT_CRAWL_BUDGET_BYTES = 10_000_000_000     # 10 GB for a whole crawl
USD_PER_TIB = 6.25
TIB = 1024 ** 4
PRICING_BASIS = ("$6.25 per TiB scanned (BigQuery on-demand, US, checked 2026-12-11). "
                 "The first 1 TiB/month per billing account is free, so USD figures are "
                 "list-price equivalents, not necessarily charges; a 10 MB minimum per "
                 "table referenced may make tiny queries bill slightly more than the "
                 "dry-run estimate. LIMIT does not reduce scan cost; cached and failed "
                 "queries are free.")
ENUM_MAX_DISTINCT = 20
MIN_BILLED_BYTES_PER_TABLE = 10 * 1024 * 1024  # BigQuery 10 MB minimum, live-measured Sprint 9

# Identifiers go into backticked SQL and into dotted semantic refs
# (project.dataset.table.column), so dots/backticks/spaces are refused at the
# door rather than escaped into ambiguity. Domain-scoped legacy projects
# (example.com:project) are therefore unsupported — say so, don't mangle.
_PROJECT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_DATASET = re.compile(r"^[A-Za-z0-9_]+$")
_TABLE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]*$")
_LOCATION = re.compile(r"^[A-Za-z0-9-]+$")


def usd_estimate(num_bytes):
    return None if num_bytes is None else round(num_bytes / TIB * USD_PER_TIB, 6)


class BigQueryCostRefusal(Exception):
    """A query Verity refused to run because of its price. First-class, with
    the numbers — callers render it, they do not 500 on it."""

    def __init__(self, cost, reason, cap_bytes, kind="over_cap"):
        super().__init__(reason)
        self.cost, self.reason, self.cap_bytes, self.kind = cost, reason, cap_bytes, kind

    @property
    def refusal(self):
        return {"kind": self.kind, "reason": self.reason,
                "estimated_bytes": self.cost.get("estimated_bytes"),
                "estimate_unknown": self.cost.get("estimate_unknown", False),
                "estimated_usd": self.cost.get("estimated_usd"),
                "cap_bytes": self.cap_bytes,
                "per_query_cap_bytes": self.cost.get("per_query_cap_bytes"),
                "purpose": self.cost.get("purpose")}


class BigQuerySafetyError(ValueError):
    """SQL the executor door refused before any client call: not a single
    SELECT, a DML/DDL/scripting keyword, or a table outside the allowlist.
    A ValueError, so existing refuse-with-a-sentence callers handle it."""


class CrawlBudgetError(Exception):
    """Crawl not approved, or the server's fresh price exceeds the approval /
    the crawl budget. Carries the priced preview so the caller can show the
    exact numbers that were refused."""

    def __init__(self, kind, detail, preview):
        super().__init__(detail)
        self.kind, self.detail, self.preview = kind, detail, preview


def _gb(num_bytes):
    if num_bytes is None:
        return "an unknown number of bytes"
    if num_bytes >= 10 ** 9:
        return f"{num_bytes / 10 ** 9:.2f} GB"
    if num_bytes >= 10 ** 6:
        return f"{num_bytes / 10 ** 6:.1f} MB"
    return f"{num_bytes:,} bytes"


def summarize_costs(queries, per_query_cap_bytes):
    """One cost object for an answer/preview/crawl, however many queries it
    took (Ask may probe a time anchor first — that query bills too, and
    hiding it would make the price a lie)."""
    queries = list(queries)
    known = [q["estimated_bytes"] for q in queries if q.get("estimated_bytes") is not None]
    billed = [q["actual_bytes_billed"] for q in queries if q.get("actual_bytes_billed") is not None]
    processed = [q["actual_bytes_processed"] for q in queries
                 if q.get("actual_bytes_processed") is not None]
    executed = any(q.get("status") == "executed" for q in queries)
    total_billed = sum(billed) if billed else (0 if executed else None)
    total_estimated = sum(known) if known else None
    usd_bytes = total_billed if executed else total_estimated
    return {
        "currency": "USD",
        "pricing_basis": PRICING_BASIS,
        "per_query_cap_bytes": per_query_cap_bytes,
        "query_count": len(queries),
        "estimated_bytes": total_estimated,
        "estimate_unknown": any(q.get("estimate_unknown") for q in queries),
        "actual_bytes_billed": total_billed,
        "actual_bytes_processed": sum(processed) if processed else None,
        "estimated_usd": usd_estimate(usd_bytes),
        "estimated_usd_basis": ("actual_bytes_billed" if executed else "dry_run_estimate"),
        "queries": queries,
    }


# ---------------------------------------------------------------- SQL safety door
# A tokenizer-lite, deliberately not a dependency: google-cloud-bigquery ships
# no GoogleSQL parser, and a heavy SQL-parsing dep to guard one door would be
# its own risk. What it must get right is the boundary between code and data —
# string literals (quoted/triple/raw/bytes, with escapes), comments and
# backticked identifiers are single tokens, so keywords inside them are inert,
# while bare keywords, semicolons and table positions are all visible. Unknown
# shapes in a table position fail closed rather than being waved through.
_BANNED_WORDS = {
    # DML / DDL / data movement
    "INSERT", "UPDATE", "DELETE", "MERGE", "TRUNCATE", "CREATE", "DROP",
    "ALTER", "GRANT", "REVOKE", "EXPORT", "LOAD", "INTO",
    "ASSERT_ROWS_MODIFIED", "EXTERNAL_QUERY",
    # scripting (IF/REPEAT are also functions — checked by shape below;
    # FOR is legal in FOR SYSTEM_TIME / PIVOT, and a FOR loop needs DO)
    "CALL", "EXECUTE", "DECLARE", "SET", "BEGIN", "COMMIT", "ROLLBACK",
    "ASSERT", "LOOP", "WHILE", "DO", "ELSEIF", "UNTIL", "RAISE", "RETURN"}
_CLAUSE_END = {"SELECT", "WITH", "WHERE", "GROUP", "HAVING", "QUALIFY", "WINDOW",
               "ORDER", "LIMIT", "FETCH", "UNION", "INTERSECT", "EXCEPT"}
_STRING_START = re.compile(r"(?i)(rb|br|r|b)?('''|\"\"\"|'|\")")
_NUMBER = re.compile(r"0[xX][0-9A-Fa-f_]+|(?:\d[\d_]*\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


def _tokenize_sql(sql):
    """[(kind, value)] with kind WORD|IDENT|STRING|NUMBER|PUNCT|OP.
    Comments vanish; strings and backticked names arrive whole."""
    if not isinstance(sql, str) or not sql.strip():
        raise BigQuerySafetyError("refused: empty SQL")
    tokens, i, n = [], 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
        elif sql.startswith("--", i) or ch == "#":
            i = sql.find("\n", i)
            i = n if i < 0 else i + 1
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            if end < 0:
                raise BigQuerySafetyError("refused: unterminated comment")
            i = end + 2
        elif ch == "`":
            buf, j = [], i + 1
            while j < n and sql[j] != "`":
                if sql[j] == "\\" and j + 1 < n:
                    buf.append(sql[j + 1]); j += 2
                else:
                    buf.append(sql[j]); j += 1
            if j >= n:
                raise BigQuerySafetyError("refused: unterminated backticked identifier")
            tokens.append(("IDENT", "".join(buf))); i = j + 1
        elif (m := _STRING_START.match(sql, i)):
            prefix, quote = (m.group(1) or "").lower(), m.group(2)
            raw, j = "r" in prefix, m.end()
            while j < n and not sql.startswith(quote, j):
                j += 2 if (not raw and sql[j] == "\\") else 1
            if j >= n:
                raise BigQuerySafetyError("refused: unterminated string literal")
            tokens.append(("STRING", sql[i:j + len(quote)])); i = j + len(quote)
        elif ch.isdigit() or (ch == "." and i + 1 < n and sql[i + 1].isdigit()):
            m = _NUMBER.match(sql, i)
            tokens.append(("NUMBER", m.group())); i = m.end()
        elif ch.isalpha() or ch == "_":
            j = i + 1
            while j < n and (sql[j].isalnum() or sql[j] == "_"):
                j += 1
            tokens.append(("WORD", sql[i:j])); i = j
        else:
            tokens.append(("PUNCT" if ch in "()[],;." else "OP", ch)); i += 1
    return tokens


def _word(tokens, i, *words):
    return 0 <= i < len(tokens) and tokens[i][0] == "WORD" \
        and (not words or tokens[i][1].upper() in words)


def _bracket_match(tokens):
    match, stack = {}, []
    for i, (kind, value) in enumerate(tokens):
        if kind != "PUNCT" or value not in "()[]":
            continue
        if value in "([":
            stack.append(i)
        elif not stack or tokens[stack[-1]][1] != ("(" if value == ")" else "["):
            raise BigQuerySafetyError("refused: unbalanced brackets")
        else:
            match[stack.pop()] = i
    if stack:
        raise BigQuerySafetyError("refused: unbalanced brackets")
    return match


def _cte_scopes(tokens, match):
    """Every CTE as (name, scope_start, scope_end), validating that each WITH
    defines SELECT bodies and is followed by SELECT (GoogleSQL also allows
    WITH ... DELETE; this door does not). Scope ends at the enclosing paren,
    so a CTE named like a real table cannot leak into a sibling subquery."""
    ctes = []
    for i in range(len(tokens)):
        if not _word(tokens, i, "WITH") or _word(
                tokens, i + 1, "OFFSET", "DIFFERENTIAL_PRIVACY", "AGGREGATION_THRESHOLD"):
            continue                      # UNNEST ... WITH OFFSET, SELECT WITH ...
        j = i + 2 if _word(tokens, i + 1, "RECURSIVE") else i + 1
        names = []
        while True:
            if j >= len(tokens) or tokens[j][0] not in ("WORD", "IDENT") or "." in tokens[j][1]:
                raise BigQuerySafetyError("refused: malformed WITH clause")
            names.append(tokens[j][1].lower()); j += 1
            if j < len(tokens) and tokens[j] == ("PUNCT", "("):
                j = match[j] + 1          # column list
            if not _word(tokens, j, "AS"):
                raise BigQuerySafetyError("refused: malformed WITH clause (expected AS)")
            j += 1
            if _word(tokens, j, "NOT"):
                j += 1
            if _word(tokens, j, "MATERIALIZED"):
                j += 1
            if j >= len(tokens) or tokens[j] != ("PUNCT", "("):
                raise BigQuerySafetyError("refused: malformed WITH clause (expected a subquery)")
            body = j + 1
            while body < len(tokens) and tokens[body] == ("PUNCT", "("):
                body += 1
            if not _word(tokens, body, "SELECT", "WITH"):
                raise BigQuerySafetyError("refused: a CTE body must be a SELECT")
            j = match[j] + 1
            if j < len(tokens) and tokens[j] == ("PUNCT", ","):
                j += 1; continue
            break
        if not _word(tokens, j, "SELECT"):
            raise BigQuerySafetyError("refused: WITH must be followed by SELECT, "
                                      "never a write")
        enclosing = [close for open_, close in match.items() if open_ < i < close]
        ctes += [(name, i, min(enclosing) if enclosing else len(tokens)) for name in names]
    return ctes


def _allowlist(data_project, datasets):
    if (data_project is None) != (datasets is None):
        raise BigQuerySafetyError("a table allowlist needs both data_project and "
                                  "datasets — half an allowlist is not a weaker one, "
                                  "it is a bug")
    if data_project is None:
        return None
    datasets = [datasets] if isinstance(datasets, str) else list(datasets)
    if not str(data_project).strip() or not datasets:
        raise BigQuerySafetyError("a table allowlist needs a data project and at "
                                  "least one dataset")
    return str(data_project), [str(d) for d in datasets]


def validate_query(sql, data_project=None, datasets=None):
    """The read-only door, run before the dry run. Raises BigQuerySafetyError;
    returns None when the SQL may be priced.

    Always: exactly one statement (a single trailing semicolon is fine),
    SELECT or WITH ... SELECT, no bare DML/DDL/scripting keyword anywhere, no
    table-valued function except UNNEST. With an allowlist, additionally:
    every table in a FROM/JOIN/comma-join position is a CTE in scope or a
    fully-qualified project.dataset.table (or project.dataset.
    INFORMATION_SCHEMA.<view>) inside the allowlist, and every dotted
    backticked path anywhere starts inside it — so a reference this lite
    parser somehow failed to see in table position still cannot point
    outside. Unqualified and two-part references are refused: their project
    would be the billing project's default, which nobody allowlisted."""
    allow = _allowlist(data_project, datasets)
    tokens = _tokenize_sql(sql)
    if tokens and tokens[-1] == ("PUNCT", ";"):
        tokens = tokens[:-1]
    if any(t == ("PUNCT", ";") for t in tokens):
        raise BigQuerySafetyError("refused: multiple statements — the executor runs "
                                  "one SELECT, never a script")
    if not tokens or not _word(tokens, 0, "SELECT", "WITH"):
        raise BigQuerySafetyError("refused: only a single SELECT (or WITH ... SELECT) "
                                  "may run through the BigQuery executor")
    match = _bracket_match(tokens)
    ctes = _cte_scopes(tokens, match)
    for i, (kind, value) in enumerate(tokens):
        if kind != "WORD":
            continue
        word = value.upper()
        # IF(...) and REPEAT(...) are functions the compiler legitimately emits;
        # the scripting forms are never followed by a paren.
        if word in _BANNED_WORDS or (word in ("IF", "REPEAT")
                                     and (i + 1 >= len(tokens) or tokens[i + 1] != ("PUNCT", "("))):
            raise BigQuerySafetyError(
                f"refused: {word} may not run through the read-only BigQuery executor "
                "(a column really named that must be backticked)")

    def check_project_dataset(parts, ref):
        project, allowed = allow
        if parts[0].lower() != project.lower() or parts[1] not in allowed:
            raise BigQuerySafetyError(
                f"refused: table reference {ref!r} is outside the allowlist "
                f"{project}.{{{', '.join(allowed)}}}")

    if allow:
        for kind, value in tokens:
            if kind == "IDENT" and value.count(".") >= 2:
                parts = value.split(".")
                if not all(parts):
                    raise BigQuerySafetyError(f"refused: malformed table reference {value!r}")
                check_project_dataset(parts, value)

    def check_table(parts, at):
        if not allow:
            return
        ref = ".".join(parts)
        if len(parts) == 1 and any(name == parts[0].lower() and lo <= at < hi
                                   for name, lo, hi in ctes):
            return
        if len(parts) < 3 or not all(parts):
            raise BigQuerySafetyError(
                f"refused: table reference {ref!r} is not fully qualified "
                "(project.dataset.table) and is not a CTE in scope")
        if len(parts) > 3 and not (len(parts) == 4 and parts[2].upper() == "INFORMATION_SCHEMA"):
            raise BigQuerySafetyError(f"refused: unrecognized table reference {ref!r}")
        check_project_dataset(parts, ref)

    # Table positions, frame by bracket frame: commas separate tables only in
    # a FROM clause at that frame's own depth (function arguments, IN lists
    # and arrays are deeper frames), and EXTRACT(x FROM y) / TRIM(... FROM y)
    # are not FROM clauses at all.
    frames, expect, i = [{"from": False, "func": None}], False, 0
    while i < len(tokens):
        kind, value = tokens[i]
        word = value.upper() if kind == "WORD" else None
        if expect:
            if word == "LATERAL":
                i += 1; continue
            if (kind, value) == ("PUNCT", "("):
                query = _word(tokens, i + 1, "SELECT", "WITH")
                frames.append({"from": not query, "func": None})
                expect = not query        # (a JOIN b ...): a table is still due
                i += 1; continue
            if word == "UNNEST":
                expect = False; i += 1; continue
            if kind in ("WORD", "IDENT"):
                start, parts = i, []
                while True:
                    parts += tokens[i][1].split("."); i += 1
                    if i + 1 < len(tokens) and tokens[i] == ("PUNCT", ".") \
                            and tokens[i + 1][0] in ("WORD", "IDENT"):
                        i += 1; continue
                    break
                if i < len(tokens) and tokens[i] == ("PUNCT", "("):
                    raise BigQuerySafetyError(
                        f"refused: table-valued function {'.'.join(parts)!r} — only "
                        "UNNEST may stand where a table stands")
                check_table(parts, start)
                expect = False; continue
            raise BigQuerySafetyError("refused: unrecognizable table reference "
                                      f"after FROM/JOIN ({value!r})")
        if kind == "PUNCT" and value in "([":
            frames.append({"from": False,
                           "func": tokens[i - 1][1].upper() if _word(tokens, i - 1) else None})
        elif kind == "PUNCT" and value in ")]":
            frames.pop()
        elif (kind, value) == ("PUNCT", ",") and frames[-1]["from"]:
            expect = True
        elif word == "FROM" and frames[-1]["func"] not in ("EXTRACT", "TRIM"):
            frames[-1]["from"] = expect = True
        elif word == "JOIN":
            frames[-1]["from"] = expect = True
        elif word in _CLAUSE_END:
            frames[-1]["from"] = False
        i += 1
    if expect:
        raise BigQuerySafetyError("refused: dangling FROM/JOIN")


class BigQueryExecutor:
    """The only door to BigQuery. If a query is not executed through here it
    does not exist in the product — that is the cost contract."""

    def __init__(self, client, location="US",
                 per_query_cap_bytes=DEFAULT_PER_QUERY_CAP_BYTES, use_query_cache=True,
                 data_project=None, datasets=None):
        self.client, self.location = client, location
        self.per_query_cap_bytes = int(per_query_cap_bytes)
        self.use_query_cache = use_query_cache
        # No allowlist = statement safety only (a direct, deliberate choice);
        # executor_for_spec always passes one, so no product path is that.
        allow = _allowlist(data_project, datasets)
        self.data_project, self.datasets = allow if allow else (None, None)
        self.history = []      # executed + refused queries, in order

    def _job_config(self, **kw):
        # The real client needs the real config class; a fake client gets a
        # plain namespace, so fake tests never import the google library.
        if type(self.client).__module__.startswith("google."):
            from google.cloud import bigquery
            return bigquery.QueryJobConfig(**kw)
        return SimpleNamespace(**kw)

    def _query(self, sql, config):
        return self.client.query(sql, job_config=config, location=self.location)

    def price(self, sql, purpose="query", cap_bytes=None):
        """Dry run only — free, executes nothing. Returns the cost dict.
        Safety first, before the client is touched: execute() prices through
        here, so a refused statement is never even dry-run."""
        validate_query(sql, self.data_project, self.datasets)
        cap = self.per_query_cap_bytes if cap_bytes is None else min(self.per_query_cap_bytes, int(cap_bytes))
        job = self._query(sql, self._job_config(dry_run=True, use_query_cache=False))
        raw = getattr(job, "total_bytes_processed", None)
        if raw is None:
            raw = getattr(job, "estimated_bytes_processed", None)
        raw = int(raw) if raw is not None else None
        unknown = not raw          # 0 or None: RLS tables dry-run as 0. Unknown, not free.
        estimated = None if unknown else raw
        return {"purpose": purpose, "status": "priced", "sql": sql, "dry_run": True,
                "dry_run_bytes_processed": raw, "estimated_bytes": estimated,
                "estimate_unknown": unknown, "estimated_usd": usd_estimate(estimated),
                "max_bytes_billed": cap, "per_query_cap_bytes": self.per_query_cap_bytes,
                "actual_bytes_billed": None, "actual_bytes_processed": None,
                "cache_hit": None, "job_id": None, "location": self.location,
                "currency": "USD", "pricing_basis": PRICING_BASIS}

    def execute(self, sql, purpose="query", cap_bytes=None, timeout_s=30, row_cap=10000):
        """Price, cap-check, then run. Returns (cols, rows, truncated, cost).
        Raises BigQueryCostRefusal — without executing — when the dry-run
        estimate exceeds the cap, and also when BigQuery itself rejects the
        job for maximum_bytes_billed (the unknown-estimate path: no charge)."""
        cost = self.price(sql, purpose=purpose, cap_bytes=cap_bytes)
        cap = cost["max_bytes_billed"]
        if cap <= 0 or (cost["estimated_bytes"] is not None and cost["estimated_bytes"] > cap):
            cost["status"] = "refused"
            self.history.append(cost)
            raise BigQueryCostRefusal(
                cost,
                f"Refused before billing: this {purpose} would scan "
                f"{_gb(cost['estimated_bytes'])}; the cap is {_gb(cap)}. "
                f"Narrow it (a time filter prunes partitions) or have the workspace "
                f"certifier raise the cap — the question never raises its own budget.",
                cap, kind="over_cap" if cap > 0 else "budget_exhausted")
        # job_timeout_ms, not just a client wait: a timed-out request must not
        # leave a job running (and billing, up to the cap) behind it.
        config = self._job_config(dry_run=False, maximum_bytes_billed=cap,
                                  use_query_cache=self.use_query_cache,
                                  job_timeout_ms=int(timeout_s * 1000))
        try:
            job = self._query(sql, config)
            try:
                result = job.result(timeout=timeout_s)
            except TypeError:                      # minimal duck-typed clients
                result = job.result()
            cols = [f.name for f in (getattr(result, "schema", None) or [])]
            rows = []
            for row in result:
                rows.append(tuple(row))
                if len(rows) > row_cap:
                    break
        except Exception as ex:
            refused = self._cap_rejection(ex, cost, cap, purpose)
            if refused is None:
                raise
            raise refused from ex
        billed = getattr(job, "total_bytes_billed", None)
        processed = getattr(job, "total_bytes_processed", None)
        cost.update(status="executed",
                    actual_bytes_billed=int(billed) if billed is not None else None,
                    actual_bytes_processed=int(processed) if processed is not None else None,
                    cache_hit=getattr(job, "cache_hit", None),
                    job_id=getattr(job, "job_id", None))
        cost["actual_usd_estimate"] = usd_estimate(cost["actual_bytes_billed"])
        self.history.append(cost)
        return cols, rows, len(rows) > row_cap, cost

    def _cap_rejection(self, ex, cost, cap, purpose):
        msg = str(ex)
        low = msg.lower().replace("_", "")
        if not any(k in low for k in ("maximumbytesbilled", "maximum bytes billed",
                                      "limit for bytes billed", "bytes billed exceeds")):
            return None
        m = re.search(r"(\d{6,})\s+or higher required", msg)
        if m and cost["estimated_bytes"] is None:
            cost["estimated_bytes"] = int(m.group(1))
            cost["estimated_usd"] = usd_estimate(cost["estimated_bytes"])
            cost["estimate_unknown"] = False
            cost["estimate_source"] = "bigquery maximum_bytes_billed rejection"
        cost["status"] = "refused"
        self.history.append(cost)
        return BigQueryCostRefusal(
            cost,
            f"Refused before billing: BigQuery rejected this {purpose} at the "
            f"{_gb(cap)} maximum_bytes_billed cap"
            + (f" (it needs {_gb(cost['estimated_bytes'])})" if cost["estimated_bytes"] else "")
            + ". Nothing was charged. Narrow it or have the workspace certifier raise the cap.",
            cap)


# ---------------------------------------------------------------- connection spec
def normalize_spec(spec):
    """The non-secret connection spec, validated. This dict — and only this —
    is what connection.json stores. Credential-shaped input is refused, not
    dropped quietly: a user pasting a key should learn Verity will not take it."""
    spec = dict(spec or {})
    bad = [k for k in ("dsn", "path", "credentials", "service_account", "key", "token",
                       "password", "secret") if spec.get(k)]
    if bad:
        raise ValueError(f"bigquery connections take no credentials ({', '.join(bad)} refused): "
                         "auth is Application Default Credentials on the server "
                         "(gcloud auth application-default login, or "
                         "GOOGLE_APPLICATION_CREDENTIALS in server env)")
    billing = str(spec.get("billing_project") or "").strip()
    data = str(spec.get("data_project") or billing).strip()
    for label, value in (("billing_project", billing), ("data_project", data)):
        if not _PROJECT.match(value or ""):
            raise ValueError(f"{label} {value!r} is not a plain GCP project id "
                             "(letters/digits/hyphens; domain-scoped legacy ids unsupported)")
    datasets = spec.get("datasets") or spec.get("schemas") or []
    if isinstance(datasets, str):
        datasets = [d.strip() for d in datasets.split(",") if d.strip()]
    datasets = list(dict.fromkeys(str(d).strip() for d in datasets if str(d).strip()))
    if not datasets:
        raise ValueError("bigquery needs an explicit dataset allowlist (datasets: [...]) — "
                         "Verity never crawls a whole project")
    for d in datasets:
        if not _DATASET.match(d):
            raise ValueError(f"dataset {d!r} is not a plain BigQuery dataset id")
    location = str(spec.get("location") or "US").strip()
    if not _LOCATION.match(location):
        raise ValueError(f"location {location!r} is not a BigQuery location")
    def _cap(name, default):
        v = spec.get(name)
        if v is None:
            return default
        if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
            raise ValueError(f"{name} must be a positive integer number of bytes")
        return v
    return {"type": "bigquery", "billing_project": billing, "data_project": data,
            "datasets": datasets, "location": location,
            "per_query_cap_bytes": _cap("per_query_cap_bytes", DEFAULT_PER_QUERY_CAP_BYTES),
            "crawl_budget_bytes": _cap("crawl_budget_bytes", DEFAULT_CRAWL_BUDGET_BYTES)}


def connect(billing_project, location="US"):
    """ADC, the client's default chain. No credential is read or logged here;
    if GOOGLE_APPLICATION_CREDENTIALS names a service account in the server
    env, the google library picks it up on its own."""
    try:
        from google.cloud import bigquery
    except ImportError:
        raise RuntimeError("google-cloud-bigquery not installed: "
                           "pip install google-cloud-bigquery")
    return bigquery.Client(project=billing_project, location=location)


def executor_for_spec(spec, client=None):
    """Every product path (profile, anchor, Ask, draft preview) builds its
    executor here, so every one carries the workspace's table allowlist."""
    spec = normalize_spec(spec)
    client = client if client is not None else connect(spec["billing_project"], spec["location"])
    return BigQueryExecutor(client, location=spec["location"],
                            per_query_cap_bytes=spec["per_query_cap_bytes"],
                            data_project=spec["data_project"], datasets=spec["datasets"])


# ---------------------------------------------------------------- metadata crawl
_KINDS = {"TABLE": "table", "VIEW": "view", "MATERIALIZED_VIEW": "materialized_view",
          "EXTERNAL": "external", "SNAPSHOT": "snapshot", "CLONE": "table"}
_SKIP_DISTINCT = {"BYTES", "GEOGRAPHY", "JSON", "INTERVAL", "RANGE"}
_NUMERIC = {"INT64", "FLOAT64", "NUMERIC", "BIGNUMERIC"}
_TEMPORAL = {"DATE", "DATETIME", "TIMESTAMP", "TIME"}
_ENUM_TYPES = {"STRING", "BOOL", "INT64"}


def _column(field):
    ftype = str(getattr(field, "field_type", "") or "").upper()
    mode = str(getattr(field, "mode", "NULLABLE") or "NULLABLE").upper()
    nested = ftype in ("STRUCT", "RECORD") or bool(getattr(field, "fields", None))
    col = {"name": field.name, "type": ftype, "nullable": mode != "REQUIRED",
           "primary_key": False, "foreign_key": None,
           "nested": nested, "repeated": mode == "REPEATED",
           "candidate_key": False}
    col["profile"] = {"distinct_count": None, "null_count": None, "null_rate": None,
                      "pii_suspected": _is_pii(field.name)}
    if nested or col["repeated"]:
        col["profile"]["profile_skipped"] = (
            f"{'repeated' if col['repeated'] else 'nested'} {ftype} field — marked and "
            "skipped; structs/arrays are not dimensions until someone models them")
    return col


def _partitioning(table):
    tp = getattr(table, "time_partitioning", None)
    if tp is not None:
        return {"kind": "time", "type": getattr(tp, "type_", None),
                "field": getattr(tp, "field", None),
                "ingestion_time": getattr(tp, "field", None) is None,
                "require_partition_filter": bool(
                    getattr(tp, "require_partition_filter", None)
                    or getattr(table, "require_partition_filter", None))}
    rp = getattr(table, "range_partitioning", None)
    if rp is not None:
        return {"kind": "range", "type": None, "field": getattr(rp, "field", None),
                "ingestion_time": False,
                "require_partition_filter": bool(getattr(table, "require_partition_filter", None))}
    return None


def crawl_metadata(spec, client):
    """Free API metadata for the allowlisted datasets only. No query runs."""
    spec = normalize_spec(spec)
    notes = [f"BigQuery metadata via API (free; no INFORMATION_SCHEMA queries); "
             f"jobs bill {spec['billing_project']}, data read in place from "
             f"{spec['data_project']}; dataset allowlist {spec['datasets']}",
             "BigQuery has no enforced PK/FK: candidate keys come from approx-distinct "
             "≈ row-count profile evidence, joins are name-inferred at low confidence"]
    tables = []
    for dataset in spec["datasets"]:
        for ref in client.list_tables(f"{spec['data_project']}.{dataset}"):
            table = client.get_table(ref)
            name = table.table_id
            if not _TABLE.match(str(name)):
                notes.append(f"{dataset}.{name}: table id is not a plain identifier — skipped")
                continue
            kind = _KINDS.get(str(getattr(table, "table_type", "TABLE") or "TABLE").upper(),
                              str(getattr(table, "table_type", "table")).lower())
            rows, size = getattr(table, "num_rows", None), getattr(table, "num_bytes", None)
            tables.append({
                "name": name, "schema": dataset, "dataset": dataset,
                "data_project": spec["data_project"],
                "qualified_name": f"{spec['data_project']}.{dataset}.{name}",
                "kind": kind, "is_partition": False,   # a partitioned BQ table IS the parent
                "row_count": int(rows) if rows is not None else None,
                "row_count_approx": False,
                "size_bytes": int(size) if size is not None else None,
                "partitioning": _partitioning(table),
                "clustering_fields": list(getattr(table, "clustering_fields", None) or []),
                "candidate_keys": [],
                "columns": [_column(f) for f in (table.schema or [])]})
            # Sibling context + reasons before any profile SQL exists:
            # bare name / free text on a people table must be counts-only
            # by construction, exactly as in Postgres/SQLite.
            apply_pii_context(tables[-1])
    tables.sort(key=lambda t: t["qualified_name"])
    return {"dialect": "bigquery", "billing_project": spec["billing_project"],
            "data_project": spec["data_project"], "datasets": spec["datasets"],
            "schemas": spec["datasets"], "location": spec["location"],
            "per_query_cap_bytes": spec["per_query_cap_bytes"],
            "crawl_budget_bytes": spec["crawl_budget_bytes"],
            "tables": tables, "crawl_notes": notes}


# ---------------------------------------------------------------- profiling
def _bq_ident(name):
    return "`" + str(name).replace("\\", "\\\\").replace("`", "\\`") + "`"


def _profileable(col):
    return not col["nested"] and not col["repeated"]


def profile_sql(table, sample_percent=None):
    """ONE aggregate query for the whole table. Enum values are gated inside
    the SQL (outer IF on the approx distinct count), so a high-cardinality
    column's values never leave BigQuery; PII columns get no value expression
    at all — not fetched-then-discarded, never selected."""
    cols = [c for c in table["columns"] if _profileable(c)]
    inner, outer = ["COUNT(*) AS _row_count"], ["_row_count"]
    for i, col in enumerate(cols):
        c, t, pii = _bq_ident(col["name"]), col["type"], col["profile"]["pii_suspected"]
        a = f"c{i}"
        inner.append(f"{'NULL' if t in _SKIP_DISTINCT else f'APPROX_COUNT_DISTINCT({c})'} AS {a}_distinct")
        inner.append(f"COUNT(*) - COUNT({c}) AS {a}_nulls")
        minmax = (t in _NUMERIC or t in _TEMPORAL) and not pii
        inner.append(f"{f'MIN({c})' if minmax else 'NULL'} AS {a}_min")
        inner.append(f"{f'MAX({c})' if minmax else 'NULL'} AS {a}_max")
        outer += [f"{a}_distinct", f"{a}_nulls", f"{a}_min", f"{a}_max"]
        if t in _ENUM_TYPES and not pii:
            inner.append(f"APPROX_TOP_COUNT({c}, {ENUM_MAX_DISTINCT + 1}) AS {a}_top")
            outer.append(f"IF({a}_distinct <= {ENUM_MAX_DISTINCT}, {a}_top, NULL) AS {a}_top")
        else:
            outer.append(f"NULL AS {a}_top")
    relation = _bq_ident(table["qualified_name"])
    if sample_percent is not None:
        relation += f" TABLESAMPLE SYSTEM ({sample_percent} PERCENT)"
    return (f"SELECT {', '.join(outer)} FROM (SELECT {', '.join(inner)} FROM {relation})"), cols


def _plan_table(table, spec, executor):
    """Price one table's profile query, or say exactly why it will not run."""
    plan = {"table": table, "action": "skip", "basis": None, "sample_percent": None,
            "sql": None, "columns": [], "estimated_bytes": None, "estimate_unknown": False,
            "reserved_bytes": 0, "skip_reason": None}
    def skip(reason, **kw):
        plan.update(skip_reason=reason, **kw)
        return plan
    if table["kind"] not in ("table", "view", "materialized_view"):
        return skip(f"kind {table['kind']} is metadata-only in Sprint 9 (not profiled)")
    if not any(_profileable(c) for c in table["columns"]):
        return skip("no profileable columns (all nested/repeated, or none)")
    if table["row_count"] == 0:
        return skip("table is empty (0 rows in metadata) — nothing to scan")
    part = table.get("partitioning") or {}
    if part.get("require_partition_filter"):
        return skip("table requires a partition filter and profiling does not invent one "
                    "(no honest date range is known at crawl time) — structure only")
    cap, size = spec["per_query_cap_bytes"], table.get("size_bytes")
    if table["kind"] == "table" and size and size > cap:
        # Aim the sample at half the per-query cap; TABLESAMPLE granularity is
        # coarse, so the dry run below still has the final word.
        plan["sample_percent"] = round(max(0.1, min(50.0, cap * 0.5 / size * 100)), 4)
        plan["basis"] = "tablesample"
    else:
        plan["basis"] = "full"
    plan["sql"], plan["columns"] = profile_sql(table, plan["sample_percent"])
    try:
        priced = executor.price(plan["sql"], purpose=f"profile {table['qualified_name']}")
    except Exception as ex:
        return skip(f"profile dry run failed ({type(ex).__name__}: {' '.join(str(ex).split())[:200]})")
    plan["estimated_bytes"] = priced["estimated_bytes"]
    plan["estimate_unknown"] = priced["estimate_unknown"]
    if priced["estimated_bytes"] is not None and priced["estimated_bytes"] > cap:
        return skip(f"profile would scan {_gb(priced['estimated_bytes'])}, over the "
                    f"{_gb(cap)} per-query cap"
                    + (" even sampled" if plan["basis"] == "tablesample" else "")
                    + " — structure and metadata counts only")
    plan["action"] = "profile"
    # Unknown estimate: reserve the whole per-query cap. Known: at least
    # BigQuery's 10 MB minimum per table referenced — approving the exact
    # dry-run sum live (Sprint 9 theLook) let small tables' minimums eat
    # the approval and starve later tables of profiling. The approval
    # number is a worst case the caps can enforce, not a hopeful estimate.
    plan["reserved_bytes"] = (max(priced["estimated_bytes"], MIN_BILLED_BYTES_PER_TABLE)
                              if priced["estimated_bytes"] is not None else cap)
    return plan


def _preview(spec, graph, plans):
    def table_view(plan):
        t = plan["table"]
        return {"qualified_name": t["qualified_name"], "dataset": t["dataset"],
                "name": t["name"], "kind": t["kind"], "row_count": t["row_count"],
                "size_bytes": t["size_bytes"], "partitioning": t["partitioning"],
                "clustering_fields": t["clustering_fields"],
                "columns": [{"name": c["name"], "type": c["type"], "nullable": c["nullable"],
                             "nested": c["nested"], "repeated": c["repeated"],
                             "pii_suspected": c["profile"]["pii_suspected"],
                             "pii_reason": c["profile"].get("pii_reason")}
                            for c in t["columns"]],
                "profile": {"action": plan["action"], "basis": plan["basis"],
                            "sample_percent": plan["sample_percent"],
                            "estimated_bytes": plan["estimated_bytes"],
                            "estimate_unknown": plan["estimate_unknown"],
                            "reserved_bytes": plan["reserved_bytes"],
                            "estimated_usd": usd_estimate(plan["reserved_bytes"] or None),
                            "skip_reason": plan["skip_reason"], "sql": plan["sql"]}}
    reserved = sum(p["reserved_bytes"] for p in plans)
    known = sum(p["estimated_bytes"] for p in plans
                if p["action"] == "profile" and p["estimated_bytes"] is not None)
    return {**{k: spec[k] for k in ("type", "billing_project", "data_project", "datasets",
                                     "location", "per_query_cap_bytes", "crawl_budget_bytes")},
            "tables": [table_view(p) for p in plans],
            "table_count": len(plans),
            "profile_query_count": sum(1 for p in plans if p["action"] == "profile"),
            "total_estimated_bytes": known,
            "total_reserved_bytes": reserved,
            "unknown_estimate_count": sum(1 for p in plans
                                          if p["action"] == "profile" and p["estimate_unknown"]),
            "estimated_usd": usd_estimate(reserved),
            "estimated_usd_basis": "total_reserved_bytes (dry-run estimates, each at least the 10 MB "
                                   "per-table minimum; unknown estimates reserve the full per-query cap)",
            "within_crawl_budget": reserved <= spec["crawl_budget_bytes"],
            "currency": "USD", "pricing_basis": PRICING_BASIS,
            "crawl_notes": graph["crawl_notes"], "approval_required": True,
            "note": "dry runs only — no workspace created, nothing billed. Approve "
                    "total_reserved_bytes (or more, up to crawl_budget_bytes) to crawl."}


def _prepare(spec, client=None):
    spec = normalize_spec(spec)
    executor = executor_for_spec(spec, client=client)
    graph = crawl_metadata(spec, executor.client)
    plans = [_plan_table(t, spec, executor) for t in graph["tables"]]
    return spec, executor, graph, plans, _preview(spec, graph, plans)


def preview_connection(spec, client=None):
    """Metadata + a priced profile plan. Creates nothing, bills nothing."""
    return _prepare(spec, client=client)[4]


def _top_values(top):
    values = []
    for item in top or []:
        v = item.get("value") if isinstance(item, dict) else (
            getattr(item, "value", None) if hasattr(item, "value")
            else (item[0] if isinstance(item, (list, tuple)) and item else None))
        if v is not None:
            values.append(_jsonable(v))
    try:
        return sorted(set(values))
    except TypeError:
        return sorted({str(v): v for v in values}.values(), key=lambda v: str(v))


def _apply_profile(plan, cols, rows):
    table = plan["table"]
    row = dict(zip(cols, rows[0])) if rows else {}
    profiled = int(row.get("_row_count") or 0)
    table["profile_basis"] = {"basis": plan["basis"], "sample_percent": plan["sample_percent"],
                              "profiled_rows": profiled,
                              "note": ("TABLESAMPLE: distinct/enum numbers describe the "
                                       "sample, not the table" if plan["basis"] == "tablesample"
                                       else "full table; distinct counts are APPROX_COUNT_DISTINCT")}
    if plan["basis"] == "full" and table["row_count"] is None:
        table["row_count"] = profiled       # views have no metadata row count
    for i, col in enumerate(plan["columns"]):
        prof, a = col["profile"], f"c{i}"
        distinct, nulls = row.get(f"{a}_distinct"), row.get(f"{a}_nulls")
        prof["distinct_count"] = int(distinct) if distinct is not None else None
        prof["distinct_count_approx"] = True
        prof["null_count"] = int(nulls) if nulls is not None else None
        prof["null_rate"] = (round(prof["null_count"] / profiled, 4)
                             if profiled and prof["null_count"] is not None else None)
        if col["type"] in _SKIP_DISTINCT:
            prof["profile_skipped"] = f"type {col['type']} not profiled for distinct/values (null count only)"
        if prof["pii_suspected"]:
            continue                        # counts only, by construction of the SQL
        for key in ("min", "max"):
            if row.get(f"{a}_{key}") is not None:
                prof[key] = _jsonable(row[f"{a}_{key}"])
        if col["type"] in _ENUM_TYPES and prof["distinct_count"] is not None \
                and prof["distinct_count"] <= ENUM_MAX_DISTINCT:
            prof["observed_values"] = _top_values(row.get(f"{a}_top"))
            prof["observed_values_approx"] = True   # APPROX_TOP_COUNT; a rare value can be missed
    # Candidate keys: approx-distinct ≈ profiled rows, no nulls. Evidence,
    # not a constraint — the draft says candidate, a human confirms.
    if profiled:
        for col in plan["columns"]:
            prof = col["profile"]
            if prof["distinct_count"] is not None and prof["null_count"] == 0 \
                    and prof["distinct_count"] >= 0.98 * profiled \
                    and col["type"] not in _SKIP_DISTINCT:
                col["candidate_key"] = True
                col["candidate_key_evidence"] = (
                    f"approx distinct {prof['distinct_count']:,} ≈ {profiled:,} profiled rows, "
                    f"0 nulls ({plan['basis']} basis) — candidate only, BigQuery enforces no PK")
                table["candidate_keys"].append(col["name"])


def crawl_bigquery(spec, approved_crawl_budget_bytes=None, client=None):
    """Re-price on the server, enforce the approval, then profile. Raises
    CrawlBudgetError (with the fresh preview) rather than crawling unapproved
    or over budget. One table failing to profile never kills the crawl."""
    spec, executor, graph, plans, preview = _prepare(spec, client=client)
    if approved_crawl_budget_bytes is None:
        raise CrawlBudgetError(
            "crawl_approval_required",
            f"a BigQuery crawl needs budget approval first: this one prices at up to "
            f"{_gb(preview['total_reserved_bytes'])} "
            f"({preview['profile_query_count']} profile queries). Preview it, then send "
            f"approved_crawl_budget_bytes.", preview)
    if isinstance(approved_crawl_budget_bytes, bool) \
            or not isinstance(approved_crawl_budget_bytes, int) \
            or approved_crawl_budget_bytes < 0:
        raise ValueError("approved_crawl_budget_bytes must be a non-negative integer")
    ceiling = min(approved_crawl_budget_bytes, spec["crawl_budget_bytes"])
    if preview["total_reserved_bytes"] > ceiling:
        which = ("the crawl budget" if spec["crawl_budget_bytes"] <= approved_crawl_budget_bytes
                 else "what was approved")
        raise CrawlBudgetError(
            "crawl_budget_exceeded",
            f"re-priced on the server: this crawl would scan up to "
            f"{_gb(preview['total_reserved_bytes'])}, over {which} ({_gb(ceiling)}). "
            f"Nothing was crawled or billed. Raise the approval/budget deliberately, "
            f"or allowlist fewer datasets.", preview)
    spent = 0
    for plan in plans:
        table = plan["table"]
        if plan["action"] != "profile":
            table["profile_skipped"] = plan["skip_reason"]
            for col in table["columns"]:
                col["profile"].setdefault("profile_skipped", plan["skip_reason"])
            if table["row_count"] == 0:
                for col in table["columns"]:
                    if _profileable(col):
                        col["profile"].update(distinct_count=0, null_count=0, null_rate=None)
            graph["crawl_notes"].append(f"{table['qualified_name']}: {plan['skip_reason']}")
            continue
        try:
            # Clamp to what remains of the approval: even if an earlier query
            # billed its 10 MB minimums, the total cannot pass the ceiling.
            cols, rows, _, cost = executor.execute(
                plan["sql"], purpose=f"profile {table['qualified_name']}",
                cap_bytes=ceiling - spent, timeout_s=120, row_cap=1)
        except Exception as ex:
            reason = (ex.reason if isinstance(ex, BigQueryCostRefusal)
                      else f"profiling failed ({type(ex).__name__}: {' '.join(str(ex).split())[:200]})")
            table["profile_skipped"] = reason
            for col in table["columns"]:
                col["profile"].setdefault("profile_skipped", reason)
            graph["crawl_notes"].append(f"{table['qualified_name']}: {reason}")
            continue
        spent += (cost["actual_bytes_billed"] if cost["actual_bytes_billed"] is not None
                  else (cost["estimated_bytes"] or cost["max_bytes_billed"]))
        table["profile_cost"] = {k: cost[k] for k in
                                 ("estimated_bytes", "estimate_unknown", "actual_bytes_billed",
                                  "actual_bytes_processed", "max_bytes_billed", "cache_hit", "job_id")}
        _apply_profile(plan, cols, rows)
    graph["cost"] = {**summarize_costs(executor.history, spec["per_query_cap_bytes"]),
                     "approved_crawl_budget_bytes": approved_crawl_budget_bytes,
                     "crawl_budget_bytes": spec["crawl_budget_bytes"],
                     "total_reserved_bytes": preview["total_reserved_bytes"]}
    return graph
