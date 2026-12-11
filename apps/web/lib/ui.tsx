"use client";
// Shared API client + small components for the Verity web UI.
// The API base is NEXT_PUBLIC_VERITY_API, defaulting to the local API.
// Hosted, it is the relative "/api/backend" (same origin; app/api/backend
// proxies to the private Python service and adds the server-side API key).
// Nothing secret may ever go in NEXT_PUBLIC_* — it ships to the browser.
// Note: the API's CORS allowlist currently covers http://localhost:3000,
// so run the web app on port 3000 for browser calls to succeed.
import { CSSProperties, useEffect, useState } from "react";

export const API =
  process.env.NEXT_PUBLIC_VERITY_API || "http://localhost:8000";

export class ApiError extends Error {
  status: number;
  errorName: string | null;
  detail: string;
  /** The parsed response body, when there was one. Some refusals carry
   *  more than a sentence — a re-priced BigQuery crawl 422 carries the
   *  server's fresh `crawl_preview`, which the UI must re-render for
   *  re-approval rather than toast away. */
  body: any;
  constructor(status: number, errorName: string | null, detail: string, body?: any) {
    super(detail);
    this.status = status;
    this.errorName = errorName;
    this.detail = detail;
    this.body = body ?? null;
  }
}

/** Call the Verity API. On failure, throws ApiError carrying the server's
 *  detail text verbatim ({error, detail} or FastAPI {detail}), so blocked
 *  reasons can be shown to the human exactly as the API stated them. */
export async function api(path: string, init?: RequestInit): Promise<any> {
  let r: Response;
  try {
    r = await fetch(`${API}${path}`, {
      headers: { "Content-Type": "application/json" },
      ...init,
    });
  } catch {
    throw new ApiError(
      0,
      "unreachable",
      `API not reachable at ${API} — is it running? (uvicorn apps.api.main:app --port 8000)`
    );
  }
  const text = await r.text();
  let body: any = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    body = null;
  }
  if (!r.ok) {
    let detail: string;
    if (body && typeof body.detail === "string") detail = body.detail;
    else if (body && body.detail !== undefined)
      detail = JSON.stringify(body.detail, null, 2);
    else if (body && body.error) detail = String(body.error);
    else detail = text || `HTTP ${r.status}`;
    throw new ApiError(r.status, body?.error ?? null, detail, body);
  }
  return body;
}

export const post = (path: string, body: any) =>
  api(path, { method: "POST", body: JSON.stringify(body) });
export const patch = (path: string, body: any) =>
  api(path, { method: "PATCH", body: JSON.stringify(body) });

// ---- shared styles (plain inline styles, deliberately) ----
export const S: Record<string, CSSProperties> = {
  main: { fontFamily: "system-ui, sans-serif", padding: 32, maxWidth: 960, margin: "0 auto", lineHeight: 1.45, color: "#1a1a1a" },
  card: { border: "1px solid #ccc", borderRadius: 8, padding: 16, marginTop: 20 },
  warn: { border: "1px solid #b45309", background: "#fffbeb", borderRadius: 8, padding: 12, marginTop: 12 },
  danger: { border: "1px solid #b91c1c", background: "#fef2f2", borderRadius: 8, padding: 12, marginTop: 12 },
  ok: { border: "1px solid #15803d", background: "#f0fdf4", borderRadius: 8, padding: 12, marginTop: 12 },
  // Cost refusals get their own colour on purpose: "too expensive to run
  // unbudgeted" is not "governance said no", and the two must never blur.
  cost: { border: "1px solid #7c3aed", background: "#f5f3ff", borderRadius: 8, padding: 12, marginTop: 12 },
  muted: { color: "#555", fontSize: 14 },
  input: { padding: 8, border: "1px solid #aaa", borderRadius: 4, fontSize: 14 },
  button: { padding: "8px 16px", borderRadius: 4, border: "1px solid #333", background: "#1a1a1a", color: "#fff", cursor: "pointer", fontSize: 14 },
  buttonPlain: { padding: "8px 16px", borderRadius: 4, border: "1px solid #888", background: "#fff", cursor: "pointer", fontSize: 14 },
  sql: { whiteSpace: "pre-wrap", background: "#111", color: "#eee", padding: 12, borderRadius: 6, fontSize: 13, overflowX: "auto" },
  label: { display: "block", fontWeight: 600, marginTop: 14, marginBottom: 4, fontSize: 14 },
  table: { borderCollapse: "collapse", marginTop: 8, fontSize: 14 },
  th: { border: "1px solid #ccc", padding: "6px 10px", textAlign: "left", background: "#f5f5f5" },
  td: { border: "1px solid #ccc", padding: "6px 10px", verticalAlign: "top" },
};

