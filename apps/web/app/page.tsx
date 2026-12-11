"use client";
// Home: connect a warehouse (read-only warning first), see existing
// workspaces, and the built-in demo. No curl, no YAML.
import { useEffect, useState } from "react";
import { API, AskBox, ConnectionTest, CostPanel, ErrorBox, S, api, post } from "../lib/ui";
import { BigQueryConnect } from "../lib/bigquery";

export default function Home() {
  const [workspaces, setWorkspaces] = useState<any[] | null>(null);
  const [listErr, setListErr] = useState<any>(null);
  const [health, setHealth] = useState<any>(null);

  const [name, setName] = useState("");
  const [type, setType] = useState<"postgres" | "sqlite" | "bigquery">("postgres");
  const [dsn, setDsn] = useState("");
  const [path, setPath] = useState("");
  const [schemas, setSchemas] = useState("");
  const [includeSamples, setIncludeSamples] = useState(false);
  const [busy, setBusy] = useState(false);
  const [connected, setConnected] = useState<any>(null);
  const [connectErr, setConnectErr] = useState<any>(null);

  async function load() {
    try {
      setWorkspaces(await api("/v1/workspaces"));
      setListErr(null);
    } catch (e) {
      setListErr(e);
      setWorkspaces([]);
    }
    try { setHealth(await api("/health")); } catch { setHealth(null); }
  }
  useEffect(() => { load(); }, []);

  // BigQuery is offered only once /health has confirmed this is NOT the
  // hosted trial. Trial mode 403s every BigQuery shape server-side, and
  // an unreachable API has confirmed nothing — either way, no option
  // that can only fail (or worse, imply the trial was extended).
  const bigqueryOffered = !!health && !health.trial;

  async function connect(e: any) {
    e.preventDefault();
    if (type === "bigquery") return; // BigQuery has its own priced flow; this form never sends it
    if (!name.trim()) { setConnectErr(new Error("Give the workspace a name first.")); return; }
    setBusy(true); setConnectErr(null); setConnected(null);
    const body: any = { name: name.trim(), type, include_samples: includeSamples };
    if (type === "postgres") body.dsn = dsn.trim();
    else body.path = path.trim();
    const allow = schemas.split(",").map((s) => s.trim()).filter(Boolean);
    if (allow.length) body.schemas = allow;
    try {
      const ws = await post("/v1/connections", body);
      setConnected(ws);
      setDsn(""); // never keep the credential sitting in the form
      load();
    } catch (ex) {
      setConnectErr(ex);
    }
    setBusy(false);
  }

  return (
    <main style={S.main}>
      <h1>Connect a warehouse. Certify what it means. Then ask.</h1>
      <p>
        Verity crawls your schema and drafts entities, joins, and metrics. Nothing it drafts
        can answer a question until a human edits, previews, and certifies it. Questions
        outside the certified set are refused, plainly.
      </p>
      {health && (
        <p style={S.muted}>
          API: {health.product} {health.version} at {API} — {health.status}
          {health.sprints ? ` (${health.sprints})` : ""}
        </p>
      )}

      <section style={S.card}>
        <h2 style={{ marginTop: 0 }}>Connect a warehouse</h2>
        {type === "bigquery" && bigqueryOffered ? (
        <div style={S.warn} role="note">
          <strong>BigQuery bills per byte scanned — so Verity prices everything first.</strong>
          <p style={{ margin: "6px 0 0" }}>
            No credentials go in this form, ever: auth is Application Default Credentials on
            the API server (your <code>gcloud auth application-default login</code>, or a
            service account in server env). Give that identity only what it needs —
            job-running on the billing project, data viewing on the specific datasets — and
            consider a project-level daily quota as the backstop. The crawl is dry-run priced
            table by table and runs only after you approve the exact ceiling; every query
            after that is priced, capped, and shown with its cost. Sample values are never
            fetched from BigQuery.
          </p>
        </div>
        ) : (
        <div style={S.warn} role="note">
          <strong>Use a read-only database role.</strong>
          <p style={{ margin: "6px 0 0" }}>
            Before you connect: create (or ask your DBA for) a role that can only SELECT on the
            schemas you want Verity to see, and connect with that. Verity runs read-only queries
            with timeouts and caps, and it will test and warn you if the role can write — but a
            read-only role is the pilot requirement, not a suggestion. The DSN is stored
            server-side and never returned by the API.
          </p>
        </div>
        )}

        <label style={S.label} htmlFor="ws-name">Workspace name</label>
        <input id="ws-name" style={{ ...S.input, width: 340 }} value={name}
          onChange={(e) => setName(e.target.value)} placeholder="e.g. Pagila pilot" />

        <span style={S.label}>Warehouse type</span>
        <div style={{ display: "flex", gap: 16 }}>
          {(bigqueryOffered
            ? (["postgres", "sqlite", "bigquery"] as const)
            : (["postgres", "sqlite"] as const)).map((t) => (
            <label key={t}>
              <input type="radio" name="type" checked={type === t}
                onChange={() => { setType(t); setConnectErr(null); }} />{" "}
              {t === "postgres" ? "Postgres" : t === "sqlite" ? "SQLite file" : "BigQuery (cost-first)"}
            </label>
          ))}
        </div>

        {type === "bigquery" && bigqueryOffered ? (
          <BigQueryConnect name={name} onConnected={(ws) => { setConnected(ws); setConnectErr(null); load(); }} />
        ) : (
        <form onSubmit={connect}>

          {type === "postgres" ? (
            <>
              <label style={S.label} htmlFor="dsn">Postgres DSN (read-only role)</label>
              <input id="dsn" required style={{ ...S.input, width: "100%", boxSizing: "border-box" }}
                value={dsn} onChange={(e) => setDsn(e.target.value)} type="password"
                placeholder="postgresql://verity_ro:…@host:5432/database" autoComplete="off" />
              <label style={S.label} htmlFor="schemas">Schema allowlist (optional, comma-separated)</label>
              <input id="schemas" style={{ ...S.input, width: 340 }} value={schemas}
                onChange={(e) => setSchemas(e.target.value)} placeholder="e.g. public, analytics" />
              <div style={S.muted}>Leave empty for the default (non-system schemas). Only allowlisted schemas are crawled.</div>
            </>
          ) : (
            <>
              <label style={S.label} htmlFor="path">SQLite file path (on the API server)</label>
              <input id="path" required style={{ ...S.input, width: "100%", boxSizing: "border-box" }}
                value={path} onChange={(e) => setPath(e.target.value)} placeholder="/path/to/warehouse.db" />
            </>
          )}

          <label style={{ display: "block", marginTop: 14, fontSize: 14 }}>
            <input type="checkbox" checked={includeSamples}
              onChange={(e) => setIncludeSamples(e.target.checked)} />{" "}
            Include sample values while profiling (helps draft quality; suspected-PII columns are never sampled back to you)
          </label>

          <button disabled={busy} style={{ ...S.button, marginTop: 16 }}>
            {busy ? "Crawling and drafting — this can take a minute…" : "Connect, crawl, and draft"}
          </button>
        </form>
        )}

        <ErrorBox error={connectErr} title="Connection failed" />

        {connected && (
          <div style={{ marginTop: 16 }}>
            <h3>Connected: {connected.name}</h3>
            <ConnectionTest test={connected.connection_test} />
            <ul>
              <li>Tables found: {connected.tables?.length ?? 0}
                {connected.tables?.length ? <span style={S.muted}> — {connected.tables.join(", ")}</span> : null}</li>
              {connected.draft_counts && (
                <li>Drafted: {connected.draft_counts.entities} entities, {connected.draft_counts.joins} joins,{" "}
                  {connected.draft_counts.metrics} metrics
                  {connected.avg_confidence !== undefined ? ` (average confidence ${connected.avg_confidence})` : ""}</li>
              )}
              {connected.review_queue_count !== undefined && (
                <li>{connected.review_queue_count} drafts waiting in the review queue. None of them can answer a question yet.</li>
              )}
            </ul>
            <CostPanel cost={connected.crawl_cost} title="What the crawl cost" />
            {connected.crawl_notes?.length > 0 && (
              <div>
                <strong>Crawl notes</strong>
                <ul>{connected.crawl_notes.map((n: string, i: number) => <li key={i}>{n}</li>)}</ul>
              </div>
            )}
            <p>
              <a href={`/workspaces/${encodeURIComponent(connected.id)}`} style={{ fontWeight: 600 }}>
                Open this workspace and start reviewing →
              </a>
            </p>
          </div>
        )}
      </section>

      <section style={S.card}>
        <h2 style={{ marginTop: 0 }}>Your workspaces</h2>
        <ErrorBox error={listErr} title="Could not list workspaces" />
        {workspaces === null && !listErr && <p style={S.muted}>Loading…</p>}
        {workspaces?.length === 0 && !listErr && (
          <p style={S.muted}>None yet. Connect a warehouse above — the first certified answer is the goal, not a big-bang model.</p>
        )}
        {workspaces && workspaces.length > 0 && (
          <table style={{ ...S.table, width: "100%" }}>
            <thead>
              <tr><th style={S.th}>Workspace</th><th style={S.th}>Type</th><th style={S.th}>Tables</th><th style={S.th}>Role</th></tr>
            </thead>
            <tbody>
              {workspaces.map((w) => (
                <tr key={w.id}>
                  <td style={S.td}>
                    <a href={`/workspaces/${encodeURIComponent(w.id)}`}>{w.name || w.id}</a>
                    <div style={S.muted}>{w.id}</div>
                  </td>
                  <td style={S.td}>{w.connection?.type || "—"}</td>
                  <td style={S.td}>{w.tables?.length ?? "—"}</td>
                  <td style={S.td}>
                    {w.connection_test?.can_write
                      ? <strong style={{ color: "#b91c1c" }}>can write — reconnect read-only</strong>
                      : !w.connection_test ? "untested"
                      : w.connection_test.can_write === false ? "read-only"
                      : "write access not probed"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      {/* Trial mode: the demo warehouse is disabled server-side (403), so
          don't offer a card that can only fail. The connect form above is
          deliberately the real one, unchanged. */}
      {!health?.trial && (
      <section style={S.card}>
        <h2 style={{ marginTop: 0 }}>Demo — ask the built-in certified pack</h2>
        <p style={S.muted}>
          A small demo warehouse with hand-certified definitions, so you can see an answer, a
          clarification, and a refusal before connecting anything. Try “What was net revenue
          by region?”, then something it should refuse, like a forecast.{" "}
          <a href="/review">Demo review queue</a>.
        </p>
        <AskBox path="/v1/ask" placeholder="What was net revenue by region?" />
      </section>
      )}
    </main>
  );
}
