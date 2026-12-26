// MCP Spotlight payment webhook (Cloudflare Worker).
//
// Dodo Payments calls POST /webhook/dodo after a payment. This worker:
//   1. verifies the Standard Webhooks signature (webhook-id / webhook-timestamp / webhook-signature),
//   2. on payment.succeeded, appends {id, slug, amount, currency, at} to data/sponsors.json in the repo,
//      on refund.succeeded, marks that payment refunded,
//   3. starts the "Check servers and publish site" workflow so the board updates in minutes.
// Anything it cannot match to a listed server becomes a GitHub issue for a human, never a silent drop.
// The ledger is public, so it stores no names or emails: only a short hash of Dodo's payment id.
//
// Secrets (wrangler secret put): DODO_WEBHOOK_KEY, GITHUB_TOKEN
// Vars (wrangler.toml): REPO, BRANCH, WORKFLOW, CURRENCY, MIN_CENTS

import { handleAds } from "./ads.js";

const LEDGER = "data/sponsors.json";
const TOLERANCE_SECONDS = 300;

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const ads = await handleAds(request, env, url, ctx);
    if (ads) return ads;
    if (request.method === "GET" && url.pathname === "/") return new Response("MCP Spotlight webhook: ok\n");
    if (request.method !== "POST" || url.pathname !== "/webhook/dodo") return new Response("Not found\n", { status: 404 });

    const raw = await request.text();
    const ok = await verify(env.DODO_WEBHOOK_KEY, request.headers, raw);
    if (!ok) {
      await explainFailure(env.DODO_WEBHOOK_KEY || "", request.headers, raw);
      return new Response("Bad signature\n", { status: 401 });
    }

    let event;
    try {
      event = JSON.parse(raw);
    } catch {
      return new Response("Bad JSON\n", { status: 400 });
    }
    try {
      const result = await handle(event, env);
      return Response.json(result);
    } catch (err) {
      // Non-2xx makes Dodo retry later; the ledger write is idempotent on the payment id.
      console.error("spotlight webhook failed", err && err.stack ? err.stack : String(err));
      return new Response("Temporary failure\n", { status: 500 });
    }
  },
};

// ------------------------------------------------------------------ signature

export async function verify(secret, headers, raw, now = Date.now()) {
  const id = headers.get("webhook-id");
  const ts = headers.get("webhook-timestamp");
  const sigs = headers.get("webhook-signature");
  if (!secret || !id || !ts || !sigs) return false;
  if (!/^\d+$/.test(ts) || Math.abs(now / 1000 - Number(ts)) > TOLERANCE_SECONDS) return false;

  const keyBytes = secret.startsWith("whsec_") ? fromBase64(secret.slice(6)) : new TextEncoder().encode(secret);
  const key = await crypto.subtle.importKey("raw", keyBytes, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mac = new Uint8Array(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(`${id}.${ts}.${raw}`)));
  const expected = toBase64(mac);
  return sigs.split(" ").some((part) => {
    const [version, sig] = part.split(",", 2);
    return version === "v1" && sig && timingSafeEqual(sig, expected);
  });
}

// Logs why a signature failed, never the secret: its shape, the timestamp skew, and which key encoding would match.
async function explainFailure(secret, headers, raw) {
  const id = headers.get("webhook-id") || "", ts = headers.get("webhook-timestamp") || "", sigs = headers.get("webhook-signature") || "";
  const shape = { length: secret.length, whsec: secret.startsWith("whsec_"), trimmedDiffers: secret.trim() !== secret };
  const variants = {
    base64AfterPrefix: () => fromBase64(secret.trim().replace(/^whsec_/, "")),
    rawWhole: () => new TextEncoder().encode(secret.trim()),
    rawAfterPrefix: () => new TextEncoder().encode(secret.trim().replace(/^whsec_/, "")),
  };
  const matches = [];
  for (const [name, bytes] of Object.entries(variants)) {
    try {
      const key = await crypto.subtle.importKey("raw", bytes(), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
      const mac = toBase64(new Uint8Array(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(`${id}.${ts}.${raw}`))));
      if (sigs.split(" ").some((p) => p.split(",")[1] === mac)) matches.push(name);
    } catch { /* not decodable this way */ }
  }
  console.log("signature failed", JSON.stringify({ shape, skewSeconds: Math.round(Date.now() / 1000 - Number(ts)), tsDigits: ts.length, sigVersions: sigs.split(" ").map((p) => p.split(",")[0]), matches }));
}

function timingSafeEqual(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function fromBase64(s) {
  const bin = atob(s);
  return Uint8Array.from(bin, (c) => c.charCodeAt(0));
}

function toBase64(bytes) {
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin);
}

