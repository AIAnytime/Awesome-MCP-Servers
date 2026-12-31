// Offline test of the Spotlight webhook: signs events like Dodo would and fakes the GitHub API.
// Run: node worker/test.mjs
import assert from "node:assert/strict";
import { createHmac, randomBytes } from "node:crypto";
import worker, { verify } from "./src/index.js";

const secretBytes = randomBytes(24);
const env = {
  DODO_WEBHOOK_KEY: "whsec_" + secretBytes.toString("base64"),
  GITHUB_TOKEN: "test-token",
  REPO: "AIAnytime/Awesome-MCP-Servers",
  BRANCH: "main",
  WORKFLOW: "site.yml",
  CURRENCY: "USD",
  MIN_CENTS: "1900",
  SPOTLIGHT_PRODUCTS: "pdt_spot_live,pdt_spot_test",
};

function signed(event, { ts = Math.floor(Date.now() / 1000), tamper = false } = {}) {
  const raw = JSON.stringify(event);
  const id = "msg_" + randomBytes(6).toString("hex");
  const sig = createHmac("sha256", secretBytes).update(`${id}.${ts}.${raw}`).digest("base64");
  return new Request("https://w.example/webhook/dodo", {
    method: "POST",
    body: tamper ? raw.replace("1900", "9999") : raw,
    headers: { "webhook-id": id, "webhook-timestamp": String(ts), "webhook-signature": `v1,bogus v1,${sig}` },
  });
}

// --- fake GitHub
let ledger = { payments: [] }, sha = 1, calls = [];
globalThis.fetch = async (url, init = {}) => {
  const u = new URL(url), method = init.method || "GET";
  calls.push(`${method} ${u.pathname}`);
  if (u.pathname.endsWith("/contents/servers/agent-coach.json")) return new Response("{}", { status: 200 });
  if (u.pathname.includes("/contents/servers/")) return new Response("{}", { status: 404 });
  if (u.pathname.endsWith("/contents/data/sponsors.json") && method === "GET")
    return Response.json({ sha: String(sha), content: Buffer.from(JSON.stringify(ledger)).toString("base64") });
  if (u.pathname.endsWith("/contents/data/sponsors.json") && method === "PUT") {
    const body = JSON.parse(init.body);
    if (body.sha !== String(sha)) return new Response("conflict", { status: 409 });
    ledger = JSON.parse(Buffer.from(body.content, "base64").toString()); sha++;
    return Response.json({});
  }
  if (u.pathname.endsWith("/dispatches")) return new Response(null, { status: 204 });
  if (u.pathname.endsWith("/issues")) return Response.json({ number: 1 }, { status: 201 });
  return new Response("unexpected", { status: 500 });
};

const pay = (payment_id, slug, total_amount = 1900, currency = "USD") =>
  ({ business_id: "bus_1", type: "payment.succeeded", timestamp: new Date().toISOString(), data: { payment_id, total_amount, currency, metadata: { slug }, product_cart: [{ product_id: "pdt_spot_live", quantity: 1 }] } });

// 1. signature checks
assert.equal((await worker.fetch(signed(pay("pay_1", "agent-coach"), { tamper: true }), env)).status, 401, "tampered body rejected");
assert.equal((await worker.fetch(signed(pay("pay_1", "agent-coach"), { ts: Math.floor(Date.now() / 1000) - 900 }), env)).status, 401, "old timestamp rejected");
assert.equal(await verify(env.DODO_WEBHOOK_KEY, new Headers(), "{}"), false, "missing headers rejected");

// 2. a good payment is recorded once, and triggers a rebuild
let res = await worker.fetch(signed(pay("pay_1", "agent-coach")), env);
assert.equal(res.status, 200);
assert.equal(ledger.payments.length, 1);
assert.equal(ledger.payments[0].slug, "agent-coach");
assert.equal(ledger.payments[0].amount, 1900);
assert.match(ledger.payments[0].id, /^[0-9a-f]{16}$/);
assert.ok(!JSON.stringify(ledger).includes("pay_1"), "raw payment id never stored");
assert.ok(calls.some((c) => c.endsWith("/dispatches")), "site rebuild requested");

