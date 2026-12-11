"use client";
// Demo-pack review queue (the built-in demo only). Real workspaces get the
// full edit + preview flow under /workspaces/[id]; the demo endpoints here
// are certify/reject against the demo draft pack.
import { useEffect, useState } from "react";
import { ErrorBox, ReviewerField, S, api, fmtConfidence, post, useReviewer } from "../../lib/ui";
import { TierBadge } from "../../lib/sprint10";

export default function Review() {
  const [queue, setQueue] = useState<any[]>([]);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState<any>(null);
  const [reviewer, setReviewer] = useReviewer();
  const [reasons, setReasons] = useState<Record<string, string>>({});

  async function load() {
    try {
      const j = await api("/v1/review-queue");
      setQueue(j.queue || []); // server sorts recommended-first (Sprint 10)
      setErr(null);
    } catch (e) { setErr(e); }
  }
  useEffect(() => { load(); }, []);

  async function act(item: any, action: "certify" | "reject") {
    setMsg(""); setErr(null);
    if (!reviewer.trim()) { setMsg("Add your name or email first — decisions are recorded."); return; }
    const key = `${item.kind}/${item.name}`;
    if (action === "reject" && !(reasons[key] || "").trim()) {
      setMsg(`A rejection of ${item.name} needs a reason.`); return;
    }
    try {
      await post(
        `/v1/objects/${encodeURIComponent(item.kind)}/${encodeURIComponent(item.name)}/${action}`,
        action === "certify"
          ? { certifier: reviewer.trim() }
          : { reviewer: reviewer.trim(), reason: reasons[key].trim() }
      );
      setMsg(`${action === "certify" ? "Certified" : "Rejected"}: ${item.name}`);
      load();
    } catch (e) { setErr(e); }
  }

  return (
    <main style={S.main}>
      <p><a href="/">← Home</a></p>
      <h1>Demo review queue — recommended first, with reasons</h1>
      <p style={S.muted}>
        Drafts from the built-in demo warehouse. For a connected warehouse, use its workspace
        page instead — that flow adds editing and a live preview before certifying.
      </p>
      <ReviewerField value={reviewer} onChange={setReviewer} />
      {msg && <p><strong>{msg}</strong></p>}
      <ErrorBox error={err} title="Blocked" />
      {queue.length === 0 && !err && <p style={S.muted}>Queue is empty (or still loading).</p>}
      {queue.length > 0 && (
        <table style={{ ...S.table, width: "100%" }}>
          <thead>
            <tr>
              <th style={S.th}>Confidence</th><th style={S.th}>Kind</th><th style={S.th}>Name</th>
              <th style={S.th}>Tier and why</th><th style={S.th}>Decide</th>
            </tr>
          </thead>
          <tbody>
            {queue.map((x) => {
              const key = `${x.kind}/${x.name}`;
              return (
                <tr key={key}>
                  <td style={S.td}>{fmtConfidence(x.confidence)}</td>
                  <td style={S.td}>{x.kind}</td>
                  <td style={S.td}><code>{x.name}</code></td>
                  <td style={S.td}>
                    {x.label}
                    <div style={{ marginTop: 4 }}><TierBadge tier={x.tier} /></div>
                    <div style={{ fontSize: 13, color: "#333", marginTop: 4 }}>{x.tier_reason}</div>
                  </td>
                  <td style={S.td}>
                    <button style={S.buttonPlain} onClick={() => act(x, "certify")}>Certify</button>{" "}
                    <input style={{ ...S.input, width: 160 }} placeholder="Reject reason"
                      value={reasons[key] || ""} aria-label={`Reject reason for ${x.name}`}
                      onChange={(e) => setReasons({ ...reasons, [key]: e.target.value })} />{" "}
                    <button style={S.buttonPlain} onClick={() => act(x, "reject")}>Reject</button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      <p style={S.muted}>
        Certification is versioned and recorded in the audit trail. Rejected drafts are kept
        with their reason.
      </p>
    </main>
  );
}
