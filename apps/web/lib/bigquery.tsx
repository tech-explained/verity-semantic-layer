"use client";
// Sprint 9 BigQuery UI: the connect form, the crawl cost preview with
// explicit approval, and the workspace budget settings.
//
// The contract is docs/sprint-9-api-contract.md, followed exactly:
//  - no credential fields exist anywhere (auth is Application Default
//    Credentials on the server); unknown fields are a 422, so these forms
//    send only the contract's fields — never a dsn/path, never
//    include_samples (BigQuery sample values are never fetched)
//  - a crawl is priced first (POST /v1/connections/preview, dry runs
//    only), a human approves total_reserved_bytes, and the server
//    RE-prices on POST /v1/connections. If the data grew, the 422 carries
//    a fresh crawl_preview: we re-render the approval step from it and
//    require a new click. Nothing here ever auto-approves.
//  - budgets move only through PATCH /v1/workspaces/{id}/caps, deliberate
//    and audited. A question never raises its own budget.
// Trial mode never renders any of this (the caller hides the option when
// /health says trial; the backend 403s regardless).
import { useState } from "react";
import {
  ApiError, ErrorBox, ReviewerField, S, fmtBytes, fmtBytesExact, fmtUsd,
  patch, post, useReviewer,
} from "./ui";

// ---- byte budgets: human in, exact bytes out ----
const UNITS: Record<string, number> = {
  bytes: 1, MB: 1e6, GB: 1e9, TB: 1e12, // decimal, like the backend
};
export type ByteAmount = { value: string; unit: string };

export function bytesOf(a: ByteAmount): number | null {
  const v = Number(a.value);
  if (!a.value.trim() || Number.isNaN(v) || v <= 0) return null;
  const bytes = Math.round(v * (UNITS[a.unit] ?? 1));
  return bytes > 0 ? bytes : null;
}

export function amountOf(bytes: number): ByteAmount {
  const unit = bytes >= 1e12 ? "TB" : bytes >= 1e9 ? "GB" : bytes >= 1e6 ? "MB" : "bytes";
  return { value: String(Number((bytes / UNITS[unit]).toFixed(9))), unit };
}

/** A budget field with its default visible and the exact byte count it
 *  will send spelled out underneath — "1 GB" must never be ambiguous
 *  about which billion. */
export function ByteBudgetField({
  id, label, amount, onChange, hint,
}: {
  id: string; label: string; amount: ByteAmount;
  onChange: (a: ByteAmount) => void; hint?: string;
}) {
  const bytes = bytesOf(amount);
  return (
    <div>
      <label style={S.label} htmlFor={id}>{label}</label>
      <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <input id={id} style={{ ...S.input, width: 140 }} value={amount.value}
          inputMode="decimal" onChange={(e) => onChange({ ...amount, value: e.target.value })} />
        <select style={S.input} value={amount.unit} aria-label={`${label} unit`}
          onChange={(e) => onChange({ ...amount, unit: e.target.value })}>
          {Object.keys(UNITS).map((u) => <option key={u} value={u}>{u}</option>)}
        </select>
        <span style={bytes ? S.muted : { color: "#b91c1c", fontSize: 14 }}>
          {bytes ? `= ${bytes.toLocaleString("en-US")} bytes sent exactly` : "enter a positive amount"}
        </span>
      </div>
      {hint && <div style={S.muted}>{hint}</div>}
    </div>
  );
}

function partitioningText(p: any): string | null {
  if (!p) return null;
  const bits = [
    `partitioned${p.field ? ` on ${p.field}` : ""}${p.type ? ` (${p.type})` : ""}`,
    p.ingestion_time ? "ingestion-time" : null,
    p.require_partition_filter ? "REQUIRES a partition filter" : null,
  ].filter(Boolean);
  return bits.join(", ");
}

/** The priced crawl: every table, what profiling it would scan, the
 *  skipped ones with their reasons, and the exact ceiling approval
 *  means. Unknown estimates are "capped", never "free". */