// 3. Dodo retrying the same event does not double count
calls = [];
await worker.fetch(signed(pay("pay_1", "agent-coach")), env);
assert.equal(ledger.payments.length, 1, "idempotent");
assert.ok(!calls.some((c) => c.endsWith("/dispatches")), "no rebuild for a duplicate");

// 4. unknown server, wrong currency and too-small amounts become issues, not ledger lines
for (const ev of [pay("pay_2", "not-listed"), pay("pay_3", "agent-coach", 5000, "EUR"), pay("pay_4", "agent-coach", 500), pay("pay_5", "")]) {
  calls = [];
  const r = await (await worker.fetch(signed(ev), env)).json();
  assert.equal(r.recorded, false, JSON.stringify(r));
  assert.ok(calls.some((c) => c.endsWith("/issues")), "issue opened");
}
assert.equal(ledger.payments.length, 1);

// 4b. a local-currency payment ranks by its USD settlement amount
{
  const ev = pay("pay_inr", "agent-coach", 241093, "INR");
  Object.assign(ev.data, { settlement_amount: 2500, settlement_currency: "USD" });
  const r = await (await worker.fetch(signed(ev), env)).json();
  assert.equal(r.recorded, true, JSON.stringify(r));
  assert.equal(ledger.payments.at(-1).amount, 2500);
  assert.equal(ledger.payments.at(-1).currency, "USD");
  ledger.payments.pop();
}

// 5. refunds mark the payment, once
await worker.fetch(signed({ type: "refund.succeeded", data: { payment_id: "pay_1", refund_id: "ref_1" } }), env);
assert.equal(ledger.payments[0].refunded, true);

// 6. a concurrent write is retried
ledger = { payments: [] };
const realFetch = globalThis.fetch;
let raced = false;
globalThis.fetch = async (url, init = {}) => {
  if (!raced && init.method === "PUT") { raced = true; sha++; return new Response("conflict", { status: 409 }); }
  return realFetch(url, init);
};
await worker.fetch(signed(pay("pay_9", "agent-coach", 2500)), env);
assert.equal(ledger.payments.length, 1, "recorded after a retry");

// 6b. payments for the account's other products are ignored quietly (no ledger line, no issue)
{
  calls = [];
  const ev = pay("pay_academy", "", 1200);
  ev.data.product_cart = [{ product_id: "pdt_academy", quantity: 1 }];
  const r = await (await worker.fetch(signed(ev), env)).json();
  assert.deepEqual(r, { ignored: "not a Spotlight product" });
  assert.ok(!calls.some((c) => c.endsWith("/issues")), "no issue for other products");
}

// 7. other events are ignored
assert.deepEqual(await (await worker.fetch(signed({ type: "payment.failed", data: {} }), env)).json(), { ignored: "payment.failed" });

