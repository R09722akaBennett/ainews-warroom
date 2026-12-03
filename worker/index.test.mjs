// Run with: node --test worker/
import assert from "node:assert/strict";
import test from "node:test";
import worker from "./index.js";

const ORIGIN = "https://origin.example.com";

function env(extra = {}) {
  return { API_ORIGIN: ORIGIN, ASSETS: { fetch: async () => new Response("asset") }, ...extra };
}

test("forwards /api requests with path, query and headers intact", async (t) => {
  let seen;
  t.mock.method(globalThis, "fetch", async (req) => {
    seen = req;
    return new Response('{"ok":true}', { status: 200, headers: { etag: '"abc"' } });
  });
  const res = await worker.fetch(
    new Request("https://aiwarroom.bennettlabs.dev/api/v1/search?q=a%20b&limit=5", {
      headers: { authorization: "Bearer t", "if-none-match": '"abc"' },
    }),
    env(),
  );
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("etag"), '"abc"');
  assert.equal(seen.url, `${ORIGIN}/api/v1/search?q=a%20b&limit=5`);
  assert.equal(seen.headers.get("authorization"), "Bearer t");
  assert.equal(seen.headers.get("if-none-match"), '"abc"');
});

test("passes upstream 401 and 429 through untouched", async (t) => {
  for (const [status, retry] of [[401, null], [429, "12"]]) {
    t.mock.method(globalThis, "fetch", async () => {
      const headers = retry ? { "retry-after": retry } : {};
      return new Response("{}", { status, headers });
    });
    const res = await worker.fetch(new Request("https://x.test/api/v1/health"), env());
    assert.equal(res.status, status);
    assert.equal(res.headers.get("retry-after"), retry);
  }
});

test("an unreachable origin becomes the documented JSON error", async (t) => {
  t.mock.method(globalThis, "fetch", async () => {
    throw new TypeError("network down");
  });
  const res = await worker.fetch(new Request("https://x.test/api/v1/health"), env());
  assert.equal(res.status, 503);
  assert.equal((await res.json()).error.code, "upstream_unavailable");
});

test("a non-JSON 5xx from the tunnel becomes the documented JSON error", async (t) => {
  for (const status of [502, 530]) {
    t.mock.method(globalThis, "fetch", async () => new Response("<html>error</html>", { status, headers: { "content-type": "text/html" } }));
    const res = await worker.fetch(new Request("https://x.test/api/v1/health"), env());
    assert.equal(res.status, 503);
    assert.equal((await res.json()).error.code, "upstream_unavailable");
  }
});

test("a JSON 5xx from the API itself is passed through", async (t) => {
  t.mock.method(globalThis, "fetch", async () => new Response('{"error":{"code":"upstream_unavailable"}}', { status: 503, headers: { "content-type": "application/json" } }));
  const res = await worker.fetch(new Request("https://x.test/api/v1/health"), env());
  assert.equal(res.status, 503);
  assert.equal((await res.json()).error.code, "upstream_unavailable");
});

test("without API_ORIGIN the Worker refuses instead of guessing", async () => {
  const res = await worker.fetch(new Request("https://x.test/api/v1/health"), env({ API_ORIGIN: "" }));
  assert.equal(res.status, 503);
});

test("non-API paths go to the static assets", async () => {
  const res = await worker.fetch(new Request("https://x.test/reports/2026-12-03"), env());
  assert.equal(await res.text(), "asset");
});