async function shortHash(text) {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));
  return [...digest.slice(0, 8)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

// ------------------------------------------------------------------ events

export async function handle(event, env) {
  const type = event.type || event.event_type;
  const data = event.data || {};
  if (type === "payment.succeeded") return recordPayment(data, env);
  if (type === "refund.succeeded") return recordRefund(data, env);
  return { ignored: type || "unknown" };
}

// The Dodo account sells other products too; only payments that include a Spotlight product count here.
export function isSpotlightPayment(data, env) {
  const ids = String(env.SPOTLIGHT_PRODUCTS || "").split(",").map((x) => x.trim()).filter(Boolean);
  if (!ids.length) return true;
  const cart = Array.isArray(data.product_cart) ? data.product_cart : [];
  return cart.some((item) => ids.includes(item && item.product_id));
}

async function recordPayment(data, env) {
  if (!isSpotlightPayment(data, env)) return { ignored: "not a Spotlight product" };
  const paymentId = data.payment_id;
  // Buyers may pay in their local currency (adaptive pricing). Rank by the amount settled
  // in the board's currency when the checkout currency differs.
  const want = env.CURRENCY || "USD";
  const paidIn = String(data.currency || "").toUpperCase();
  const settledIn = String(data.settlement_currency || "").toUpperCase();
  const useSettlement = paidIn !== want && settledIn === want && data.settlement_amount != null;
  const amount = Number(useSettlement ? data.settlement_amount : data.total_amount);
  const currency = useSettlement ? settledIn : paidIn;
  const slug = String((data.metadata && data.metadata.slug) || "").trim();
  const id = paymentId ? await shortHash(paymentId) : "";
  const minCents = Number(env.MIN_CENTS || 1900);

  const problem = !paymentId
    ? "no payment_id in the event"
    : !Number.isInteger(amount) || amount <= 0
      ? `unexpected total_amount ${JSON.stringify(data.total_amount)}`
      : currency !== (env.CURRENCY || "USD")
        ? `currency ${currency || "missing"}, expected ${env.CURRENCY || "USD"}`
        : !/^[a-z0-9-]+$/.test(slug)
          ? `no valid server slug in metadata (got ${JSON.stringify(slug)})`
          : !(await serverExists(slug, env))
            ? `servers/${slug}.json is not in the directory`
            : amount < minCents
              ? `amount ${amount} is below the minimum ${minCents}`
              : null;
  if (problem) {
    await openIssue(env, `Spotlight payment needs a look (${id || "no id"})`,
      `A Dodo payment could not be added to the Spotlight board automatically: **${problem}**.\n\n` +
      `- Ledger id: \`${id || "n/a"}\` (sha256 of the Dodo payment id, first 16 hex)\n- Amount: ${Number.isFinite(amount) ? amount : "?"} ${currency || "?"} (smallest unit)\n- Slug: \`${slug || "none"}\`\n\n` +
      "Find the payment in the Dodo dashboard, then add it to `data/sponsors.json` by hand or refund it.");
    return { recorded: false, problem };
  }

  const changed = await updateLedger(env, (ledger) => {
    if (ledger.payments.some((p) => p.id === id)) return null; // already recorded (retry)
    ledger.payments.push({ id, slug, amount, currency, at: new Date().toISOString().replace(/\.\d+Z$/, "Z") });
    return `Spotlight: ${slug} +${(amount / 100).toFixed(2)} ${currency}`;
  });
  if (changed) await rebuild(env);
  return { recorded: changed, id, slug, amount };
}

async function recordRefund(data, env) {
  if (!data.payment_id) return { refunded: false, problem: "no payment_id" };
  const id = await shortHash(data.payment_id);
  const changed = await updateLedger(env, (ledger) => {
    const p = ledger.payments.find((x) => x.id === id);
    if (!p || p.refunded) return null;
    p.refunded = true;
    return `Spotlight: refund for ${p.slug}`;
  });
  if (changed) await rebuild(env);
  return { refunded: changed, id };
}

// ------------------------------------------------------------------ GitHub

function gh(env, path, init = {}) {
  return fetch(`https://api.github.com/repos/${env.REPO}${path}`, {
    ...init,
    headers: {
      authorization: `Bearer ${env.GITHUB_TOKEN}`,
      accept: "application/vnd.github+json",
      "user-agent": "mcp-spotlight-webhook",
      "x-github-api-version": "2022-11-28",
      ...(init.body ? { "content-type": "application/json" } : {}),
    },
  });
}

async function serverExists(slug, env) {
  const res = await gh(env, `/contents/servers/${slug}.json?ref=${env.BRANCH}`, { method: "GET" });
  if (res.status === 404) return false;
  if (!res.ok) throw new Error(`checking servers/${slug}.json: HTTP ${res.status}`);
  return true;
}

// Read-modify-write of the ledger with the file's sha, retried on a concurrent update.
async function updateLedger(env, mutate) {
  for (let attempt = 0; attempt < 4; attempt++) {
    const res = await gh(env, `/contents/${LEDGER}?ref=${env.BRANCH}`, { method: "GET" });
    if (!res.ok) throw new Error(`reading ledger: HTTP ${res.status}`);
    const file = await res.json();
    const ledger = JSON.parse(new TextDecoder().decode(fromBase64(file.content.replace(/\n/g, ""))));
    ledger.payments = ledger.payments || [];
    const message = mutate(ledger);
    if (!message) return false;
    const body = JSON.stringify({
      message,
      branch: env.BRANCH,
      sha: file.sha,
      content: toBase64(new TextEncoder().encode(JSON.stringify(ledger, null, 2) + "\n")),
      committer: { name: "MCP Spotlight", email: "spotlight@users.noreply.github.com" },
    });
    const put = await gh(env, `/contents/${LEDGER}`, { method: "PUT", body });
    if (put.ok) return true;
    if (put.status !== 409 && put.status !== 422) throw new Error(`writing ledger: HTTP ${put.status}`);
  }
  throw new Error("ledger kept changing underneath; giving up for this attempt");
}

async function rebuild(env) {
  const res = await gh(env, `/actions/workflows/${env.WORKFLOW}/dispatches`, { method: "POST", body: JSON.stringify({ ref: env.BRANCH }) });
  if (!res.ok) console.error("could not start the site workflow", res.status);
}

async function openIssue(env, title, body) {
  const res = await gh(env, "/issues", { method: "POST", body: JSON.stringify({ title, body, labels: ["spotlight"] }) });
  if (!res.ok) throw new Error(`opening issue: HTTP ${res.status}`);
}
