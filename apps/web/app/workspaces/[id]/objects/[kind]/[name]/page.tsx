"use client";
// Object editor: evidence first, then human edits, a structured filter
// builder (never free-form SQL), preview of the saved draft, and only
// then certify/reject. Suggested filters are unconfirmed proposals —
// ignoring one changes nothing; using one only fills in the builder.
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  CostPanel, CostRefusal, CostWarnings, ErrorBox, ReviewerField, RowsTable, S, api,
  fmtConfidence, patch, post, useReviewer,
} from "../../../../../../lib/ui";
import { DerivedLineage, PiiOverridePanel, TierBadge } from "../../../../../../lib/sprint10";

const OPS = ["in", "not_in", "eq", "neq", "is_null", "is_not_null", "gt", "gte", "lt", "lte"];
const OP_LABEL: Record<string, string> = {
  in: "is one of (IN)", not_in: "is none of (NOT IN)", eq: "equals", neq: "does not equal",
  is_null: "is empty (IS NULL)", is_not_null: "is not empty (IS NOT NULL)",
  gt: ">", gte: ">=", lt: "<", lte: "<=",
};
const NULL_OPS = ["is_null", "is_not_null"];
const FORMATS = ["", "number", "money", "percent"]; // must match packages/query/ask.py _fmt

type FilterState = { column: string; op: string; values: any[]; text: string };

const splitList = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);

/** Typed filter values: "true"/"false" become booleans, plain numbers
 *  become numbers, everything else stays a string. The API validates
 *  values against what was actually observed and blocks the rest. */
