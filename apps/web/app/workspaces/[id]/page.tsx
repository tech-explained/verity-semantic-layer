"use client";
// One workspace: connection honesty, drafts awaiting review (Sprint 10:
// recommended first, tiers with reasons, probably_not collapsed), the
// certified set, the narrow ratio builder, and Ask.
import { useEffect, useState } from "react";
import { AskBox, ConnectionTest, ErrorBox, S, api, fmtBytesExact } from "../../../lib/ui";
import { CapsSettings } from "../../../lib/bigquery";
import { BulkReject, DerivedCreateForm, QueueTable, TIERS, TierBadge } from "../../../lib/sprint10";

const KINDS = ["all", "entity", "join", "metric"] as const;

export default function Workspace({ params }: { params: { id: string } }) {
  const wid = decodeURIComponent(params.id);
  const [meta, setMeta] = useState<any>(null);
  const [queue, setQueue] = useState<any[] | null>(null);
  const [certified, setCertified] = useState<any>(null);
  const [err, setErr] = useState<any>(null);
  const [kind, setKind] = useState<(typeof KINDS)[number]>("all");

  const [reload, setReload] = useState(0);
  useEffect(() => {
    (async () => {
      // No single-workspace endpoint in the contract; find it in the list.
      try {
        const all = await api("/v1/workspaces");
        setMeta((all || []).find((w: any) => w.id === wid) || null);
      } catch { /* the queue call below surfaces the real error */ }
      try {
        const q = await api(`/v1/workspaces/${encodeURIComponent(wid)}/review-queue`);
        // The server sorts recommended-first, confidence-ranked inside
        // tiers. The UI does not re-sort: one ordering, stated in one place.
        setQueue(q.queue || []);
      } catch (e) {
        setErr(e);
        setQueue([]);
      }
      try {
        setCertified(await api(`/v1/workspaces/${encodeURIComponent(wid)}/metrics`));
      } catch { /* certified set is secondary; queue error already shown */ }
    })();
  }, [wid, reload]);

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
        <h2 style={{ marginTop: 0 }}>Review queue — recommended first, with reasons</h2>
        <p style={S.muted}>
          Every draft carries why it was proposed, how strong the evidence is, and — if
          demoted — why Verity thinks it is probably not a metric. Nothing is silently
          dropped: demoted drafts stay one click away, because the drafter will sometimes
          be wrong and you are the certifier. Certifying blind is the failure mode this
          product exists to prevent, so certification stays one-by-one; only rejection
          has a bulk button.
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
        {queue !== null && TIERS.map((tier) => {
          const items = shown.filter((x) => (x.tier || "review") === tier.id);
          if (!items.length) return null;
          const metricCount = items.filter((x) => x.kind === "metric").length;
          const body = (
            <>
              <p style={S.muted}>{tier.blurb}</p>
              <QueueTable items={items} wid={wid} />
              {tier.id === "probably_not" && (
                <BulkReject wid={wid} tier={tier.id} count={metricCount}
                  onDone={() => setReload((n) => n + 1)} />
              )}
            </>
          );
          return tier.id === "probably_not" ? (
            <details key={tier.id} style={{ marginTop: 18 }}>
              <summary style={{ cursor: "pointer", fontWeight: 700, fontSize: 17 }}>
                {tier.title} ({items.length}) <TierBadge tier={tier.id} /> — collapsed, not deleted
              </summary>
              {body}
            </details>
          ) : (
            <div key={tier.id} style={{ marginTop: 18 }}>
              <h3 style={{ marginBottom: 4 }}>
                {tier.title} ({items.length}) <TierBadge tier={tier.id} />
              </h3>
              {body}
            </div>
          );
        })}
      </section>

      <section style={S.card}>
        <h2 style={{ marginTop: 0 }}>Derived metric — a ratio of two certified metrics</h2>
        <DerivedCreateForm wid={wid} certified={certified?.certified_metric_details || []}
          onDone={() => setReload((n) => n + 1)} />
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
