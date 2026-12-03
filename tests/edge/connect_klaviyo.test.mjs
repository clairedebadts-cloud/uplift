// Offline tests for supabase/functions/connect-klaviyo (run: node --test tests/edge/).
// Node strips the TypeScript types; Deno.env is stubbed. Every network call is a fake: no real
// Klaviyo or Supabase is contacted. The key below is synthetic.
import { test } from "node:test";
import assert from "node:assert/strict";

const logs = [];
globalThis.Deno = {
  env: { get: (k) => ({ SUPABASE_URL: "https://stg.example.supabase.co", SUPABASE_ANON_KEY: "anon",
                        SUPABASE_SERVICE_ROLE_KEY: "service" })[k] },
};
const origLog = console.log;
console.log = (...a) => logs.push(a.join(" "));

const { handle, KLAVIYO_VALIDATE_URL, KLAVIYO_REVISION } = await import(
  "../../supabase/functions/connect-klaviyo/index.ts");

const WS = "11111111-1111-4111-8111-111111111111";
const KEY = "pk_synthetic_test_key_9f3c";

function fakeFetch({ owner = true, klaviyo = 200, store = 200 } = {}) {
  const calls = [];
  const fn = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    const u = String(url);
    if (u.endsWith("/auth/v1/user")) return new Response(JSON.stringify({ id: "user-a" }), { status: 200 });
    if (u.includes("/rest/v1/workspace_members")) return new Response(JSON.stringify(owner ? [{ role: "owner" }] : []), { status: 200 });
    if (u.startsWith("https://a.klaviyo.com/")) return new Response(JSON.stringify({ data: [{ attributes: { test_account: true } }] }), { status: klaviyo });
    if (u.includes("/rpc/store_klaviyo_key")) return new Response(JSON.stringify("9f3c"), { status: store });
    return new Response("not found", { status: 404 });
  };
  return { fn, calls };
}

const req = (body, jwt = "user-jwt") => new Request("https://fn/connect-klaviyo", {
  method: "POST", headers: { Authorization: `Bearer ${jwt}`, "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

test("success returns only connected and last 4 characters", async () => {
  logs.length = 0;
  const f = fakeFetch();
  const r = await handle(req({ workspace_id: WS, api_key: KEY }), f.fn);
  assert.equal(r.status, 200);
  const body = await r.json();
  assert.deepEqual(body, { connected: true, last4: "9f3c" });
  assert.ok(!JSON.stringify(body).includes(KEY));
  assert.ok(!logs.join("\n").includes(KEY), "key must never be logged");
});

test("validation is one read-only GET to /api/accounts with the pinned revision", async () => {
  const f = fakeFetch();
  await handle(req({ workspace_id: WS, api_key: KEY }), f.fn);
  const k = f.calls.filter((c) => c.url.startsWith("https://a.klaviyo.com/"));
  assert.equal(k.length, 1);
  assert.equal(k[0].url, KLAVIYO_VALIDATE_URL);
  assert.equal(k[0].init.method, "GET");
  assert.equal(k[0].init.headers.revision, KLAVIYO_REVISION);
  assert.equal(KLAVIYO_REVISION, "2026-10-15");
});

test("non-owner is refused before Klaviyo or Vault is touched", async () => {
  const f = fakeFetch({ owner: false });
  const r = await handle(req({ workspace_id: WS, api_key: KEY }), f.fn);
  assert.equal(r.status, 403);
  assert.ok(!f.calls.some((c) => c.url.startsWith("https://a.klaviyo.com/") || c.url.includes("store_klaviyo_key")));
});

test("rejected key is not stored and not echoed", async () => {
  logs.length = 0;
  const f = fakeFetch({ klaviyo: 401 });
  const r = await handle(req({ workspace_id: WS, api_key: KEY }), f.fn);
  assert.equal(r.status, 400);
  const text = await r.text();
  assert.ok(!text.includes(KEY) && !text.includes("9f3c"));
  assert.ok(!f.calls.some((c) => c.url.includes("store_klaviyo_key")));
  assert.ok(!logs.join("\n").includes(KEY));
});

test("vault failure does not leak the key", async () => {
  const f = fakeFetch({ store: 500 });
  const r = await handle(req({ workspace_id: WS, api_key: KEY }), f.fn);
  assert.equal(r.status, 500);
  assert.ok(!(await r.text()).includes(KEY));
});

test("missing session and bad input are rejected", async () => {
  const f = fakeFetch();
  assert.equal((await handle(req({ workspace_id: WS, api_key: KEY }, ""), f.fn)).status, 401);
  assert.equal((await handle(req({ workspace_id: "x", api_key: KEY }), f.fn)).status, 400);
  assert.equal((await handle(req({ workspace_id: WS, api_key: "has space key" }), f.fn)).status, 400);
  assert.equal(f.calls.length, 0);
});

test.after(() => { console.log = origLog; });