function parseValues(text: string): any[] {
  return splitList(text).map((v) => {
    if (v === "true") return true;
    if (v === "false") return false;
    if (/^-?\d+(\.\d+)?$/.test(v)) return Number(v);
    return v.replace(/^['"]|['"]$/g, "");
  });
}

function Evidence({ evidence }: { evidence: any }) {
  if (!evidence || (Array.isArray(evidence) && evidence.length === 0))
    return <p style={S.muted}>No evidence recorded for this draft. Treat it accordingly.</p>;
  const items = Array.isArray(evidence) ? evidence : [evidence];
  return (
    <ul>
      {items.map((e: any, i: number) => (
        <li key={i}>
          {typeof e === "string" ? e
            : <>{e.type ? <strong>{e.type}: </strong> : null}{e.ref || e.detail || JSON.stringify(e)}</>}
        </li>
      ))}
    </ul>
  );
}

export default function ObjectEditor({
  params,
}: {
  params: { id: string; kind: string; name: string };
}) {
  const wid = decodeURIComponent(params.id);
  const kind = decodeURIComponent(params.kind);
  const name = decodeURIComponent(params.name);
  const base = `/v1/workspaces/${encodeURIComponent(wid)}`;
  const objPath = `${base}/objects/${encodeURIComponent(kind)}/${encodeURIComponent(name)}`;
  const isMetric = kind === "metric";

  const [reviewer, setReviewer] = useReviewer();
  const [data, setData] = useState<any>(null);
  const [loadErr, setLoadErr] = useState<any>(null);
  const [initial, setInitial] = useState<any>(null); // canonical saved form, for diffs

  const [label, setLabel] = useState("");
  const [description, setDescription] = useState("");
  const [synonyms, setSynonyms] = useState("");
  const [ambiguous, setAmbiguous] = useState("");
  const [format, setFormat] = useState("");
  const [timeDim, setTimeDim] = useState("");
  const [dimsChecked, setDimsChecked] = useState<Record<string, boolean>>({});
  const [extraDims, setExtraDims] = useState("");
  const [filters, setFilters] = useState<FilterState[]>([]);

  const [saveErr, setSaveErr] = useState<any>(null);
  const [saveMsg, setSaveMsg] = useState("");
  const [previewDim, setPreviewDim] = useState("");
  const [preview, setPreview] = useState<any>(null);
  const [previewErr, setPreviewErr] = useState<any>(null);
  const [reason, setReason] = useState("");
  const [decision, setDecision] = useState<any>(null);
  const [decisionErr, setDecisionErr] = useState<any>(null);
  const [busy, setBusy] = useState("");
  const [acknowledge, setAcknowledge] = useState(false);
  const [cloneName, setCloneName] = useState("");
  const [cloneMsg, setCloneMsg] = useState<any>(null);
  const [cloneErr, setCloneErr] = useState<any>(null);
  const [reconfirmMsg, setReconfirmMsg] = useState("");
  const [reconfirmErr, setReconfirmErr] = useState<any>(null);

  const obj = data?.object || {};
  const legacyFilters: string[] = (obj.measure?.filters || []).filter((f: any) => typeof f === "string");

  // Profiled columns, enriched with any observed values a suggestion
  // carries for a column the profile list did not include values for.
  const columns = useMemo(() => {
    const map = new Map<string, any>();
    for (const c of data?.columns || []) map.set(c.qualified, { ...c });
    for (const s of obj.suggested_filters || []) {
      if (!s.column) continue;
      const existing = map.get(s.column);
      if (!existing) map.set(s.column, { qualified: s.column, observed_values: s.observed_values });
      else if (!existing.observed_values && s.observed_values) existing.observed_values = s.observed_values;
    }
    return [...map.values()];
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data]);
  const colMeta = (q: string) => columns.find((c) => c.qualified === q);
  const checkboxMode = (f: FilterState) =>
    !!colMeta(f.column)?.observed_values?.length && ["in", "not_in", "eq", "neq"].includes(f.op);

  const canonical = useCallback(
    (f: {
      label: string; description: string; synonyms: string; ambiguous: string;
      format: string; timeDim: string; dims: string[]; filters: FilterState[];
    }, cols: any[]) => ({
      label: f.label.trim(),
      description: f.description.trim(),
      synonyms: splitList(f.synonyms),
      ambiguous_phrases: splitList(f.ambiguous),
      format: f.format || null,
      time_dimension: f.timeDim || null,
      dimensions_allowed: f.dims,
      filters: f.filters.map((x) => {
        const meta = cols.find((c) => c.qualified === x.column);
        const boxes = !!meta?.observed_values?.length && ["in", "not_in", "eq", "neq"].includes(x.op);
        return {
          column: x.column, op: x.op,
          values: NULL_OPS.includes(x.op) ? [] : boxes ? x.values : parseValues(x.text),
        };
      }),
    }),
    []
  );

  const initFrom = useCallback((d: any) => {
    const o = d.object || {};
    const structured = (o.measure?.filters || []).filter((x: any) => x && typeof x === "object");
    const fs: FilterState[] = structured.map((x: any) => ({
      column: x.column || "", op: x.op || "in",
      values: x.values || [], text: (x.values || []).join(", "),
    }));
    const dims: string[] = o.dimensions_allowed || [];
    setLabel(o.label || "");
    setDescription(o.description || "");
    setSynonyms((o.synonyms || []).join(", "));
    setAmbiguous((o.ambiguous_phrases || []).join(", "));
    setFormat(o.format || "");
    setTimeDim(o.time_dimension || "");
    setDimsChecked(Object.fromEntries(dims.map((x) => [x, true])));
    setExtraDims("");
    setFilters(fs);
    setData(d);
    // Canonical snapshot uses the same column enrichment as the live form.
    const map = new Map<string, any>();
    for (const c of d.columns || []) map.set(c.qualified, { ...c });
    for (const s of o.suggested_filters || []) {
      if (!s.column) continue;
      const ex = map.get(s.column);
      if (!ex) map.set(s.column, { qualified: s.column, observed_values: s.observed_values });
      else if (!ex.observed_values && s.observed_values) ex.observed_values = s.observed_values;
    }
    setInitial(canonical({
      label: o.label || "", description: o.description || "",
      synonyms: (o.synonyms || []).join(", "), ambiguous: (o.ambiguous_phrases || []).join(", "),
      format: o.format || "", timeDim: o.time_dimension || "", dims, filters: fs,
    }, [...map.values()]));
  }, [canonical]);

  useEffect(() => {
    api(objPath).then(initFrom).catch(setLoadErr);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [objPath]);

  const currentDims = [
    ...Object.keys(dimsChecked).filter((d) => dimsChecked[d]),
    ...splitList(extraDims).filter((d) => !dimsChecked[d]),
  ];
  const current = canonical(
    { label, description, synonyms, ambiguous, format, timeDim, dims: currentDims, filters },
    columns
  );
  const changedFields = initial
    ? Object.keys(current).filter(
        (k) => JSON.stringify((current as any)[k]) !== JSON.stringify(initial[k])
      )
    : [];
  const relevant = isMetric
    ? changedFields
    : changedFields.filter((k) => ["label", "description", "synonyms"].includes(k));
  const unsaved = relevant.length > 0;

  async function save() {
    setSaveErr(null); setSaveMsg("");
    if (!reviewer.trim()) { setSaveMsg("Add your name or email first — edits are recorded."); return; }
    if (!unsaved) { setSaveMsg("No changes to save."); return; }
    const updates: any = {};
    for (const k of relevant) updates[k] = (current as any)[k];
    setBusy("save");
    try {
      const r = await patch(objPath, { updates, editor: reviewer.trim() });
      setSaveMsg(`Saved by ${r.edited_by || reviewer.trim()}: ${(r.fields || relevant).join(", ")}. This is still a draft — preview it, then certify.`);
      setPreview(null);
      initFrom(await api(objPath)); // re-read the truth from the server
    } catch (e) {
      setSaveErr(e);
    }
    setBusy("");
  }

  async function runPreview() {
    setPreviewErr(null); setPreview(null); setBusy("preview");
    try {
      setPreview(await post(`${objPath}/preview`, { dimension: previewDim || null }));
    } catch (e) {
      setPreviewErr(e);
    }
    setBusy("");
  }

  async function decide(action: "certify" | "reject") {
    setDecisionErr(null); setDecision(null);
    if (!reviewer.trim()) { setDecisionErr(new Error("Add your name or email first — the decision is recorded under it.")); return; }
    if (action === "reject" && !reason.trim()) { setDecisionErr(new Error("A rejection needs a reason. It is kept with the draft.")); return; }
    if (action === "certify" && obj.tier === "probably_not" && !acknowledge) {
      setDecisionErr(new Error("This draft was demoted as probably not a metric. You can certify it — you are the certifier — but tick the acknowledgement under Decide first, so the audit log shows the warning was seen."));
      return;
    }
    setBusy(action);
    try {
      const r = await post(
        `${base}/review-queue/${encodeURIComponent(kind)}/${encodeURIComponent(name)}/${action}`,
        action === "certify"
          ? { certifier: reviewer.trim(), acknowledge_warning: acknowledge }
          : { reviewer: reviewer.trim(), reason: reason.trim() }
      );
      setDecision({ action, ...r });
    } catch (e) {
      setDecisionErr(e);
    }
    setBusy("");
  }

  function useSuggestion(s: any) {
    // Fills the builder only. Nothing is saved, nothing is certified,
    // and the values are still the human's to change before saving.
    setFilters((fs) => [
      ...fs,
      { column: s.column, op: s.op || "in", values: s.values || [], text: (s.values || []).join(", ") },
    ]);
    setSaveMsg("Suggestion copied into the filter builder below — check the values, then Save. It has not changed anything yet.");
  }

  if (loadErr) return (
    <main style={S.main}>
      <p><a href={`/workspaces/${encodeURIComponent(wid)}`}>← Back to workspace</a></p>
      <ErrorBox error={loadErr} title={`Could not load ${kind} ${name}`} />
    </main>
  );
  if (!data) return <main style={S.main}><p style={S.muted}>Loading {kind} {name}…</p></main>;

  const columnOptions = [
    ...columns.map((c) => c.qualified),
    ...filters.map((f) => f.column).filter((c) => c && !columns.some((x) => x.qualified === c)),
  ];
  const formatOptions = FORMATS.includes(format) ? FORMATS : [...FORMATS, format];

  return (
    <main style={S.main}>
      <p><a href={`/workspaces/${encodeURIComponent(wid)}`}>← Back to workspace review queue</a></p>
      <h1>{obj.label || name} <span style={S.muted}>({kind}: <code>{name}</code>)</span></h1>
      <p>
        Status: <strong>{obj.status || "draft"}</strong> · Draft confidence:{" "}
        <strong>{fmtConfidence(obj.confidence)}</strong>
        {obj.produced_by ? <> · Drafted by {obj.produced_by}</> : null}
      </p>
      {obj.tier && (
        <div style={obj.tier === "probably_not" ? S.warn : S.card}>
          <TierBadge tier={obj.tier} />{" "}
          {obj.table_role ? <span style={S.muted}>table role: {String(obj.table_role).replaceAll("_", " ")} · </span> : null}
          <strong>Why this tier:</strong> {obj.tier_reason || "no reason recorded"}
          {obj.duplicate_of ? <div style={S.muted}>Probably a duplicate of <code>{obj.duplicate_of}</code>.</div> : null}
          {obj.tier === "probably_not" && (
            <div style={{ marginTop: 6 }}>
              Demoted is not deleted. If the drafter is wrong about your warehouse, certify it —
              the warning and your acknowledgement stay in the audit log.
            </div>
          )}
        </div>
      )}
      {obj.derived && (
        <section style={S.card}>
          <h2 style={{ marginTop: 0 }}>Ratio of two certified metrics</h2>
          <DerivedLineage lineage={data.derived_lineage} />
          {data.derived_stale_reason ? (
            <div style={S.warn} role="alert">
              <strong>Not runnable yet:</strong> {data.derived_stale_reason}
              <p style={{ margin: "8px 0 0" }}>
                Certify both parents first if needed, then re-confirm. A proposal stays a
                draft after re-confirmation; a stale certified ratio is re-certified at a new
                version under your name. Nothing drifts silently.
              </p>
              <button style={{ ...S.button, marginTop: 10 }} disabled={busy === "reconfirm"}
                onClick={async () => {
                  setReconfirmErr(null); setReconfirmMsg("");
                  if (!reviewer.trim()) { setReconfirmErr(new Error("Add your name in the editor below first — re-confirmation is recorded under it.")); return; }
                  setBusy("reconfirm");
                  try {
                    const r = await post(`${base}/derived-metrics/${encodeURIComponent(name)}/reconfirm`,
                      { by: reviewer.trim() });
                    setReconfirmMsg(r.note || "Re-confirmed.");
                    initFrom(await api(objPath));
                  } catch (e) { setReconfirmErr(e); }
                  setBusy("");
                }}>
                {busy === "reconfirm" ? "Re-confirming…" : "Re-confirm against certified parents"}
              </button>
            </div>
          ) : (
            <p style={S.muted}>
              Both parents are certified at the bound versions. Filters and time come from the
              parents — this ratio carries none of its own. If a parent is re-certified, the
              ratio goes stale and refuses until you re-confirm it.
            </p>
          )}
          {reconfirmMsg && <p>{reconfirmMsg}</p>}
          <ErrorBox error={reconfirmErr} title="Re-confirmation blocked" />
        </section>
      )}
      <div style={S.card}>
        <h2 style={{ marginTop: 0 }}>Why Verity drafted this</h2>
        <Evidence evidence={obj.evidence} />
        {kind === "entity" && (
          <ul>
            <li>Table: <code>{obj.table || "—"}</code>
              {obj.primary_key_candidate
                ? <> · <strong>candidate key</strong> <code>{obj.primary_key}</code> (candidate only — BigQuery enforces no primary key)</>
                : obj.primary_key ? <> · primary key <code>{obj.primary_key}</code></> : null}
            </li>
            {obj.primary_key_candidate && (
              <li>
                Candidate key evidence: {obj.candidate_key_evidence || "not recorded"}
                {obj.candidate_keys?.length > 1
                  ? <> · all candidates: {obj.candidate_keys.map((k: string) => <code key={k}>{k} </code>)}</>
                  : null}
                {" "}Treat joins on it as a hypothesis a human confirms, not a constraint.
              </li>
            )}
            {(obj.partitioning || obj.clustering_fields?.length > 0) && (
              <li>
                {obj.partitioning
                  ? <>Partitioned{obj.partitioning.field ? <> on <code>{obj.partitioning.field}</code></> : null}
                      {obj.partitioning.type ? ` (${obj.partitioning.type})` : ""}
                      {obj.partitioning.require_partition_filter ? <strong> — requires a partition filter</strong> : null}. </>
                  : null}
                {obj.clustering_fields?.length > 0
                  ? <>Clustered by {obj.clustering_fields.join(", ")}.</> : null}
              </li>
            )}
            <li>Dimensions: {(obj.dimensions || []).length
              ? (obj.dimensions || []).map((d: any) => (typeof d === "string" ? d : `${d.name} (${d.column})`)).join(", ")
              : "none drafted"}</li>
            <li>Suspected-PII columns: {(obj.pii_columns || []).length
              ? <strong>{(obj.pii_columns || []).join(", ")}</strong>
              : "none flagged"}</li>
          </ul>
        )}
        {kind === "join" && (
          <ul>
            <li>From <code>{obj.from || "—"}</code> to <code>{obj.to || "—"}</code>
              {obj.relationship ? <> · {obj.relationship}</> : null}</li>
            <li>Join condition: <code>{obj.on || "—"}</code></li>
            <li>Fanout risk: <strong>{obj.fanout_risk || "not assessed"}</strong>
              {obj.fanout_risk && obj.fanout_risk !== "none"
                ? " — a fanout join can silently multiply sums. Check it before certifying."
                : ""}</li>
          </ul>
        )}
        {isMetric && obj.measure && (
          <p>
            Measure (read-only — changing what is measured means a different metric):{" "}
            <code>{obj.measure.agg}({obj.measure.expr})</code>
          </p>
        )}
        {isMetric && (obj.partition_column || data.partitioning || data.profile_basis
            || data.profile_skipped || data.clustering_fields?.length > 0) && (
          <ul>
            {obj.partition_column && (
              <li>
                Partition column: <code>{obj.partition_column}</code>
                {obj.partition_require_filter
                  ? <strong> — this table requires a partition filter</strong> : null}
                {obj.time_dimension_type ? <> · time dimension type {obj.time_dimension_type} (server-set from the crawl)</> : null}
              </li>
            )}
            {data.clustering_fields?.length > 0 && (
              <li>Clustered by {data.clustering_fields.join(", ")}.</li>
            )}
            {data.profile_basis && (
              <li>
                Profile basis: {data.profile_basis.basis}
                {data.profile_basis.sample_percent !== null && data.profile_basis.sample_percent !== undefined
                  ? ` (${data.profile_basis.sample_percent}% sample)` : ""}
                {data.profile_basis.profiled_rows !== null && data.profile_basis.profiled_rows !== undefined
                  ? ` · ${Number(data.profile_basis.profiled_rows).toLocaleString("en-US")} rows profiled` : ""}
                {data.profile_basis.note ? <> — {data.profile_basis.note}</> : null}
              </li>
            )}
            {data.profile_skipped && (
              <li><strong>Profiling was skipped for this table:</strong> {data.profile_skipped}</li>
            )}
          </ul>
        )}
        {isMetric && <CostWarnings warnings={obj.warnings} />}
      </div>

      {kind === "entity" && (
        <section style={S.card}>
          <h2 style={{ marginTop: 0 }}>Columns and PII</h2>
          <PiiOverridePanel wid={wid} entity={name} columns={data.columns || []}
            onDone={async () => initFrom(await api(objPath))} />
        </section>
      )}

      <section style={S.card}>
        <h2 style={{ marginTop: 0 }}>Make it mean something</h2>
        <ReviewerField value={reviewer} onChange={setReviewer} />

        <label style={S.label} htmlFor="label">Label</label>
        <input id="label" style={{ ...S.input, width: 420 }} value={label} onChange={(e) => setLabel(e.target.value)} />

        <label style={S.label} htmlFor="desc">Description — what this actually means, in business words</label>
        <textarea id="desc" rows={3} style={{ ...S.input, width: "100%", boxSizing: "border-box" }}
          value={description} onChange={(e) => setDescription(e.target.value)} />

        <label style={S.label} htmlFor="syn">Synonyms people will ask with (comma-separated)</label>
        <input id="syn" style={{ ...S.input, width: "100%", boxSizing: "border-box" }}
          value={synonyms} onChange={(e) => setSynonyms(e.target.value)} placeholder="revenue, topline" />

        {isMetric && (
          <>
            <label style={S.label} htmlFor="amb">Ambiguous phrases (comma-separated)</label>
            <input id="amb" style={{ ...S.input, width: "100%", boxSizing: "border-box" }}
              value={ambiguous} onChange={(e) => setAmbiguous(e.target.value)} placeholder="sales, profit" />
            <div style={S.muted}>
              Phrases that could also mean another metric. Verity asks a clarifying question
              instead of guessing when one of these shows up.
            </div>

            <label style={S.label} htmlFor="format">Number format</label>
            <select id="format" style={S.input} value={format} onChange={(e) => setFormat(e.target.value)}>
              {formatOptions.map((f) => <option key={f || "unset"} value={f}>{f || "(unset)"}</option>)}
            </select>

            <label style={S.label} htmlFor="timedim">Time dimension</label>
            <select id="timedim" style={S.input} value={timeDim} onChange={(e) => setTimeDim(e.target.value)}>
              <option value="">(none — no “last month” questions)</option>
              {timeDim && !columns.some((c) => c.qualified === timeDim) && (
                <option value={timeDim}>{timeDim} (current)</option>
              )}
              {columns.map((c) => (
                <option key={c.qualified} value={c.qualified}>
                  {c.qualified}{c.type ? ` — ${c.type}` : ""}
                </option>
              ))}
            </select>
            {columns.length === 0 && (
              <div style={S.muted}>The API returned no profiled columns for this metric&apos;s table, so only the current value is offered.</div>
            )}

            <span style={S.label}>Dimensions people may group by</span>
            {Object.keys(dimsChecked).length === 0 && (
              <div style={S.muted}>None drafted. Add qualified dimensions below (for example customer.region) if this metric should break down.</div>
            )}
            {Object.keys(dimsChecked).map((d) => (
              <label key={d} style={{ display: "block", fontSize: 14 }}>
                <input type="checkbox" checked={!!dimsChecked[d]}
                  onChange={(e) => setDimsChecked({ ...dimsChecked, [d]: e.target.checked })} />{" "}
                <code>{d}</code>
              </label>
            ))}
            <input style={{ ...S.input, width: 420, marginTop: 6 }} value={extraDims}
              onChange={(e) => setExtraDims(e.target.value)}
              placeholder="Add more, comma-separated" aria-label="Additional dimensions" />
          </>
        )}

        {isMetric && !obj.derived && (obj.suggested_filters || []).length > 0 && (
          <div style={{ ...S.warn, marginTop: 20 }}>
            <strong>Suggested filters — unconfirmed proposals, not decisions</strong>
            <p style={{ margin: "6px 0" }}>
              Verity noticed these while profiling. <strong>Ignored suggestions do not change
              SQL</strong> — nothing below applies unless you copy it into the builder, check
              the values, and save it yourself.
            </p>
            {(obj.suggested_filters || []).map((s: any, i: number) => (
              <div key={i} style={{ borderTop: "1px solid #e5d9b8", padding: "10px 0" }}>
                <code>{s.column}</code> {OP_LABEL[s.op] || s.op || ""}
                {s.values?.length ? <> <strong>{s.values.map(String).join(", ")}</strong></> : null}
                {s.kind ? <span style={S.muted}> · {s.kind}</span> : null}
                <span style={S.muted}> · unconfirmed</span>
                {s.reason && <div style={S.muted}>{s.reason}</div>}
                {s.observed_values?.length > 0 && (
                  <div style={S.muted}>Observed values: {s.observed_values.map(String).join(", ")}</div>
                )}
                <button type="button" style={{ ...S.buttonPlain, marginTop: 6 }} onClick={() => useSuggestion(s)}>
                  Use this suggestion (fills the builder only)
                </button>
              </div>
            ))}
          </div>
        )}

        {isMetric && obj.derived && (
          <p style={S.muted}>
            No filter builder here: each parent&apos;s certified filters apply to its own half
            of the ratio (conditional aggregation). To change what counts, edit and re-certify
            a parent, then re-confirm this ratio.
          </p>
        )}
        {isMetric && !obj.derived && (
          <div style={{ marginTop: 20 }}>
            <span style={S.label}>Business filters — structured, validated, never free-form SQL</span>
            <p style={S.muted}>
              This is where a draft becomes a definition: which statuses count, whether deleted
              rows are out. Columns and values are checked against what was actually profiled;
              the API blocks anything else and says why.
            </p>
            {legacyFilters.length > 0 && (
              <div style={S.warn}>
                This draft carries older free-text filters:{" "}
                {legacyFilters.map((f, i) => <code key={i}>{f}{i < legacyFilters.length - 1 ? "; " : ""}</code>)}
                . They stay as they are unless you save structured filters below, which replaces them.
              </div>
            )}
            {filters.length === 0 && <p style={S.muted}>No structured filters. Every row counts, including the ones you probably do not mean.</p>}
            {filters.map((f, i) => {
              const meta = colMeta(f.column);
              const update = (next: Partial<FilterState>) =>
                setFilters(filters.map((x, j) => (j === i ? { ...x, ...next } : x)));
              return (
                <div key={i} style={{ border: "1px solid #ddd", borderRadius: 6, padding: 12, marginTop: 10 }}>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                    {columnOptions.length > 0 ? (
                      <select style={S.input} value={f.column} aria-label="Filter column"
                        onChange={(e) => update({ column: e.target.value, values: [], text: "" })}>
                        <option value="">(pick a column)</option>
                        {columnOptions.map((c) => (
                          <option key={c} value={c}>
                            {c}{colMeta(c)?.pii_suspected ? " (suspected PII)" : ""}{colMeta(c)?.type ? ` — ${colMeta(c).type}` : ""}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <input style={{ ...S.input, width: 300 }} value={f.column} aria-label="Filter column"
                        onChange={(e) => update({ column: e.target.value })}
                        placeholder="schema.table.column" />
                    )}
                    <select style={S.input} value={f.op} aria-label="Filter operator"
                      onChange={(e) => update({ op: e.target.value })}>
                      {OPS.map((o) => <option key={o} value={o}>{OP_LABEL[o]}</option>)}
                    </select>
                    <button type="button" style={S.buttonPlain}
                      onClick={() => setFilters(filters.filter((_, j) => j !== i))}>
                      Remove
                    </button>
                  </div>
                  {meta?.pii_suspected && (
                    <div style={{ color: "#b91c1c", fontSize: 14, marginTop: 6 }}>
                      This column is flagged as suspected PII. The API may block filtering on it.
                    </div>
                  )}
                  {NULL_OPS.includes(f.op) ? (
                    <p style={S.muted}>No values needed for this operator.</p>
                  ) : checkboxMode(f) ? (
                    <div style={{ marginTop: 8 }}>
                      <div style={S.muted}>Values actually observed in this column — pick the ones that count:</div>
                      {meta.observed_values.map((v: any) => (
                        <label key={String(v)} style={{ display: "inline-block", marginRight: 16, fontSize: 14 }}>
                          <input type="checkbox" checked={f.values.some((x) => x === v)}
                            onChange={(e) => update({
                              values: e.target.checked ? [...f.values, v] : f.values.filter((x) => x !== v),
                            })} />{" "}
                          {String(v)}
                        </label>
                      ))}
                    </div>
                  ) : (
                    <div style={{ marginTop: 8 }}>
                      <input style={{ ...S.input, width: 420 }} value={f.text} aria-label="Filter values"
                        onChange={(e) => update({ text: e.target.value })}
                        placeholder="Values, comma-separated (e.g. succeeded, paid — or 100)" />
                      <div style={S.muted}>
                        {meta?.observed_values?.length
                          ? `Observed: ${meta.observed_values.map(String).join(", ")}`
                          : "No observed values profiled for this column; the API still validates what you enter."}
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
            <button type="button" style={{ ...S.buttonPlain, marginTop: 10 }}
              onClick={() => setFilters([...filters, { column: columnOptions[0] || "", op: "in", values: [], text: "" }])}>
              Add a filter
            </button>
          </div>
        )}

        <div style={{ marginTop: 20, display: "flex", gap: 12, alignItems: "center" }}>
          <button style={S.button} disabled={busy === "save"} onClick={save}>
            {busy === "save" ? "Saving…" : "Save draft edits"}
          </button>
          {unsaved && <span style={S.muted}>Unsaved changes: {relevant.join(", ")}</span>}
        </div>
        {saveMsg && <p>{saveMsg}</p>}
        <ErrorBox error={saveErr} title="Save blocked" />
      </section>

      {isMetric && (
        <section style={S.card}>
          <h2 style={{ marginTop: 0 }}>Preview before you certify</h2>
          <p style={S.muted}>
            Compiles the saved draft and runs it read-only against the warehouse.{" "}
            <strong>Draft preview — not certified, not askable yet.</strong> Previewing changes
            nothing; it exists so nobody certifies blind.
          </p>
          {unsaved && (
            <div style={S.warn}>
              You have unsaved edits ({relevant.join(", ")}). Preview compiles the draft as
              saved on the server, so save first — otherwise you would be previewing a
              definition you no longer mean.
            </div>
          )}
          <div style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 10 }}>
            <label htmlFor="preview-dim" style={{ fontSize: 14 }}>Break down by</label>
            <select id="preview-dim" style={S.input} value={previewDim} onChange={(e) => setPreviewDim(e.target.value)}>
              <option value="">(no breakdown — one number)</option>
              {timeDim && ["day", "week", "month", "quarter", "year"].map((g) => (
                <option key={g} value={g}>{g} (time grain)</option>))}
              {currentDims.map((d) => <option key={d} value={d}>{d}</option>)}
            </select>
            <button style={S.button} disabled={unsaved || busy === "preview"} onClick={runPreview}>
              {busy === "preview" ? "Running read-only…" : "Preview SQL and result"}
            </button>
          </div>
          <ErrorBox error={previewErr} title="Preview blocked" />
          {preview && preview.status === "cost_refusal" && (
            <div style={S.cost} role="alert">
              <p style={{ marginTop: 0 }}>
                <strong>COST_REFUSAL — refused before billing.</strong> The draft may be
                perfectly good; previewing it would scan more than the cap allows. A preview
                reads all time, so a partitioned metric with no time filter is exactly the
                scan this refusal exists to stop.
              </p>
              {preview.answer && <p>{preview.answer}</p>}
              <CostRefusal refusal={preview.refusal}
                budgetsHref={`/workspaces/${encodeURIComponent(wid)}#bigquery-budgets`} />
              <CostWarnings warnings={preview.warnings} />
              <CostPanel cost={preview.cost} title="The price it refused" />
              {preview.sql && (
                <><strong>SQL that would have run — it did not run</strong>
                <pre style={S.sql}>{preview.sql}</pre></>
              )}
              <p style={S.muted}>
                Nothing was previewed, so do not certify on the strength of this screen.
                Either the certifier deliberately raises the cap, or the definition gets
                narrower — then preview again.
              </p>
            </div>
          )}
          {preview && preview.status !== "cost_refusal" && (
            <div style={{ marginTop: 14 }}>
              <p><strong>Draft preview — not certified, not askable yet.</strong>
                {preview.row_count !== undefined ? ` ${preview.row_count} row(s).` : ""}
                {preview.note ? ` ${preview.note}` : ""}</p>
              <CostWarnings warnings={preview.warnings} />
              {preview.derived_lineage && <DerivedLineage lineage={preview.derived_lineage} />}
              <RowsTable rows={preview.rows || []} />
              <CostPanel cost={preview.cost} title="What this preview cost" />
              {preview.sql && <><strong>SQL that ran</strong><pre style={S.sql}>{preview.sql}</pre></>}
              <p style={S.muted}>
                Sanity-check this number against something you already trust before certifying.
                If it is wrong, the fix is up there in the definition — never in the answer.
              </p>
            </div>
          )}
        </section>
      )}

      <section style={S.card}>
        <h2 style={{ marginTop: 0 }}>Decide</h2>
        {decision ? (
          <div style={decision.action === "certify" ? S.ok : S.warn}>
            {decision.action === "certify" ? (
              <p style={{ margin: 0 }}>
                <strong>Certified:</strong> {decision.name || name}
                {decision.version !== undefined ? ` v${decision.version}` : ""}
                {decision.by ? ` by ${decision.by}` : ""}. It can now answer questions —
                and every answer will cite this version.
              </p>
            ) : (
              <p style={{ margin: 0 }}>
                <strong>Rejected:</strong> {decision.name || name}. The draft is kept with your
                reason; it cannot answer questions.
              </p>
            )}
            {(decision.warnings || []).map((w: string, i: number) => (
              <div key={i} style={S.warn}>{w}</div>
            ))}
            <p><a href={`/workspaces/${encodeURIComponent(wid)}`}>Back to the review queue and Ask →</a></p>
          </div>
        ) : (
          <>
            {unsaved && (
              <div style={S.warn}>
                Unsaved edits ({relevant.join(", ")}). Save — and for a metric, preview — before
                certifying, so the certified version is the one you actually reviewed.
              </div>
            )}
            {obj.tier === "probably_not" && (
              <div style={S.warn} role="alert">
                <strong>Warning at certify time:</strong> {obj.tier_reason}
                <label style={{ display: "block", marginTop: 8, fontSize: 14 }}>
                  <input type="checkbox" checked={acknowledge}
                    onChange={(e) => setAcknowledge(e.target.checked)} />{" "}
                  I have read the demotion reason and this is a real metric in my warehouse.
                  Record my acknowledgement in the audit log.
                </label>
              </div>
            )}
            <div style={{ display: "flex", gap: 12, marginTop: 12, flexWrap: "wrap" }}>
              <button style={S.button} disabled={unsaved || busy === "certify"} onClick={() => decide("certify")}>
                {busy === "certify" ? "Certifying…" : `Certify this ${kind}`}
              </button>
            </div>
            <label style={S.label} htmlFor="reason">Or reject it, with a reason (kept with the draft)</label>
            <div style={{ display: "flex", gap: 8 }}>
              <input id="reason" style={{ ...S.input, flex: 1 }} value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder="e.g. duplicate of net_revenue / test table / sums an ID column" />
              <button style={S.buttonPlain} disabled={busy === "reject"} onClick={() => decide("reject")}>
                {busy === "reject" ? "Rejecting…" : "Reject"}
              </button>
            </div>
            <ErrorBox error={decisionErr} title="Decision blocked" />
          </>
        )}
        {isMetric && !obj.derived && (
          <div style={{ marginTop: 18, borderTop: "1px solid #ddd", paddingTop: 10 }}>
            <strong>Clone as a new draft</strong>
            <p style={S.muted}>
              The completed-vs-all move: clone this metric, give the clone different filters,
              certify both, then build the ratio. No certification carries over to the clone.
            </p>
            <div style={{ display: "flex", gap: 8 }}>
              <input style={{ ...S.input, width: 300 }} value={cloneName} aria-label="Clone name"
                onChange={(e) => setCloneName(e.target.value)}
                placeholder="completed_orders" />
              <button style={S.buttonPlain} disabled={busy === "clone" || !cloneName.trim()}
                onClick={async () => {
                  setCloneErr(null); setCloneMsg(null);
                  if (!reviewer.trim()) { setCloneErr(new Error("Add your name above first — the clone records who made it.")); return; }
                  setBusy("clone");
                  try {
                    setCloneMsg(await post(`${objPath}/clone`,
                      { name: cloneName.trim(), created_by: reviewer.trim() }));
                  } catch (e) { setCloneErr(e); }
                  setBusy("");
                }}>
                {busy === "clone" ? "Cloning…" : "Clone draft"}
              </button>
            </div>
            {cloneMsg && (
              <p>Draft clone created:{" "}
                <a href={`/workspaces/${encodeURIComponent(wid)}/objects/metric/${encodeURIComponent(cloneMsg.object?.name || "")}`}>
                  {cloneMsg.object?.name} — edit its filters →
                </a>
              </p>
            )}
            <ErrorBox error={cloneErr} title="Clone blocked" />
          </div>
        )}
      </section>
    </main>
  );
}