export function CrawlPreview({ preview }: { preview: any }) {
  const tables: any[] = preview.tables || [];
  return (
    <div>
      <ul style={{ margin: "6px 0" }}>
        <li>
          {preview.table_count} table(s) in {(preview.datasets || []).join(", ")} ·{" "}
          {preview.profile_query_count} profile quer{preview.profile_query_count === 1 ? "y" : "ies"} would run
          {" "}(one per profiled table; metadata is free)
        </li>
        <li>Known dry-run estimates total: {fmtBytesExact(preview.total_estimated_bytes)}</li>
        <li>
          <strong>Reserved total — the ceiling you would approve:{" "}
            {fmtBytesExact(preview.total_reserved_bytes)}</strong>
          {preview.unknown_estimate_count > 0
            ? ` (includes ${preview.unknown_estimate_count} unknown estimate(s), each reserving the full per-query cap)`
            : ""}
        </li>
        <li>
          List-price equivalent of the reserved total: <strong>{fmtUsd(preview.estimated_usd)}</strong>
          {preview.estimated_usd_basis ? <span style={S.muted}> — basis: {preview.estimated_usd_basis}</span> : null}
        </li>
        <li>
          Per-query cap {fmtBytesExact(preview.per_query_cap_bytes)} · crawl budget{" "}
          {fmtBytesExact(preview.crawl_budget_bytes)} ·{" "}
          {preview.within_crawl_budget
            ? <strong>within the crawl budget</strong>
            : <strong style={{ color: "#b91c1c" }}>OVER the crawl budget — this cannot be approved as priced</strong>}
        </li>
        <li>
          Billing project <code>{preview.billing_project}</code> · data project{" "}
          <code>{preview.data_project}</code> · location {preview.location}
        </li>
      </ul>
      {preview.pricing_basis && <p style={S.muted}>Pricing basis: {preview.pricing_basis}</p>}
      {preview.note && <p style={S.muted}>{preview.note}</p>}

      <div style={{ overflowX: "auto" }}>
        <table style={{ ...S.table, width: "100%" }}>
          <thead>
            <tr>
              <th style={S.th}>Table</th><th style={S.th}>Profiling</th>
              <th style={S.th}>Estimated scan</th><th style={S.th}>Reserved</th>
              <th style={S.th}>List-price equiv.</th>
            </tr>
          </thead>
          <tbody>
            {tables.map((t) => {
              const p = t.profile || {};
              const part = partitioningText(t.partitioning);
              return (
                <tr key={t.qualified_name}>
                  <td style={S.td}>
                    <code>{t.qualified_name}</code>
                    <div style={S.muted}>
                      {t.kind}
                      {t.row_count !== null && t.row_count !== undefined
                        ? ` · ${Number(t.row_count).toLocaleString("en-US")} rows` : " · rows unknown (view)"}
                      {t.size_bytes !== null && t.size_bytes !== undefined
                        ? ` · ${fmtBytes(t.size_bytes)} stored` : ""}
                      {part ? <> · {part}</> : null}
                      {t.clustering_fields?.length ? ` · clustered by ${t.clustering_fields.join(", ")}` : ""}
                    </div>
                    {t.columns?.length > 0 && (
                      <details>
                        <summary style={{ cursor: "pointer", fontSize: 13, color: "#555" }}>
                          {t.columns.length} columns
                        </summary>
                        <div style={{ fontSize: 13 }}>
                          {t.columns.map((c: any) => (
                            <div key={c.name}>
                              <code>{c.name}</code> {c.type}
                              {c.nullable === false ? " · required" : ""}
                              {c.nested ? " · nested (not modelled)" : ""}
                              {c.repeated ? " · repeated (not modelled)" : ""}
                              {c.pii_suspected ? <strong> · suspected PII (counts only)</strong> : null}
                            </div>
                          ))}
                        </div>
                      </details>
                    )}
                  </td>
                  <td style={S.td}>
                    {p.action === "skip" ? (
                      <>
                        <strong>Profile skipped</strong>
                        <div>{p.skip_reason || "no reason given"}</div>
                        <div style={S.muted}>Structure and metadata only; nothing scanned for this table.</div>
                      </>
                    ) : (
                      <>
                        <strong>Profile</strong>
                        <div style={S.muted}>
                          {p.basis === "tablesample"
                            ? `TABLESAMPLE ${p.sample_percent}% — distinct/enum numbers will describe the sample`
                            : "full table, one aggregate query"}
                        </div>
                        {p.sql && (
                          <details>
                            <summary style={{ cursor: "pointer", fontSize: 13, color: "#555" }}>
                              the exact profile query
                            </summary>
                            <pre style={{ ...S.sql, fontSize: 12 }}>{p.sql}</pre>
                          </details>
                        )}
                      </>
                    )}
                  </td>
                  <td style={S.td}>
                    {p.action === "skip"
                      ? (p.estimated_bytes !== null && p.estimated_bytes !== undefined
                          ? fmtBytesExact(p.estimated_bytes) : "—")
                      : p.estimate_unknown || p.estimated_bytes === null || p.estimated_bytes === undefined
                        ? <strong>unknown — capped at {fmtBytes(preview.per_query_cap_bytes)} (0-byte dry run is unknown, never free)</strong>
                        : fmtBytesExact(p.estimated_bytes)}
                  </td>
                  <td style={S.td}>{fmtBytesExact(p.reserved_bytes)}</td>
                  <td style={S.td}>{p.action === "skip" ? "—" : fmtUsd(p.estimated_usd)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {preview.crawl_notes?.length > 0 && (
        <div style={{ marginTop: 10 }}>
          <strong>Crawl notes</strong>
          <ul>{preview.crawl_notes.map((n: string, i: number) => <li key={i}>{n}</li>)}</ul>
        </div>
      )}
    </div>
  );
}

/** BigQuery connect: form → priced preview → explicit approval.
 *  `name` is the workspace name from the home page; it is sent only on
 *  the final connect, never needed to price a crawl. Any form change
 *  invalidates the preview — approving a price for a different crawl
 *  than the one on screen is exactly the failure this flow prevents. */
export function BigQueryConnect({
  name, onConnected,
}: {
  name: string; onConnected: (ws: any) => void;
}) {
  const [billing, setBilling] = useState("");
  const [dataProject, setDataProject] = useState("");
  const [datasets, setDatasets] = useState("");
  const [location, setLocation] = useState("US");
  const [perQuery, setPerQuery] = useState<ByteAmount>({ value: "1", unit: "GB" });
  const [crawlBudget, setCrawlBudget] = useState<ByteAmount>({ value: "10", unit: "GB" });
  const [preview, setPreview] = useState<any>(null);
  const [repriced, setRepriced] = useState<any>(null); // {detail, oldReserved, errorName}
  const [err, setErr] = useState<any>(null);
  const [busy, setBusy] = useState(""); // preview | crawl

  function invalidate() {
    setPreview(null);
    setRepriced(null);
    setErr(null);
  }
  const edit = <T,>(set: (v: T) => void) => (v: T) => { set(v); invalidate(); };

  /** Only contract fields, ever. data_project is omitted when blank so
   *  the server applies its own default (the billing project). */
  function spec(): any | null {
    const cap = bytesOf(perQuery);
    const budget = bytesOf(crawlBudget);
    const allow = datasets.split(/[,\s]+/).map((s) => s.trim()).filter(Boolean);
    if (!billing.trim()) { setErr(new Error("A billing project is required — jobs run and bill there.")); return null; }
    if (allow.length === 0) { setErr(new Error("Name at least one dataset. The allowlist is explicit — Verity never crawls a whole project.")); return null; }
    if (!cap || !budget) { setErr(new Error("Both budgets need a positive amount.")); return null; }
    const body: any = {
      type: "bigquery",
      billing_project: billing.trim(),
      datasets: allow,
      location: location.trim() || "US",
      per_query_cap_bytes: cap,
      crawl_budget_bytes: budget,
    };
    if (dataProject.trim()) body.data_project = dataProject.trim();
    return body;
  }

  async function runPreview(e: any) {
    e.preventDefault();
    const body = spec();
    if (!body) return;
    setBusy("preview"); setErr(null); setPreview(null); setRepriced(null);
    try {
      setPreview(await post("/v1/connections/preview", body));
    } catch (ex) {
      setErr(ex);
    }
    setBusy("");
  }

  async function approveAndCrawl() {
    if (!preview) return;
    if (!name.trim()) { setErr(new Error("Give the workspace a name first (top of this form).")); return; }
    const body = spec();
    if (!body) return;
    setBusy("crawl"); setErr(null);
    const approvedReserved = preview.total_reserved_bytes;
    try {
      const ws = await post("/v1/connections", {
        ...body,
        name: name.trim(),
        approved_crawl_budget_bytes: approvedReserved,
      });
      setPreview(null);
      setRepriced(null);
      onConnected(ws);
    } catch (ex) {
      // The server re-priced and refused, carrying its fresh preview.
      // Show the new price and stop: re-approval is a new human click,
      // never something this code does on its own.
      if (ex instanceof ApiError && ex.body?.crawl_preview) {
        setPreview(ex.body.crawl_preview);
        setRepriced({ detail: ex.detail, oldReserved: approvedReserved, errorName: ex.errorName });
      } else {
        setErr(ex);
      }
    }
    setBusy("");
  }

  return (
    <div>
      <form onSubmit={runPreview}>
        <label style={S.label} htmlFor="bq-billing">Billing project (jobs run and bill here)</label>
        <input id="bq-billing" required style={{ ...S.input, width: 340 }} value={billing}
          onChange={(e) => edit(setBilling)(e.target.value)} placeholder="e.g. my-personal-proj" />

        <label style={S.label} htmlFor="bq-data">Data project (where the tables live)</label>
        <input id="bq-data" style={{ ...S.input, width: 340 }} value={dataProject}
          onChange={(e) => edit(setDataProject)(e.target.value)}
          placeholder="blank = same as billing project" />
        <div style={S.muted}>
          Leave blank to use the billing project. For public data, put{" "}
          <code>bigquery-public-data</code> here and your own project above — the queries
          still bill to you, which is why the caps below exist.
        </div>

        <label style={S.label} htmlFor="bq-datasets">Dataset allowlist (required, comma-separated)</label>
        <input id="bq-datasets" required style={{ ...S.input, width: 420 }} value={datasets}
          onChange={(e) => edit(setDatasets)(e.target.value)} placeholder="e.g. thelook_ecommerce" />
        <div style={S.muted}>
          Only these datasets are ever looked at. There is no whole-project crawl, on purpose.
        </div>

        <label style={S.label} htmlFor="bq-location">Location</label>
        <input id="bq-location" style={{ ...S.input, width: 140 }} value={location}
          onChange={(e) => edit(setLocation)(e.target.value)} placeholder="US" />

        <ByteBudgetField id="bq-per-query" label="Per-query cap (default 1 GB)"
          amount={perQuery} onChange={edit(setPerQuery)}
          hint="Every single query — profile, preview, answer, even a date probe — is dry-run first and refused before billing if it would scan more than this." />
        <ByteBudgetField id="bq-crawl-budget" label="Crawl budget (default 10 GB)"
          amount={crawlBudget} onChange={edit(setCrawlBudget)}
          hint="The ceiling for the whole crawl. You will still see the exact priced preview and approve that number before anything runs." />

        <button disabled={busy !== ""} style={{ ...S.button, marginTop: 16 }}>
          {busy === "preview" ? "Pricing the crawl (dry runs only)…" : "Price the crawl — dry runs only, nothing billed"}
        </button>
      </form>

      <ErrorBox error={err} title="BigQuery connection failed" />

      {preview && (
        <section style={S.cost} aria-label="Crawl cost preview">
          <h3 style={{ marginTop: 0 }}>Crawl cost preview — approve the price, then crawl</h3>
          {repriced && (
            <div style={S.warn} role="alert">
              <strong>The server re-priced this crawl and refused the old approval
                {repriced.errorName ? ` (${repriced.errorName})` : ""}. Nothing was crawled or billed.</strong>
              <p style={{ margin: "6px 0 0" }}>{repriced.detail}</p>
              <p style={{ margin: "6px 0 0" }}>
                You approved {fmtBytesExact(repriced.oldReserved)}; the fresh reserved total is{" "}
                <strong>{fmtBytesExact(preview.total_reserved_bytes)}</strong>. The preview below
                is the server&apos;s new price — read it and approve again only if you mean it.
                Verity never re-approves for you.
              </p>
            </div>
          )}
          <CrawlPreview preview={preview} />
          {preview.within_crawl_budget ? (
            <>
              <p>
                Approving sends <code>approved_crawl_budget_bytes ={" "}
                {Number(preview.total_reserved_bytes).toLocaleString("en-US")}</code> — exactly
                the reserved total above, not a rounded-up allowance. The server re-prices
                before crawling; if the data grew in the meantime it will refuse and show you
                the new price instead of spending it.
              </p>
              <button disabled={busy !== ""} style={S.button} onClick={approveAndCrawl}>
                {busy === "crawl"
                  ? "Crawling under the approved ceiling…"
                  : `Approve up to ${fmtBytes(preview.total_reserved_bytes)} and crawl`}
              </button>
            </>
          ) : (
            <div style={S.danger} role="alert">
              <strong>This crawl prices over its budget, so there is nothing to approve.</strong>
              <p style={{ margin: "6px 0 0" }}>
                Reserved {fmtBytesExact(preview.total_reserved_bytes)} against a crawl budget
                of {fmtBytesExact(preview.crawl_budget_bytes)}. Allowlist fewer datasets, or
                deliberately raise the crawl budget above and price it again — changing any
                field clears this preview, so the price you approve is always the price of the
                crawl on screen.
              </p>
            </div>
          )}
        </section>
      )}
    </div>
  );
}

/** Workspace budget settings: the deliberate, audited caps move an
 *  over-cap refusal points at. Two steps on purpose — state the new
 *  numbers, then confirm the before/after — and only changed caps are
 *  sent. There is no re-crawl in Sprint 9, so the crawl budget here is
 *  stored policy; the per-query cap takes effect on the next query. */
export function CapsSettings({
  workspaceId, connection, onChanged,
}: {
  workspaceId: string; connection: any; onChanged: (conn: any) => void;
}) {
  const [reviewer, setReviewer] = useReviewer();
  const [baseline, setBaseline] = useState({
    per_query_cap_bytes: connection.per_query_cap_bytes,
    crawl_budget_bytes: connection.crawl_budget_bytes,
  });
  const [perQuery, setPerQuery] = useState<ByteAmount>(() => amountOf(connection.per_query_cap_bytes));
  const [crawlBudget, setCrawlBudget] = useState<ByteAmount>(() => amountOf(connection.crawl_budget_bytes));
  const [confirming, setConfirming] = useState(false);
  const [result, setResult] = useState<any>(null);
  const [err, setErr] = useState<any>(null);
  const [busy, setBusy] = useState(false);

  const next = {
    per_query_cap_bytes: bytesOf(perQuery),
    crawl_budget_bytes: bytesOf(crawlBudget),
  };
  const changes = (Object.keys(baseline) as (keyof typeof baseline)[])
    .filter((k) => next[k] !== null && next[k] !== baseline[k]);
  const invalid = next.per_query_cap_bytes === null || next.crawl_budget_bytes === null;
  const LABEL: Record<string, string> = {
    per_query_cap_bytes: "Per-query cap", crawl_budget_bytes: "Crawl budget",
  };

  async function confirm() {
    if (!reviewer.trim()) { setErr(new Error("Add your name or email first — budget changes are audited under it.")); return; }
    const body: any = { editor: reviewer.trim() };
    for (const k of changes) body[k] = next[k]; // only what changed, only contract fields
    setBusy(true); setErr(null);
    try {
      const r = await patch(`/v1/workspaces/${encodeURIComponent(workspaceId)}/caps`, body);
      setResult(r);
      setConfirming(false);
      const after = {
        per_query_cap_bytes: r.after?.per_query_cap_bytes ?? r.connection?.per_query_cap_bytes,
        crawl_budget_bytes: r.after?.crawl_budget_bytes ?? r.connection?.crawl_budget_bytes,
      };
      setBaseline(after);
      setPerQuery(amountOf(after.per_query_cap_bytes));
      setCrawlBudget(amountOf(after.crawl_budget_bytes));
      if (r.connection) onChanged(r.connection);
    } catch (ex) {
      setErr(ex);
    }
    setBusy(false);
  }

  return (
    <div>
      <p style={S.muted}>
        Current: per-query cap <strong>{fmtBytesExact(baseline.per_query_cap_bytes)}</strong> ·
        crawl budget <strong>{fmtBytesExact(baseline.crawl_budget_bytes)}</strong>. Every query
        is dry-run and refused before billing over the per-query cap. Raising a cap is the
        certifier&apos;s deliberate, audited decision — a question never raises its own budget,
        and an over-cap answer has no retry button. The per-query cap takes effect on the next
        query; there is no re-crawl yet, so the crawl budget here is stored policy.
      </p>
      <ReviewerField value={reviewer} onChange={setReviewer} />
      <ByteBudgetField id="caps-per-query" label="Per-query cap" amount={perQuery}
        onChange={(a) => { setPerQuery(a); setConfirming(false); setResult(null); }} />
      <ByteBudgetField id="caps-crawl" label="Crawl budget (stored policy)" amount={crawlBudget}
        onChange={(a) => { setCrawlBudget(a); setConfirming(false); setResult(null); }} />

      {!confirming && (
        <button style={{ ...S.buttonPlain, marginTop: 16 }}
          disabled={invalid || changes.length === 0}
          onClick={() => { setErr(null); setResult(null); setConfirming(true); }}>
          {changes.length === 0 ? "No budget changes to review" : "Review this budget change"}
        </button>
      )}
      {confirming && changes.length > 0 && (
        <div style={S.warn} role="alert">
          <strong>Confirm the exact change — this is written to the workspace audit log.</strong>
          <ul style={{ margin: "6px 0" }}>
            {changes.map((k) => (
              <li key={k}>
                {LABEL[k]}: {fmtBytesExact(baseline[k])} → <strong>{fmtBytesExact(next[k])}</strong>
                {next[k]! > baseline[k]
                  ? " — queries may now scan (and bill) up to the new ceiling"
                  : " — tighter; anything over it will be refused before billing"}
              </li>
            ))}
          </ul>
          <div style={{ display: "flex", gap: 8 }}>
            <button style={S.button} disabled={busy} onClick={confirm}>
              {busy ? "Recording…" : "Yes — change the budget, audited"}
            </button>
            <button style={S.buttonPlain} disabled={busy} onClick={() => setConfirming(false)}>
              Keep the current budget
            </button>
          </div>
        </div>
      )}
      <ErrorBox error={err} title="Budget change refused" />
      {result && (
        <div style={S.ok}>
          <strong>Budget changed</strong>
          {result.by ? <> by {result.by}</> : null}
          {result.at ? <> at {result.at}</> : null}
          {result.before && result.after ? (
            <ul style={{ margin: "6px 0 0" }}>
              {Object.keys(result.after).map((k) => (
                <li key={k}>
                  {LABEL[k]}: {fmtBytesExact(result.before[k])} → {fmtBytesExact(result.after[k])}
                </li>
              ))}
            </ul>
          ) : null}
          <p style={{ margin: "6px 0 0" }}>
            Recorded in the audit log. Ask the question again yourself if you still want it —
            nothing was retried automatically.
          </p>
        </div>
      )}
    </div>
  );
}
