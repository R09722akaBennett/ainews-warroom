// The site is static assets; this Worker only runs for /api/* (see run_worker_first in wrangler.jsonc).
// It forwards those requests unchanged to the read API on bennett-hub, which sits behind a Cloudflare Tunnel.
// Authentication, rate limiting and the audit log all live in that service, so nothing here inspects the
// token and nothing is cached: the responses carry `Cache-Control: private` and the Worker must not widen that.

const JSON_HEADERS = { "content-type": "application/json", "cache-control": "no-store" };

function failure(status, code, message) {
  return new Response(JSON.stringify({ error: { code, message } }), { status, headers: JSON_HEADERS });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (!url.pathname.startsWith("/api/")) {
      return env.ASSETS.fetch(request);
    }
    if (!env.API_ORIGIN) {
      return failure(503, "upstream_unavailable", "the read API is not configured");
    }
    const target = new URL(url.pathname + url.search, env.API_ORIGIN);
    let upstream;
    try {
      upstream = await fetch(new Request(target, request));
    } catch {
      return failure(503, "upstream_unavailable", "the read API is temporarily unavailable");
    }
    // fetch() does not throw on 5xx: a stopped service or tunnel comes back as cloudflared's 502 or Cloudflare's
    // 530 HTML page. The read API's own errors are JSON, so a non-JSON 5xx can only be the path to it failing.
    const type = upstream.headers.get("content-type") || "";
    if (upstream.status >= 500 && !type.includes("application/json")) {
      return failure(503, "upstream_unavailable", "the read API is temporarily unavailable");
    }
    return upstream;
  },
};
