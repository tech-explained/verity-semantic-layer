"use client";
import { useEffect, useState } from "react";
const API = "http://localhost:8000";
export default function Review() {
  const [queue, setQueue] = useState<any[]>([]);
  const [msg, setMsg] = useState("");
  async function load() {
    try { const r = await fetch(`${API}/v1/review-queue`); const j = await r.json(); setQueue(j.queue || []); }
    catch { setMsg("API not reachable at localhost:8000"); }
  }
  useEffect(() => { load(); }, []);
  async function act(item: any, action: string) {
    const who = window.prompt("Your name/email (recorded as certifier/reviewer):", "da@example.com") || "unknown";
    let body: any = action === "certify" ? { certifier: who } : { reviewer: who, reason: window.prompt("Reason:") || "" };
    const r = await fetch(`${API}/v1/objects/${item.kind}/${item.name}/${action}`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const j = await r.json();
    setMsg(r.ok ? `${action} ok: ${item.name}` : `blocked: ${j.detail || JSON.stringify(j)}`);
    load();
  }
  return (
    <main style={{ fontFamily: "system-ui", padding: 32, maxWidth: 900, margin: "0 auto" }}>
      <h1>Review Queue — lowest confidence first</h1>
      <p><a href="/">← Back to Ask</a></p>
      {msg && <p><strong>{msg}</strong></p>}
      <table border={1} cellPadding={6} style={{ borderCollapse: "collapse", width: "100%" }}>
        <thead><tr><th>Kind</th><th>Name</th><th>Confidence</th><th>Label / Evidence</th><th>Actions</th></tr></thead>
        <tbody>{queue.map((x) => (
          <tr key={x.kind + x.name}>
            <td>{x.kind}</td><td>{x.name}</td><td>{x.confidence}</td><td>{x.label}</td>
            <td>
              <button onClick={() => act(x, "certify")}>Certify</button>{" "}
              <button onClick={() => act(x, "reject")}>Reject</button>
            </td>
          </tr>))}
        </tbody>
      </table>
      <p style={{ color: "#666" }}>Certification is versioned and recorded in the audit trail. Rejected drafts are kept with their reason.</p>
    </main>
  );
}
