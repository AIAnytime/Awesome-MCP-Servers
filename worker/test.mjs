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

console.log("worker tests: all passed");
