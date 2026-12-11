"use client";
// Shared API client + small components for the Verity web UI.
// The API base is NEXT_PUBLIC_VERITY_API, defaulting to the local API.
// Note: the API's CORS allowlist currently covers http://localhost:3000,
// so run the web app on port 3000 for browser calls to succeed.
import { CSSProperties, useEffect, useState } from "react";

export const API =
  process.env.NEXT_PUBLIC_VERITY_API || "http://localhost:8000";

export class ApiError extends Error {
  status: number;
  errorName: string | null;
  detail: string;
  constructor(status: number, errorName: string | null, detail: string) {
    super(detail);
    this.status = status;
    this.errorName = errorName;
    this.detail = detail;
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
    throw new ApiError(r.status, body?.error ?? null, detail);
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

function Lineage({ lineage }: { lineage: any }) {
  if (!lineage) return null;
  if (typeof lineage !== "object") return <p>{String(lineage)}</p>;
  return (
    <ul style={{ margin: "4px 0" }}>
      {Object.entries(lineage).map(([k, v]) => (
        <li key={k}>
          <strong>{k}:</strong>{" "}
          {Array.isArray(v) ? (v.length ? v.map(String).join(", ") : "—")
            : v === null || v === undefined ? "—"
            : typeof v === "object" ? JSON.stringify(v)
            : String(v)}
        </li>
      ))}
    </ul>
  );
}

/** Ask box + result. Refusals and clarifications are first-class results,
 *  rendered as such — never as errors. `path` is the ask endpoint. */
export function AskBox({ path, placeholder }: { path: string; placeholder?: string }) {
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
    s === "answer" ? S.ok : s === "clarify" ? S.warn : s === "refuse" ? S.danger : S.card;
  const statusText = (s: string) =>
    s === "answer" ? "Answered from certified definitions"
    : s === "clarify" ? "Needs clarification — Verity will not guess"
    : s === "refuse" ? "Refused — no certified definition covers this, or governance blocked it"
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
          {res.status === "answer" && <RowsTable rows={res.rows || []} />}
          {res.definitions?.length > 0 && (
            <div style={{ marginTop: 16 }}>
              <strong>Certified definitions used</strong>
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
              <strong>SQL that ran</strong>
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
  return (
    <div style={test.ok === false ? S.danger : S.ok}>
      <strong>Connection test: {test.ok === false ? "failed" : "ok, read-only"}.</strong>
      {test.note ? <span> {test.note}</span> : null}
    </div>
  );
}
