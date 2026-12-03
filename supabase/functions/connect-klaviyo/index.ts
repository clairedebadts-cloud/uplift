// connect-klaviyo: store a workspace's Klaviyo private API key, write-only.
//
// POST { "workspace_id": uuid, "api_key": string }   with the user's session JWT in Authorization.
// -> 200 { "connected": true, "last4": "ab12" }       nothing else, ever.
//
// 1. The caller must be signed in and be an owner of the workspace (checked server-side).
// 2. The key is validated with ONE read-only call: GET https://a.klaviyo.com/api/accounts with
//    fields[account]=test_account (scope accounts:read; documented by Klaviyo as the way to check
//    that a key belongs to the right account; revision 2026-10-15). The response body is discarded.
// 3. The key is stored in Supabase Vault through store_klaviyo_key (service role only).
// 4. The key is never logged, never echoed and never part of an error message.
//
// Secrets (SUPABASE_URL, SUPABASE_ANON_KEY, SUPABASE_SERVICE_ROLE_KEY) come from the Supabase
// function environment, not from code.

export const KLAVIYO_REVISION = "2026-10-15";
export const KLAVIYO_VALIDATE_URL = "https://a.klaviyo.com/api/accounts?fields%5Baccount%5D=test_account";
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status, headers: { ...CORS, "Content-Type": "application/json" },
  });
}

function log(event: string, fields: Record<string, unknown> = {}) {
  // never the key, never the user's email; ids and outcomes only
  console.log(JSON.stringify({ fn: "connect-klaviyo", event, ...fields }));
}

export function keyLooksValid(key: unknown): key is string {
  return typeof key === "string" && key.length >= 8 && key.length <= 200 && !/\s/.test(key);
}

export async function validateKey(key: string, fetchFn: typeof fetch = fetch): Promise<"ok" | "rejected" | "unavailable"> {
  try {
    const r = await fetchFn(KLAVIYO_VALIDATE_URL, {
      method: "GET",
      headers: {
        Authorization: `Klaviyo-API-Key ${key}`,
        revision: KLAVIYO_REVISION,
        accept: "application/vnd.api+json",
      },
      signal: AbortSignal.timeout(10_000),
    });
    await r.body?.cancel();             // body discarded unread
    if (r.status === 200) return "ok";
    if (r.status === 401 || r.status === 403) return "rejected";
    return "unavailable";
  } catch {
    return "unavailable";
  }
}

export async function handle(req: Request, fetchFn: typeof fetch = fetch): Promise<Response> {
  if (req.method === "OPTIONS") return new Response("ok", { headers: CORS });
  if (req.method !== "POST") return json({ error: "POST only" }, 405);

  const url = Deno.env.get("SUPABASE_URL");
  const anon = Deno.env.get("SUPABASE_ANON_KEY");
  const service = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
  if (!url || !anon || !service) return json({ error: "server not configured" }, 500);

  const jwt = /^Bearer\s+(\S+)$/i.exec(req.headers.get("Authorization") ?? "")?.[1];
  if (!jwt || jwt === anon) return json({ error: "sign in first" }, 401);

  let body: { workspace_id?: unknown; api_key?: unknown };
  try {
    body = await req.json();
  } catch {
    return json({ error: "invalid JSON body" }, 400);
  }
  const ws = body.workspace_id;
  if (typeof ws !== "string" || !UUID_RE.test(ws)) return json({ error: "invalid workspace_id" }, 400);
  if (!keyLooksValid(body.api_key)) return json({ error: "invalid key format" }, 400);
  const key = body.api_key;

  // 1. who is calling
  const u = await fetchFn(`${url}/auth/v1/user`, { headers: { apikey: anon, Authorization: `Bearer ${jwt}` } });
  if (!u.ok) return json({ error: "sign in first" }, 401);
  const userId = (await u.json()).id as string;

  // 2. owner of this workspace?
  const svc = { apikey: service, Authorization: `Bearer ${service}`, "Content-Type": "application/json" };
  const m = await fetchFn(
    `${url}/rest/v1/workspace_members?workspace_id=eq.${ws}&user_id=eq.${userId}&role=eq.owner&select=role`,
    { headers: svc },
  );
  if (!m.ok || (await m.json()).length === 0) {
    log("forbidden", { workspace_id: ws });
    return json({ error: "only a workspace owner can connect Klaviyo" }, 403);
  }

  // 3. one read-only validation call
  const v = await validateKey(key, fetchFn);
  if (v === "rejected") {
    log("key_rejected", { workspace_id: ws });
    return json({ error: "Klaviyo rejected the key. Create a private key with read-only scopes." }, 400);
  }
  if (v === "unavailable") {
    log("klaviyo_unavailable", { workspace_id: ws });
    return json({ error: "Klaviyo could not be reached. Try again later." }, 502);
  }

  // 4. store in Vault (service role only RPC)
  const s = await fetchFn(`${url}/rest/v1/rpc/store_klaviyo_key`, {
    method: "POST", headers: svc,
    body: JSON.stringify({ p_workspace_id: ws, p_user_id: userId, p_key: key }),
  });
  if (!s.ok) {
    await s.body?.cancel();
    log("store_failed", { workspace_id: ws, status: s.status });
    return json({ error: "could not store the key" }, 500);
  }
  await s.body?.cancel();
  log("connected", { workspace_id: ws });
  return json({ connected: true, last4: key.slice(-4) });
}

if (import.meta.main) Deno.serve((req) => handle(req));
