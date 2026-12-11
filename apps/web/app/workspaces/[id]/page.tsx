"use client";
// One workspace: connection honesty, drafts awaiting review (lowest
// confidence first), the certified set, and Ask.
import { useEffect, useState } from "react";
import { AskBox, ConnectionTest, ErrorBox, S, api, fmtBytesExact, fmtConfidence } from "../../../lib/ui";
import { CapsSettings } from "../../../lib/bigquery";

const KINDS = ["all", "entity", "join", "metric"] as const;

export default function Workspace({ params }: { params: { id: string } }) {
  const wid = decodeURIComponent(params.id);
  const [meta, setMeta] = useState<any>(null);
  const [queue, setQueue] = useState<any[] | null>(null);
  const [certified, setCertified] = useState<any>(null);
  const [err, setErr] = useState<any>(null);
  const [kind, setKind] = useState<(typeof KINDS)[number]>("all");

  useEffect(() => {
    (async () => {
      // No single-workspace endpoint in the contract; find it in the list.
      try {
        const all = await api("/v1/workspaces");
        setMeta((all || []).find((w: any) => w.id === wid) || null);
      } catch { /* the queue call below surfaces the real error */ }
      try {
        const q = await api(`/v1/workspaces/${encodeURIComponent(wid)}/review-queue`);
        const items = [...(q.queue || [])].sort(
          (a, b) => (Number(a.confidence) || 0) - (Number(b.confidence) || 0)
        );
        setQueue(items);
      } catch (e) {
        setErr(e);
        setQueue([]);
      }
      try {
        setCertified(await api(`/v1/workspaces/${encodeURIComponent(wid)}/metrics`));
      } catch { /* certified set is secondary; queue error already shown */ }
    })();
  }, [wid]);

  const counts = (queue || []).reduce((acc: any, x: any) => {
    acc[x.kind] = (acc[x.kind] || 0) + 1;
    return acc;
  }, {});
  const shown = (queue || []).filter((x) => kind === "all" || x.kind === kind);

  return (
    <main style={S.main}>
      <p><a href="/">← All workspaces</a></p>
      <h1>{meta?.name || wid}</h1>
      {meta && (
        <p style={S.muted}>
          {meta.connection?.type} workspace · {meta.tables?.length ?? "—"} tables
          {meta.tables?.length ? `: ${meta.tables.join(", ")}` : ""}
        </p>
      )}
      {meta?.connection?.type === "bigquery" && (
        <p style={S.muted}>
          Billing project <code>{meta.connection.billing_project}</code> · data project{" "}
          <code>{meta.connection.data_project}</code> · datasets{" "}
          {(meta.connection.datasets || []).join(", ")} · location {meta.connection.location} ·
          per-query cap {fmtBytesExact(meta.connection.per_query_cap_bytes)} · crawl budget{" "}
          {fmtBytesExact(meta.connection.crawl_budget_bytes)}. Auth is Application Default
          Credentials on the server — no credential is stored in this workspace.
        </p>
      )}
      <ConnectionTest test={meta?.connection_test} />
      <ErrorBox error={err} title="Could not load this workspace" />

      <section style={S.card}>
        <h2 style={{ marginTop: 0 }}>Where this workspace stands</h2>
        <ul>
          <li>
            Drafts awaiting review: {queue === null ? "…" : queue.length}
            {queue && queue.length > 0
              ? ` (${counts.entity || 0} entities, ${counts.join || 0} joins, ${counts.metric || 0} metrics)`
              : ""}
            {" "}— drafts cannot answer questions.
          </li>
          <li>
            Certified metrics:{" "}
            {certified
              ? certified.certified_metrics?.length
                ? certified.certified_metrics.join(", ")
                : "none yet — certify a first metric below and Ask starts working"
              : "…"}
          </li>
          {certified && (
            <li>
              Certified entities: {certified.entities?.length ? certified.entities.join(", ") : "none"} ·{" "}
              certified joins: {certified.joins ?? 0}
            </li>
          )}
        </ul>
      </section>

      <section style={S.card}>
        <h2 style={{ marginTop: 0 }}>Review queue — lowest confidence first</h2>
        <p style={S.muted}>
          The drafts Verity is least sure about come first, on purpose. Open one to see its
          evidence, fix it, preview the actual SQL and result, then certify or reject it.
          Certifying blind is the failure mode this product exists to prevent.
        </p>
        <div style={{ display: "flex", gap: 8, marginBottom: 8 }}>
          {KINDS.map((k) => (
            <button key={k} onClick={() => setKind(k)}
              style={kind === k ? S.button : S.buttonPlain}>
              {k === "all" ? `All (${queue?.length ?? 0})` : `${k}s (${counts[k] || 0})`}
            </button>
          ))}
        </div>
        {queue === null && <p style={S.muted}>Loading…</p>}
        {queue !== null && shown.length === 0 && (
          <p style={S.muted}>
            {queue.length === 0
              ? "Queue is empty — every draft has been certified or rejected."
              : `No ${kind} drafts waiting.`}
          </p>
        )}
        {shown.length > 0 && (
          <table style={{ ...S.table, width: "100%" }}>
            <thead>
              <tr>
                <th style={S.th}>Confidence</th><th style={S.th}>Kind</th>
                <th style={S.th}>Name</th><th style={S.th}>Draft label</th><th style={S.th}></th>
              </tr>
            </thead>
            <tbody>
              {shown.map((x) => (
                <tr key={`${x.kind}/${x.name}`}>
                  <td style={S.td}>{fmtConfidence(x.confidence)}</td>
                  <td style={S.td}>{x.kind}</td>
                  <td style={S.td}><code>{x.name}</code></td>
                  <td style={S.td}>{x.label || "—"}</td>
                  <td style={S.td}>
                    <a href={`/workspaces/${encodeURIComponent(wid)}/objects/${encodeURIComponent(x.kind)}/${encodeURIComponent(x.name)}`}>
                      Review →
                    </a>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section style={S.card}>
        <h2 style={{ marginTop: 0 }}>Ask this workspace</h2>
        <p style={S.muted}>
          Answered only from the certified set above, with the definitions, SQL, and lineage
          shown. Anything else is refused or sent back for clarification — that is the product
          working, not failing.
        </p>
        <AskBox path={`/v1/workspaces/${encodeURIComponent(wid)}/ask`}
          budgetsHref={meta?.connection?.type === "bigquery" ? "#bigquery-budgets" : undefined} />
        {meta?.connection?.type === "bigquery" && (
          <p style={S.muted}>
            BigQuery answers show their price as well as their SQL: bytes estimated and
            billed, the cap they ran under, and any partition warning. A question over the
            cap is refused before billing, with the estimate — never trimmed silently.
          </p>
        )}
      </section>

      {meta?.connection?.type === "bigquery" && (
        <section style={S.card} id="bigquery-budgets">
          <h2 style={{ marginTop: 0 }}>BigQuery budgets — certifier settings</h2>
          <CapsSettings workspaceId={wid} connection={meta.connection}
            onChanged={(conn) => setMeta((m: any) => (m ? { ...m, connection: conn } : m))} />
        </section>
      )}
    </main>
  );
}
