// 新故事通知：存放每台裝置的推播訂閱。
// 需要在 Cloudflare Pages 綁定一個 KV namespace，變數名稱 SUBS。
//
//   GET    /api/push                     → {ready}，App 用來判斷能不能開通知
//   POST   /api/push   {subscription}    → 訂閱（App 呼叫）
//   DELETE /api/push   {endpoint}        → 取消訂閱（App 或送通知程式呼叫）
//   GET    /api/push?list=1  + token     → 取得全部訂閱（只有 GitHub 送通知程式拿得到）
//
// token 不存在這裡，只存它的 SHA-256；真正的 token 由 GitHub 的 VAPID_PRIVATE_KEY 推算。
const TOKEN_HASH = "2564d984f8ebad71eb4fdd657ff9ab853d5a99904a0f044b29f9571de7d1e21d";

const json = (data, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json", "cache-control": "no-store" } });

async function sha256(text) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, "0")).join("");
}
const keyOf = endpoint => sha256(endpoint);

async function authorized(request) {
  const m = /^Bearer (.+)$/.exec(request.headers.get("authorization") || "");
  return !!m && (await sha256(m[1])) === TOKEN_HASH;
}

export async function onRequest({ request, env }) {
  const kv = env.SUBS;
  const url = new URL(request.url);

  if (request.method === "GET" && !url.searchParams.has("list")) return json({ ready: !!kv });
  if (!kv) return json({ error: "not configured" }, 503);

  if (request.method === "GET") {
    if (!(await authorized(request))) return json({ error: "forbidden" }, 403);
    const subs = [];
    let cursor;
    do {
      const page = await kv.list({ cursor });
      for (const k of page.keys) {
        const v = await kv.get(k.name);
        if (v) subs.push(JSON.parse(v));
      }
      cursor = page.list_complete ? null : page.cursor;
    } while (cursor);
    return json({ subs });
  }

  let body;
  try { body = await request.json(); } catch { return json({ error: "bad json" }, 400); }

  if (request.method === "POST") {
    const s = body.subscription;
    if (!s || typeof s.endpoint !== "string" || !/^https:\/\//.test(s.endpoint) || !s.keys?.p256dh || !s.keys?.auth)
      return json({ error: "bad subscription" }, 400);
    if (JSON.stringify(s).length > 2000) return json({ error: "too large" }, 400);
    const clean = { endpoint: s.endpoint, keys: { p256dh: s.keys.p256dh, auth: s.keys.auth } };
    await kv.put(await keyOf(s.endpoint), JSON.stringify(clean));
    return json({ ok: true });
  }

  if (request.method === "DELETE") {
    if (typeof body.endpoint !== "string") return json({ error: "bad endpoint" }, 400);
    await kv.delete(await keyOf(body.endpoint));
    return json({ ok: true });
  }

  return json({ error: "method not allowed" }, 405);
}
