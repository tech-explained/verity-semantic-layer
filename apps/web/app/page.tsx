"use client";
import { useState } from "react";

export default function Home() {
  const [q, setQ] = useState("");
  const [res, setRes] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: any) {
    e.preventDefault(); setBusy(true);
    try {
      const r = await fetch("http://localhost:8000/v1/ask", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: q }),
      });
      setRes(await r.json());
    } catch { setRes({ status: "error", answer: "API not reachable at localhost:8000 — start it with uvicorn." }); }
    setBusy(false);
  }
  return (
    <main style={{ fontFamily: "system-ui", padding: 32, maxWidth: 860, margin: "0 auto" }}>
      <h1>Verity — Ask, governed by certified definitions only</h1>
      <form onSubmit={submit} style={{ display: "flex", gap: 8 }}>
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="What was net revenue by region?"
          style={{ flex: 1, padding: 10 }} />
        <button disabled={busy} style={{ padding: "10px 18px" }}>{busy ? "…" : "Ask"}</button>
      </form>
      <p><a href="/review">Review Queue → certify drafted definitions</a></p>
      {res && (
        <section style={{ marginTop: 24 }}>
          <p><strong>{res.status.toUpperCase()}:</strong> {res.answer}</p>
          {res.rows?.length > 0 && (
            <table border={1} cellPadding={6} style={{ borderCollapse: "collapse" }}>
              <thead><tr>{Object.keys(res.rows[0]).map((k) => <th key={k}>{k}</th>)}</tr></thead>
              <tbody>{res.rows.map((row: any, i: number) => (
                <tr key={i}>{Object.values(row).map((v: any, j: number) => <td key={j}>{String(v)}</td>)}</tr>))}
              </tbody>
            </table>
          )}
          {res.definitions?.length > 0 && (
            <details open style={{ marginTop: 16 }}>
              <summary>How this was calculated — certified definitions used</summary>
              <ul>{res.definitions.map((d: any) => <li key={d.name}><strong>{d.name} v{d.version}</strong> — {d.description}</li>)}</ul>
              <pre style={{ whiteSpace: "pre-wrap", background: "#111", color: "#eee", padding: 12 }}>{res.sql}</pre>
            </details>
          )}
        </section>
      )}
    </main>
  );
}
