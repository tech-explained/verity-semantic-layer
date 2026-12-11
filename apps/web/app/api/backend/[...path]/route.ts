// Same-origin proxy to the Python API, for hosted deployments where the
// backend is private (Vercel Services injects BACKEND_URL via a service
// binding; no routing rule exposes Python to the internet). The browser
// only ever talks to this origin — set NEXT_PUBLIC_VERITY_API=/api/backend.
//
// This is a narrow forwarder, not an open proxy:
//  - only /health and /v1/* exist here (no /docs, no arbitrary backend path)
//  - only GET/POST/PATCH, JSON bodies capped well under the platform limit
//  - cookies and Authorization from the browser are NOT forwarded
//  - VERITY_API_KEY, if set, is added here from server env. That is the one
//    place an API key means something: the browser never sees it, so a
//    backend that somehow becomes addressable still refuses strangers.
//    (The same key in NEXT_PUBLIC_* would be theatre — never do that.)
// Local dev without BACKEND_URL falls back to the local uvicorn, so this
// route can be exercised before it is ever deployed.
import { NextRequest, NextResponse } from "next/server";

export const dynamic = "force-dynamic";

const MAX_BODY = 64 * 1024;

async function forward(req: NextRequest, path: string[]) {
  const joined = path.join("/");
  if (joined !== "health" && !joined.startsWith("v1/")) {
    return NextResponse.json({ error: "not_found", detail: "no such API path" }, { status: 404 });
  }
  if (path.some((p) => p === ".." || p === "." || p.includes("\\"))) {
    return NextResponse.json({ error: "not_found", detail: "no such API path" }, { status: 404 });
  }
  const base = (process.env.BACKEND_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
  const url = `${base}/${path.map(encodeURIComponent).join("/")}${req.nextUrl.search}`;

  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (process.env.VERITY_API_KEY) headers["X-API-Key"] = process.env.VERITY_API_KEY;

  let body: string | undefined;
  if (req.method !== "GET") {
    body = await req.text();
    if (body.length > MAX_BODY) {
      return NextResponse.json(
        { error: "too_large", detail: `request body over ${MAX_BODY} bytes` },
        { status: 413 }
      );
    }
  }

  let upstream: Response;
  try {
    upstream = await fetch(url, { method: req.method, headers, body, cache: "no-store" });
  } catch {
    return NextResponse.json(
      { error: "backend_unreachable", detail: "the Verity API service did not answer" },
      { status: 502 }
    );
  }
  return new NextResponse(await upstream.text(), {
    status: upstream.status,
    headers: {
      "Content-Type": upstream.headers.get("content-type") || "application/json",
      "Cache-Control": "no-store",
    },
  });
}

export const GET = (req: NextRequest, { params }: { params: { path: string[] } }) =>
  forward(req, params.path);
export const POST = (req: NextRequest, { params }: { params: { path: string[] } }) =>
  forward(req, params.path);
export const PATCH = (req: NextRequest, { params }: { params: { path: string[] } }) =>
  forward(req, params.path);