// 8. advertising: placement requests, admin listing, click redirects
{
  const store = new Map();
  const kv = {
    get: async (k, type) => { const v = store.get(k); return v == null ? null : type === "json" ? JSON.parse(v) : v; },
    put: async (k, v) => { store.set(k, v); },
    list: async ({ prefix }) => ({ keys: [...store.keys()].filter((k) => k.startsWith(prefix)).map((name) => ({ name })), list_complete: true }),
  };
  const aenv = { ...env, ADS: kv, ADMIN_KEY: "admin-secret", SITE_URL: "https://mcp.aianytime.net" };
  const prevFetch = globalThis.fetch;
  let issueBodies = [];
  globalThis.fetch = async (url, init = {}) => {
    const u = new URL(url);
    if (u.pathname === "/api/placements.json") return Response.json({ placements: [{ id: "acme-home", url: "https://acme.example/?ref=x" }] });
    if (u.pathname.endsWith("/issues") && init.method === "POST") { issueBodies.push(init.body); return Response.json({ number: 7 }, { status: 201 }); }
    if (/\/issues\/7$/.test(u.pathname)) return Response.json({});
    return prevFetch(url, init);
  };
  const form = (body, ip = "1.2.3.4") => new Request("https://w.example/ads/request", {
    method: "POST", body: JSON.stringify(body),
    headers: { "content-type": "application/json", origin: "https://mcp.aianytime.net", "cf-connecting-ip": ip },
  });
  const good = { company: "Acme", website: "https://acme.example", email: "ads@acme.example", slot: "home", budget: "$99", message: "hi" };

  let r = await worker.fetch(form(good), aenv);
  assert.equal(r.status, 200);
  assert.equal(r.headers.get("access-control-allow-origin"), "https://mcp.aianytime.net");
  assert.equal(issueBodies.length, 1, "owner notified (no Resend key: issue fallback)");
  assert.ok(!issueBodies[0].includes("acme"), "no personal details in the public issue");

  assert.equal((await worker.fetch(form({ ...good, email: "nope" }), aenv)).status, 422, "bad email rejected");
  assert.equal((await worker.fetch(form({ ...good, slot: "billboard" }), aenv)).status, 422, "bad slot rejected");
  const before = [...store.keys()].filter((k) => k.startsWith("req:")).length;
  assert.equal((await worker.fetch(form({ ...good, fax: "spam" }), aenv)).status, 200, "honeypot looks fine to bots");
  assert.equal([...store.keys()].filter((k) => k.startsWith("req:")).length, before, "honeypot not stored");

  for (let i = 0; i < 4; i++) await worker.fetch(form(good, "9.9.9.9"), aenv);
  assert.equal((await worker.fetch(form(good, "9.9.9.9"), aenv)).status, 200);
  assert.equal((await worker.fetch(form(good, "9.9.9.9"), aenv)).status, 429, "rate limited per IP");

  assert.equal((await worker.fetch(new Request("https://w.example/ads/requests"), aenv)).status, 401, "admin needs the key");
  const list = await (await worker.fetch(new Request("https://w.example/ads/requests", { headers: { authorization: "Bearer admin-secret" } }), aenv)).json();
  assert.equal(list.requests[0].company, "Acme");

  r = await worker.fetch(new Request("https://w.example/go/acme-home"), aenv);
  assert.equal(r.status, 302);
  assert.equal(r.headers.get("location"), "https://acme.example/?ref=x");
  r = await worker.fetch(new Request("https://w.example/go/unknown"), aenv);
  assert.equal(r.headers.get("location"), "https://mcp.aianytime.net/", "unknown ids never redirect off-site");
  const clicks = await (await worker.fetch(new Request("https://w.example/ads/clicks", { headers: { authorization: "Bearer admin-secret" } }), aenv)).json();
  assert.equal(clicks.clicks[0].placement, "acme-home");
  assert.equal(clicks.clicks[0].clicks, 1);
  // with a Resend key, the request is emailed with reply-to set to the requester
  let mails = [];
  globalThis.fetch = async (url, init = {}) => {
    if (String(url) === "https://api.resend.com/emails") { mails.push(JSON.parse(init.body)); return Response.json({ id: "m1" }); }
    return Response.json({ number: 8 }, { status: 201 });
  };
  const menv = { ...aenv, RESEND_API_KEY: "re_test", NOTIFY_EMAIL: "owner@example.com" };
  assert.equal((await worker.fetch(form({ ...good, company: "Mail Co" }, "5.5.5.5"), menv)).status, 200);
  assert.equal(mails.length, 1);
  assert.deepEqual(mails[0].to, ["owner@example.com"]);
  assert.equal(mails[0].reply_to, "ads@acme.example");
  assert.match(mails[0].subject, /Mail Co/);
  assert.match(mails[0].text, /https:\/\/acme\.example/);
  globalThis.fetch = prevFetch;
}

console.log("worker tests: all passed");