export function ErrorBox({ error, title }: { error: any; title?: string }) {
  if (!error) return null;
  const detail = error instanceof ApiError ? error.detail : String(error?.message || error);
  const name = error instanceof ApiError ? error.errorName : null;
  const status = error instanceof ApiError && error.status ? ` (HTTP ${error.status})` : "";
  return (
    <div style={S.danger} role="alert">
      <strong>{title || "The API refused this"}{name ? ` — ${name}` : ""}{status}:</strong>
      <pre style={{ whiteSpace: "pre-wrap", margin: "8px 0 0", fontFamily: "inherit" }}>{detail}</pre>
    </div>
  );
}

export function RowsTable({ rows }: { rows: any[] }) {
  if (!rows || rows.length === 0) return <p style={S.muted}>No rows returned.</p>;
  const cols = Object.keys(rows[0]);
  return (
    <div style={{ overflowX: "auto" }}>
      <table style={S.table}>
        <thead>
          <tr>{cols.map((c) => <th key={c} style={S.th}>{c}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i}>
              {cols.map((c) => (
                <td key={c} style={S.td}>{row[c] === null || row[c] === undefined ? "—" : String(row[c])}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function fmtConfidence(c: any): string {
  if (c === null || c === undefined || c === "") return "unknown";
  const n = Number(c);
  if (Number.isNaN(n)) return String(c);
  return n <= 1 ? `${Math.round(n * 100)}% (${n})` : `${n}%`;
}

/** The reviewer's name: asked once, remembered in localStorage, recorded
 *  by the API as editor / certifier / reviewer on every action. */
export function useReviewer(): [string, (v: string) => void] {
  const [name, setName] = useState("");
  useEffect(() => {
    try { setName(window.localStorage.getItem("verity.reviewer") || ""); } catch { /* private mode */ }
  }, []);
  const set = (v: string) => {
    setName(v);
    try { window.localStorage.setItem("verity.reviewer", v); } catch { /* ignore */ }
  };
  return [name, set];
}

export function ReviewerField({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <div>
      <label style={S.label} htmlFor="reviewer">Your name or email</label>
      <input id="reviewer" style={{ ...S.input, width: 320 }} value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder="e.g. jane@company.com" />
      <span style={{ ...S.muted, marginLeft: 8 }}>
        Recorded in the audit trail as editor / certifier / reviewer. Remembered on this browser.
      </span>
    </div>
  );
}

// ---- Sprint 9: cost, shown wherever bytes were priced or billed ----
// Bytes are decimal, matching the backend's display copy (1 GB =
// 1,000,000,000 bytes). USD always comes from the server's cost object
// with its pricing_basis — the UI never hard-codes a price, and never
// says "charged": the free first 1 TiB/month means these are list-price
// equivalents. Non-BigQuery results carry cost:null / warnings:[], so
// these components render nothing for Postgres/SQLite/demo.

export function fmtBytes(n: any): string {
  if (n === null || n === undefined) return "unknown";
  const b = Number(n);
  if (Number.isNaN(b)) return String(n);
  if (b === 0) return "0 bytes";
  if (Math.abs(b) >= 1e12) return `${(b / 1e12).toFixed(2)} TB`;
  if (Math.abs(b) >= 1e9) return `${(b / 1e9).toFixed(2)} GB`;
  if (Math.abs(b) >= 1e6) return `${(b / 1e6).toFixed(1)} MB`;
  if (Math.abs(b) >= 1e3) return `${(b / 1e3).toFixed(1)} KB`;
  return `${b.toLocaleString("en-US")} bytes`;
}

/** "1.00 GB (1,000,000,000 bytes)" — the human number and the exact one,
 *  because caps and approvals are exact-byte decisions. */
export function fmtBytesExact(n: any): string {
  if (n === null || n === undefined) return "unknown";
  return `${fmtBytes(n)} (${Number(n).toLocaleString("en-US")} bytes)`;
}

export function fmtUsd(n: any): string {
  if (n === null || n === undefined) return "unknown";
  const v = Number(n);
  if (Number.isNaN(v)) return String(n);
  if (v === 0) return "$0";
  if (Math.abs(v) >= 100) return `$${v.toFixed(2)}`;
  // Server rounds USD to 6dp; keep that precision, drop trailing zeros.
  return `$${v.toFixed(6).replace(/0+$/, "").replace(/\.$/, "")}`;
}

export function CostWarnings({ warnings }: { warnings?: string[] | null }) {
  if (!warnings || warnings.length === 0) return null;
  return (
    <div style={S.warn} role="note">
      <strong>Cost warning{warnings.length > 1 ? "s" : ""}</strong>
      <ul style={{ margin: "6px 0 0" }}>
        {warnings.map((w, i) => <li key={i}>{w}</li>)}
      </ul>
    </div>
  );
}

const USD_BASIS: Record<string, string> = {
  actual_bytes_billed: "based on actual bytes billed",
  dry_run_estimate: "based on the dry-run estimate (nothing executed)",
};

/** One cost object (answer, draft preview, or crawl), headline first:
 *  what billed, what was estimated, the cap it ran under, cache hits,
 *  then every query that made up the number — a time-anchor probe bills
 *  too, and hiding it would make the price a lie. */
export function CostPanel({ cost, title }: { cost: any; title?: string }) {
  if (!cost) return null;
  const queries: any[] = cost.queries || [];
  const cacheHits = queries.filter((q) => q.cache_hit);
  return (
    <div style={{ marginTop: 14 }}>
      <strong>{title || "What this cost"}</strong>
      <ul style={{ margin: "6px 0" }}>
        {cost.actual_bytes_billed !== null && cost.actual_bytes_billed !== undefined ? (
          <li>
            <strong>Bytes billed: {fmtBytesExact(cost.actual_bytes_billed)}</strong>
            {cost.actual_bytes_processed !== null && cost.actual_bytes_processed !== undefined
              && cost.actual_bytes_processed !== cost.actual_bytes_billed
              ? <> · bytes processed: {fmtBytesExact(cost.actual_bytes_processed)}</> : null}
          </li>
        ) : (
          <li><strong>Nothing executed, nothing billed.</strong></li>
        )}
        <li>
          Dry-run estimate:{" "}
          {cost.estimated_bytes === null || cost.estimated_bytes === undefined
            ? "unknown (BigQuery dry-ran 0 bytes — that means unknown, never free; the cap still applied)"
            : `${fmtBytesExact(cost.estimated_bytes)}${cost.estimate_unknown ? " in known estimates, plus at least one unknown estimate (capped, not free)" : ""}`}
        </li>
        <li>
          List-price equivalent: <strong>{fmtUsd(cost.estimated_usd)}</strong>
          {cost.estimated_usd_basis
            ? ` (${USD_BASIS[cost.estimated_usd_basis] || cost.estimated_usd_basis})` : ""}
          {" "}— not necessarily a charge; see the pricing basis below.
        </li>
        {cost.per_query_cap_bytes !== undefined && cost.per_query_cap_bytes !== null && (
          <li>Per-query cap: {fmtBytesExact(cost.per_query_cap_bytes)}</li>
        )}
        {cost.approved_crawl_budget_bytes !== undefined && (
          <li>
            Crawl approved up to {fmtBytesExact(cost.approved_crawl_budget_bytes)}
            {cost.total_reserved_bytes !== undefined
              ? <> · reserved at approval: {fmtBytesExact(cost.total_reserved_bytes)}</> : null}
            {cost.crawl_budget_bytes !== undefined
              ? <> · crawl budget ceiling: {fmtBytesExact(cost.crawl_budget_bytes)}</> : null}
          </li>
        )}
        <li>
          {cost.query_count ?? queries.length} quer{(cost.query_count ?? queries.length) === 1 ? "y" : "ies"} priced
          {queries.length > 1 ? " (each one below — probes bill too)" : ""}
          {cacheHits.length > 0
            ? <> · <strong>{cacheHits.length} cache hit{cacheHits.length > 1 ? "s" : ""} (cached queries bill 0 bytes)</strong></>
            : ""}
        </li>
      </ul>
      {queries.length > 0 && (
        <details open={queries.length <= 2}>
          <summary style={{ cursor: "pointer", fontSize: 14 }}>
            Per-query costs ({queries.length})
          </summary>
          <div style={{ overflowX: "auto" }}>
            <table style={S.table}>
              <thead>
                <tr>
                  <th style={S.th}>Query</th><th style={S.th}>Status</th>
                  <th style={S.th}>Estimated</th><th style={S.th}>Billed</th>
                  <th style={S.th}>Cap applied</th><th style={S.th}>List-price equiv.</th>
                  <th style={S.th}>Cache</th>
                </tr>
              </thead>
              <tbody>
                {queries.map((q, i) => (
                  <tr key={i}>
                    <td style={S.td}>
                      {q.purpose || "query"}
                      {q.job_id ? <div style={S.muted}>job {q.job_id}{q.location ? ` · ${q.location}` : ""}</div> : null}
                    </td>
                    <td style={S.td}><strong>{q.status || "—"}</strong></td>
                    <td style={S.td}>
                      {q.estimate_unknown || q.estimated_bytes === null || q.estimated_bytes === undefined
                        ? `unknown — capped at ${fmtBytes(q.max_bytes_billed ?? q.per_query_cap_bytes)}`
                        : fmtBytesExact(q.estimated_bytes)}
                    </td>
                    <td style={S.td}>
                      {q.actual_bytes_billed === null || q.actual_bytes_billed === undefined
                        ? "— (did not run)" : fmtBytesExact(q.actual_bytes_billed)}
                    </td>
                    <td style={S.td}>{fmtBytesExact(q.max_bytes_billed ?? q.per_query_cap_bytes)}</td>
                    <td style={S.td}>{fmtUsd(q.actual_usd_estimate ?? q.estimated_usd)}</td>
                    <td style={S.td}>{q.cache_hit ? <strong>cache hit — 0 billed</strong> : "no"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
      {cost.pricing_basis && <p style={S.muted}>Pricing basis: {cost.pricing_basis}</p>}
    </div>
  );
}

/** The over-cap state, first-class and distinct from a governance
 *  refusal: the definition is fine, the price was not approved. Shows
 *  estimate vs cap and points at the certifier's deliberate budget
 *  control — never a "retry with a bigger cap" button, because a
 *  question never raises its own budget. */
export function CostRefusal({
  refusal, budgetsHref,
}: {
  refusal: any;
  budgetsHref?: string;
}) {
  if (!refusal) return null;
  const cap = refusal.cap_bytes ?? refusal.per_query_cap_bytes;
  return (
    <div style={{ marginTop: 10 }}>
      <table style={S.table}>
        <tbody>
          <tr>
            <th style={S.th}>Would have scanned</th>
            <td style={S.td}>
              <strong>
                {refusal.estimated_bytes === null || refusal.estimated_bytes === undefined
                  ? "unknown (0-byte dry run — BigQuery itself rejected it at the cap)"
                  : fmtBytesExact(refusal.estimated_bytes)}
              </strong>
              {refusal.estimated_usd !== null && refusal.estimated_usd !== undefined
                ? <> · {fmtUsd(refusal.estimated_usd)} list-price equivalent</> : null}
            </td>
          </tr>
          <tr>
            <th style={S.th}>Cap it exceeded</th>
            <td style={S.td}><strong>{fmtBytesExact(cap)}</strong>
              {refusal.per_query_cap_bytes !== undefined && refusal.per_query_cap_bytes !== cap
                ? <> (per-query cap {fmtBytesExact(refusal.per_query_cap_bytes)})</> : null}
            </td>
          </tr>
          <tr>
            <th style={S.th}>Which query</th>
            <td style={S.td}>
              {refusal.purpose || "query"}
              {refusal.purpose === "time anchor"
                ? " — even the probe that finds the latest date was too expensive, so Verity refused rather than guessing a period"
                : ""}
              {refusal.kind === "budget_exhausted" ? " · budget exhausted" : ""}
            </td>
          </tr>
        </tbody>
      </table>
      <p style={{ margin: "10px 0 0" }}>
        Nothing ran and nothing was billed for this query. Narrow it — a time filter prunes
        partitions — or, if the scan is genuinely worth it, the workspace certifier can
        deliberately raise the cap in the workspace budget settings. That is an audited
        decision made away from the question; there is no button here that raises the
        budget and retries.
        {budgetsHref ? <> <a href={budgetsHref}>Open workspace budget settings →</a></> : null}
      </p>
    </div>
  );
}

function Lineage({ lineage }: { lineage: any }) {
  if (!lineage) return null;
  if (typeof lineage !== "object") return <p>{String(lineage)}</p>;
  return (
    <ul style={{ margin: "4px 0" }}>
      {Object.entries(lineage).filter(([k]) => k !== "derived").map(([k, v]) => (
        <li key={k}>
          <strong>{k}:</strong>{" "}
          {Array.isArray(v) ? (v.length ? v.map(String).join(", ") : "—")
            : v === null || v === undefined ? "—"
            : typeof v === "object" ? JSON.stringify(v)
            : String(v)}
        </li>
      ))}
      {lineage.derived && (
        <li>
          <strong>derived ratio</strong> on <code>{lineage.derived.base_table}</code>
          <ul>
            {(["numerator", "denominator"] as const).map((role) => {
              const p = lineage.derived[role] || {};
              return (
                <li key={role}>
                  {role}: <code>{p.name}</code> v{p.bound_version}
                  {p.label ? ` — ${p.label}` : ""}
                  {p.sql_fragment ? <pre style={S.sql}>{p.sql_fragment}</pre> : null}
                </li>
              );
            })}
          </ul>
          <span style={S.muted}>Zero denominator: {lineage.derived.zero_denominator}</span>
        </li>
      )}
    </ul>
  );
}

/** Ask box + result. Refusals and clarifications are first-class results,
 *  rendered as such — never as errors. So is an over-cap cost refusal
 *  (HTTP 200): the definition was fine, the price was not approved, and
 *  it renders in its own colour with estimate vs cap. `path` is the ask
 *  endpoint; `budgetsHref` points a certifier at the deliberate budget
 *  settings (a link, never a retry-with-bigger-cap button). */
export function AskBox({
  path, placeholder, budgetsHref,
}: {
  path: string; placeholder?: string; budgetsHref?: string;
}) {
  const [q, setQ] = useState("");
  const [res, setRes] = useState<any>(null);
  const [err, setErr] = useState<any>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: any) {
    e.preventDefault();
    if (!q.trim()) return;
    setBusy(true); setErr(null); setRes(null);
    try {
      setRes(await post(path, { question: q.trim() }));
    } catch (ex) {
      setErr(ex);
    }
    setBusy(false);
  }

  const statusStyle = (s: string): CSSProperties =>
    s === "answer" ? S.ok : s === "clarify" ? S.warn : s === "refuse" ? S.danger
    : s === "cost_refusal" ? S.cost : S.card;
  const statusText = (s: string) =>
    s === "answer" ? "Answered from certified definitions"
    : s === "clarify" ? "Needs clarification — Verity will not guess"
    : s === "refuse" ? "Refused — no certified definition covers this, or governance blocked it"
    : s === "cost_refusal"
      ? "Refused before billing — over the byte cap. This is a cost refusal, not a governance one: the certified definition covers the question, the scan was simply not budgeted"
    : s;

  return (
    <div>
      <form onSubmit={submit} style={{ display: "flex", gap: 8 }}>
        <input value={q} onChange={(e) => setQ(e.target.value)}
          placeholder={placeholder || "Ask a question about the certified metrics…"}
          style={{ ...S.input, flex: 1 }} aria-label="Question" />
        <button disabled={busy} style={S.button}>{busy ? "Asking…" : "Ask"}</button>
      </form>
      <ErrorBox error={err} title="Ask failed" />
      {res && (
        <section style={statusStyle(res.status)}>
          <p style={{ marginTop: 0 }}>
            <strong>{String(res.status || "unknown").toUpperCase()}</strong>
            {" — "}{statusText(res.status)}
          </p>
          <p>{res.answer}</p>
          {res.status === "cost_refusal" && (
            <CostRefusal refusal={res.refusal} budgetsHref={budgetsHref} />
          )}
          <CostWarnings warnings={res.warnings} />
          {res.status === "answer" && <RowsTable rows={res.rows || []} />}
          {/* Cost rides on answers, cost refusals, and even governance
              refusals whose time-anchor probe already billed bytes. */}
          <CostPanel cost={res.cost}
            title={res.status === "cost_refusal" ? "The price it refused" : "What this cost"} />
          {res.definitions?.length > 0 && (
            <div style={{ marginTop: 16 }}>
              <strong>
                {res.status === "cost_refusal"
                  ? "Certified definitions it would have used"
                  : "Certified definitions used"}
              </strong>
              <ul>
                {res.definitions.map((d: any) => (
                  <li key={d.name}>
                    <strong>{d.name} v{d.version}</strong>
                    {d.label ? ` — ${d.label}` : ""}
                    {d.description ? <div style={S.muted}>{d.description}</div> : null}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {res.sql && (
            <div style={{ marginTop: 12 }}>
              <strong>
                {res.status === "answer" ? "SQL that ran"
                  : res.status === "cost_refusal" ? "SQL that would have run — it did not run"
                  : "SQL considered — not executed"}
              </strong>
              <pre style={S.sql}>{res.sql}</pre>
            </div>
          )}
          {res.lineage && (
            <div style={{ marginTop: 12 }}>
              <strong>Lineage</strong>
              <Lineage lineage={res.lineage} />
            </div>
          )}
          {res.query_id && <p style={S.muted}>Query id: {res.query_id} (recorded in the audit log)</p>}
        </section>
      )}
    </div>
  );
}

export function ConnectionTest({ test }: { test: any }) {
  if (!test) return null;
  if (test.can_write) {
    return (
      <div style={S.danger} role="alert">
        <strong>Warning: this database role can write.</strong>
        <p style={{ margin: "6px 0 0" }}>
          Verity only ever issues read-only queries, but the credential you connected with
          has write permission. A read-only role is the pilot requirement — reconnect with
          one before using this workspace for anything real.
          {test.note ? <> Connection test note: {test.note}</> : null}
        </p>
      </div>
    );
  }
  // can_write === null is BigQuery being honest: write access was not
  // probed, because probing means attempting a write. Never render that
  // as "read-only ✓" — render the note.
  const unprobed = test.can_write === null || test.can_write === undefined;
  return (
    <div style={test.ok === false ? S.danger : unprobed ? S.warn : S.ok}>
      <strong>
        Connection test: {test.ok === false ? "failed"
          : unprobed ? "ok — write access not probed (not a read-only guarantee)"
          : "ok, read-only"}.
      </strong>
      {test.note ? <span> {test.note}</span> : null}
    </div>
  );
}
