import type { ReactNode } from "react";

export const metadata = {
  title: "Verity — governed semantic layer",
  description:
    "Connect a warehouse, review and certify drafted definitions, then ask questions answered only from certified definitions — with SQL and lineage, and honest refusals.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body style={{ margin: 0, background: "#fff" }}>
        <header
          style={{
            fontFamily: "system-ui, sans-serif",
            borderBottom: "1px solid #ddd",
            padding: "12px 32px",
            display: "flex",
            gap: 20,
            alignItems: "baseline",
          }}
        >
          <a href="/" style={{ fontWeight: 700, fontSize: 18, color: "#1a1a1a", textDecoration: "none" }}>
            Verity
          </a>
          <span style={{ color: "#555", fontSize: 14 }}>
            Answers only from certified definitions. Refusals are a feature.
          </span>
          <a href="/review" style={{ marginLeft: "auto", fontSize: 14 }}>Demo review queue</a>
        </header>
        {children}
      </body>
    </html>
  );
}
