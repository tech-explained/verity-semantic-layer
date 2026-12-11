"use client";
// Sprint 10: the queue shows its work. Tiers with reasons (recommended
// first, probably_not collapsed but never deleted), bulk REJECT only —
// there is no bulk certification control here or anywhere in Verity, because
// rejection is housekeeping and certification is governance — the narrow
// ratio builder, ratio lineage, and the audited PII override.
import { useState } from "react";
import { ErrorBox, ReviewerField, S, fmtConfidence, post, useReviewer } from "./ui";

export const TIERS = [
  {
    id: "recommended", title: "Recommended",
    blurb: "Drafts Verity can defend from the evidence: fact counts and sums, " +
      "distinct actors, pre-summed measures on aggregated views. Start here. " +
      "Recommended is not certified — filters and business meaning are still yours.",
  },
  {
    id: "review", title: "Needs your judgment",
    blurb: "Dimension counts, averages, proposed ratios, and the structural drafts " +
      "(entities and joins). Real metrics live here; so do drafts only a human can call.",
  },
  {
    id: "probably_not", title: "Probably not metrics",
    blurb: "Demoted with the reason on each one: list views duplicating base tables, " +
      "junction and lookup counts, rollups that would double-count, flags, sequences, " +
      "keys, catalogue prices. Collapsed, never deleted — the drafter will sometimes " +
      "be wrong, and you can open and certify any of them with the warning shown.",
  },
] as const;

export function TierBadge({ tier }: { tier?: string }) {
  const styles: Record<string, any> = {
    recommended: { background: "#f0fdf4", border: "1px solid #15803d", color: "#14532d" },
    review: { background: "#fffbeb", border: "1px solid #b45309", color: "#78350f" },
    probably_not: { background: "#f5f5f5", border: "1px solid #888", color: "#444" },
  };
  const t = tier || "review";
  return (
    <span style={{ ...styles[t], borderRadius: 999, padding: "1px 9px", fontSize: 12,
                   fontWeight: 600, whiteSpace: "nowrap" }}>
      {t.replace("_", " ")}
    </span>
  );
}

export function QueueTable({ items, wid }: { items: any[]; wid: string }) {
  if (!items.length) return <p style={S.muted}>Nothing in this tier.</p>;
  return (
    <table style={{ ...S.table, width: "100%" }}>
      <thead>
        <tr>
          <th style={S.th}>Confidence</th><th style={S.th}>Kind</th>
          <th style={S.th}>Draft</th><th style={S.th}>Why it is in this tier</th>
          <th style={S.th}></th>
        </tr>
      </thead>
      <tbody>
        {items.map((x) => (
          <tr key={`${x.kind}/${x.name}`}>
            <td style={S.td}>{fmtConfidence(x.confidence)}</td>
            <td style={S.td}>
              {x.kind}{x.agg ? <div style={S.muted}>{x.agg}</div> : null}
              {x.table_role ? <div style={S.muted}>{x.table_role.replaceAll("_", " ")}</div> : null}
            </td>
            <td style={S.td}>
              <code>{x.name}</code>
              {x.label && x.label !== x.name ? <div>{x.label}</div> : null}
              {x.duplicate_of ? (
                <div style={S.muted}>duplicate of <code>{x.duplicate_of}</code></div>
              ) : null}
              {x.derived ? (
                <div style={S.muted}>
                  ratio: <code>{x.derived.numerator?.name}</code> /{" "}
                  <code>{x.derived.denominator?.name}</code>
                  {x.derived.proposal ? " (proposal — parents not certified yet)" : ""}
                </div>
              ) : null}
            </td>
            <td style={{ ...S.td, fontSize: 13, color: "#333" }}>{x.tier_reason || "—"}</td>
            <td style={S.td}>
              <a href={`/workspaces/${encodeURIComponent(wid)}/objects/${encodeURIComponent(x.kind)}/${encodeURIComponent(x.name)}`}>
                Review →
              </a>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Reject a whole tier section. Deliberately the only bulk action. */
export function BulkReject({ wid, tier, count, onDone }:
    { wid: string; tier: string; count: number; onDone: () => void }) {
  const [reviewer, setReviewer] = useReviewer();
  const [reason, setReason] = useState("");
  const [err, setErr] = useState<any>(null);
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  if (!count) return null;
  async function run() {
    setErr(null); setMsg("");
    if (!reviewer.trim() || !reason.trim()) {
      setErr(new Error("Bulk reject needs your name and a reason — both are kept with every rejected draft."));
      return;
    }
    setBusy(true);
    try {
      const r = await post(`/v1/workspaces/${encodeURIComponent(wid)}/review-queue/bulk-reject`,
        { reviewer: reviewer.trim(), reason: reason.trim(), tier, kind: "metric" });
      setMsg(`Rejected ${r.count} draft metric(s). They are kept with your reason, not deleted.`);
      onDone();
    } catch (e) { setErr(e); }
    setBusy(false);
  }
  return (
    <div style={{ marginTop: 14, borderTop: "1px solid #ddd", paddingTop: 10 }}>
      <strong>Reject this whole tier ({count} metric{count === 1 ? "" : "s"})</strong>
      <p style={S.muted}>
        Housekeeping only: every draft is rejected individually with your reason kept on it,
        and the set is audited. Certification has no bulk button, on purpose — that stays
        one-by-one.
      </p>
      <ReviewerField value={reviewer} onChange={setReviewer} />
      <div style={{ display: "flex", gap: 8, marginTop: 8 }}>
        <input style={{ ...S.input, flex: 1 }} value={reason} aria-label="Bulk reject reason"
          onChange={(e) => setReason(e.target.value)}
          placeholder="e.g. demotions reviewed — list views and lookup counts, not metrics" />
        <button style={S.buttonPlain} disabled={busy} onClick={run}>
          {busy ? "Rejecting…" : `Reject ${count} drafts`}
        </button>
      </div>
      {msg && <p>{msg}</p>}
      <ErrorBox error={err} title="Bulk reject blocked" />
    </div>
  );
}

/** Narrow v1 ratio builder: two certified metrics, same base table. */
export function DerivedCreateForm({ wid, certified, onDone }:
    { wid: string; certified: any[]; onDone: () => void }) {
  const [reviewer, setReviewer] = useReviewer();
  const [num, setNum] = useState("");
  const [den, setDen] = useState("");
  const [name, setName] = useState("");
  const [label, setLabel] = useState("");
  const [description, setDescription] = useState("");
  const [synonyms, setSynonyms] = useState("");
  const [format, setFormat] = useState("");
  const [err, setErr] = useState<any>(null);
  const [made, setMade] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const parents = (certified || []).filter((m) => m.agg !== "derived");
  const numDef = parents.find((m) => m.name === num);
  async function run() {
    setErr(null); setMade(null);
    if (!reviewer.trim()) { setErr(new Error("Add your name first — the draft records who created it.")); return; }
    setBusy(true);
    try {
      const r = await post(`/v1/workspaces/${encodeURIComponent(wid)}/derived-metrics`, {
        name: name.trim(), label: label.trim(), description: description.trim(),
        numerator: num, denominator: den,
        synonyms: synonyms.split(",").map((s) => s.trim()).filter(Boolean),
        format: format || null, created_by: reviewer.trim(),
      });
      setMade(r); onDone();
    } catch (e) { setErr(e); }
    setBusy(false);
  }
  return (
    <div>
      <p style={S.muted}>
        A ratio of <strong>two certified metrics on the same base table</strong> with the same
        time dimension — conversion (completed ÷ all), revenue per order. Filters may differ;
        dimensions are the intersection of the parents&apos;, and a join either parent blocks
        blocks the ratio. Zero denominator shows as null with its reason, never 0.
        Cross-table ratios, ratios of ratios, and question-time &ldquo;X per Y&rdquo; are
        refused, not approximated. Creating one makes a <strong>draft</strong> — preview it,
        then certify it one-by-one. Need a second count with different filters? Clone the
        count from its editor page first.
      </p>
      {parents.length < 2 ? (
        <p style={S.muted}>
          Certify at least two metrics on one table first ({parents.length} certified
          non-ratio metric{parents.length === 1 ? "" : "s"} so far).
        </p>
      ) : (
        <>
          <ReviewerField value={reviewer} onChange={setReviewer} />
          <div style={{ display: "flex", gap: 12, flexWrap: "wrap", marginTop: 6 }}>
            <div>
              <label style={S.label} htmlFor="ratio-num">Numerator (certified)</label>
              <select id="ratio-num" style={S.input} value={num} onChange={(e) => setNum(e.target.value)}>
                <option value="">(pick a certified metric)</option>
                {parents.map((m) => (
                  <option key={m.name} value={m.name}>
                    {m.label || m.name} — {m.name} v{m.version} · {m.base_table}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label style={S.label} htmlFor="ratio-den">Denominator (certified, same table)</label>
              <select id="ratio-den" style={S.input} value={den} onChange={(e) => setDen(e.target.value)}>
                <option value="">(pick a certified metric)</option>
                {parents.filter((m) => m.name !== num).map((m) => (
                  <option key={m.name} value={m.name}>
                    {m.label || m.name} — {m.name} v{m.version} · {m.base_table}
                    {numDef && m.base_table !== numDef.base_table ? " (different table — will be refused)" : ""}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <label style={S.label} htmlFor="ratio-name">Name (lowercase snake_case)</label>
          <input id="ratio-name" style={{ ...S.input, width: 320 }} value={name}
            onChange={(e) => setName(e.target.value)} placeholder="conversion_rate" />
          <label style={S.label} htmlFor="ratio-label">Label</label>
          <input id="ratio-label" style={{ ...S.input, width: 420 }} value={label}
            onChange={(e) => setLabel(e.target.value)} placeholder="Conversion Rate" />
          <label style={S.label} htmlFor="ratio-desc">Description — what this ratio means</label>
          <textarea id="ratio-desc" rows={2} style={{ ...S.input, width: "100%", boxSizing: "border-box" }}
            value={description} onChange={(e) => setDescription(e.target.value)} />
          <label style={S.label} htmlFor="ratio-syn">Synonyms people will ask with (comma-separated)</label>
          <input id="ratio-syn" style={{ ...S.input, width: 420 }} value={synonyms}
            onChange={(e) => setSynonyms(e.target.value)} placeholder="conversion, conversion rate" />
          <label style={S.label} htmlFor="ratio-format">Number format</label>
          <select id="ratio-format" style={S.input} value={format} onChange={(e) => setFormat(e.target.value)}>
            <option value="">(infer)</option><option value="percent">percent</option>
            <option value="money">money</option><option value="number">number</option>
          </select>
          <div style={{ marginTop: 14 }}>
            <button style={S.button} disabled={busy || !num || !den} onClick={run}>
              {busy ? "Creating draft…" : "Create ratio draft"}
            </button>
          </div>
        </>
      )}
      <ErrorBox error={err} title="Ratio refused" />
      {made && (
        <div style={S.ok}>
          <strong>Draft created:</strong> <code>{made.object?.name}</code> — {made.note}.{" "}
          <a href={`/workspaces/${encodeURIComponent(wid)}/objects/metric/${encodeURIComponent(made.object?.name || "")}`}>
            Preview and certify it →
          </a>
        </div>
      )}
    </div>
  );
}

export function DerivedLineage({ lineage }: { lineage: any }) {
  if (!lineage) return null;
  return (
    <div>
      <p style={{ margin: "6px 0" }}>
        Ratio on <code>{lineage.base_table}</code> · zero denominator: {lineage.zero_denominator}
      </p>
      <ul>
        {(["numerator", "denominator"] as const).map((role) => {
          const p = lineage[role] || {};
          return (
            <li key={role}>
              <strong>{role}:</strong> {p.label || p.name} (<code>{p.name}</code>
              {p.bound_version ? ` v${p.bound_version}` : ", no certified version bound yet"}
              {p.certified_version && p.certified_version !== p.bound_version
                ? ` — certified is now v${p.certified_version}` : ""})
              {p.description ? <div style={S.muted}>{p.description}</div> : null}
              {p.sql_fragment ? <pre style={S.sql}>{p.sql_fragment}</pre> : null}
            </li>
          );
        })}
      </ul>
      {(lineage.notes || []).map((n: string, i: number) => (
        <div key={i} style={S.warn}>{n}</div>
      ))}
    </div>
  );
}

/** Audited PII override for one entity's columns. */
export function PiiOverridePanel({ wid, entity, columns, onDone }:
    { wid: string; entity: string; columns: any[]; onDone: () => void }) {
  const [reviewer, setReviewer] = useReviewer();
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [err, setErr] = useState<any>(null);
  const [msg, setMsg] = useState("");
  if (!columns?.length) return null;
  async function run(c: any) {
    setErr(null); setMsg("");
    const reason = (reasons[c.qualified] || "").trim();
    if (!reviewer.trim() || !reason) {
      setErr(new Error("A PII override needs your name and a reason — both go in the audit log."));
      return;
    }
    try {
      const r = await post(
        `/v1/workspaces/${encodeURIComponent(wid)}/objects/entity/${encodeURIComponent(entity)}/pii-override`,
        { column: c.qualified, pii_suspected: !c.pii_suspected, reason,
          editor: reviewer.trim() });
      setMsg(`${c.qualified} is now ${r.pii_suspected ? "flagged" : "not flagged"} as PII. ${r.note}`);
      onDone();
    } catch (e) { setErr(e); }
  }
  return (
    <div style={{ marginTop: 14 }}>
      <strong>PII flags — heuristics, with reasons, and your override</strong>
      <p style={S.muted}>
        Name-and-context detection, not content scanning. A public store latitude is the
        classic false positive; a notes column full of emails is the classic miss. Override
        either way here — the crawl&apos;s original call stays on record beside yours, and an
        override never resurrects values the crawl refused to fetch.
      </p>
      <ReviewerField value={reviewer} onChange={setReviewer} />
      <table style={{ ...S.table, width: "100%" }}>
        <thead><tr>
          <th style={S.th}>Column</th><th style={S.th}>PII?</th>
          <th style={S.th}>Reason</th><th style={S.th}>Override</th>
        </tr></thead>
        <tbody>
          {columns.map((c) => (
            <tr key={c.qualified}>
              <td style={S.td}><code>{c.name}</code><div style={S.muted}>{c.type}</div></td>
              <td style={S.td}>{c.pii_suspected ? <strong>suspected</strong> : "no"}
                {c.pii_override ? <div style={S.muted}>human override</div> : null}</td>
              <td style={{ ...S.td, fontSize: 13 }}>{c.pii_reason || "—"}</td>
              <td style={S.td}>
                <input style={{ ...S.input, width: 200 }} aria-label={`Override reason for ${c.name}`}
                  value={reasons[c.qualified] || ""}
                  onChange={(e) => setReasons({ ...reasons, [c.qualified]: e.target.value })}
                  placeholder="why?" />{" "}
                <button style={S.buttonPlain} onClick={() => run(c)}>
                  {c.pii_suspected ? "Not PII" : "Flag as PII"}
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {msg && <p>{msg}</p>}
      <ErrorBox error={err} title="PII override blocked" />
    </div>
  );
}
