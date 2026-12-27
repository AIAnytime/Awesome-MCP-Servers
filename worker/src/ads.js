// Advertising: placement requests from /advertise/ and click counts for sponsored links.
//
//   POST /ads/request          form on the Advertise page. Stored privately in KV (never in the
//                              public repo). A GitHub issue with no personal details is opened and
//                              closed, so the owner gets a notification.
//   GET  /ads/requests         the stored requests, newest first. Needs "Authorization: Bearer ADMIN_KEY".
//   GET  /ads/clicks           click counts per placement and month. Same auth.
//   GET  /go/<id>              counts a click on a sponsored placement, then redirects to its url.
//                              Urls come from the site's /api/placements.json, so this is not an open redirect.
//
// Bindings: KV namespace ADS. Secrets: ADMIN_KEY, GITHUB_TOKEN, RESEND_API_KEY. Vars: SITE_URL, REPO, NOTIFY_EMAIL, MAIL_FROM.

const SLOTS = new Set(["home", "category", "youtube", "other"]);
const MAX_PER_IP_PER_DAY = 5;

const LIMITS = { company: 120, website: 300, email: 200, slot: 20, category: 60, budget: 60, message: 2000, name: 120 };

export function cors(env, request) {
  const origin = request.headers.get("origin") || "";
  const site = (env.SITE_URL || "https://mcp.aianytime.net").replace(/\/$/, "");
  const allowed = origin === site || /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/.test(origin);
  return {
    "access-control-allow-origin": allowed ? origin : site,
    "access-control-allow-methods": "POST, OPTIONS",
    "access-control-allow-headers": "content-type",
    "access-control-max-age": "86400",
    vary: "origin",
  };
}

export function cleanRequest(input) {
  const out = {};
  for (const [key, max] of Object.entries(LIMITS)) {
    out[key] = String(input[key] ?? "").replace(/[\u0000-\u0008\u000b-\u001f\u007f]/g, "").trim().slice(0, max);
  }
  const errors = [];
  if (!out.company) errors.push("company");
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(out.email)) errors.push("email");
  if (!/^https?:\/\/[^\s]+\.[^\s]+/.test(out.website)) errors.push("website");
  if (!SLOTS.has(out.slot)) errors.push("slot");
  if (out.slot !== "category") out.category = "";
  return { value: out, errors };
}

export async function handleAds(request, env, url, ctx) {
  const path = url.pathname;
  if (request.method === "OPTIONS" && path === "/ads/request") return new Response(null, { status: 204, headers: cors(env, request) });
  if (request.method === "POST" && path === "/ads/request") return submit(request, env, ctx);
  if (request.method === "GET" && path === "/ads/requests") return admin(request, env, () => listRequests(env));
  if (request.method === "GET" && path === "/ads/clicks") return admin(request, env, () => listClicks(env));
  if (request.method === "GET" && path.startsWith("/go/")) return click(env, decodeURIComponent(path.slice(4)), ctx);
  return null;
}

async function submit(request, env, ctx) {
  const headers = cors(env, request);
  let input;
  try {
    const type = request.headers.get("content-type") || "";
    input = type.includes("application/json") ? await request.json() : Object.fromEntries(await request.formData());
  } catch {
    return Response.json({ ok: false, error: "bad request" }, { status: 400, headers });
  }
  // Honeypot: people never see this field; simple bots fill it. Pretend success.
  if (String(input.fax || "").trim()) return Response.json({ ok: true }, { headers });

  const { value, errors } = cleanRequest(input);
  if (errors.length) return Response.json({ ok: false, error: "missing or invalid: " + errors.join(", ") }, { status: 422, headers });

  const ip = request.headers.get("cf-connecting-ip") || "unknown";
  const day = new Date().toISOString().slice(0, 10);
  const rateKey = `rate:${day}:${await hash(ip)}`;
  const count = Number((await env.ADS.get(rateKey)) || 0);
  if (count >= MAX_PER_IP_PER_DAY) return Response.json({ ok: false, error: "too many requests today, please email instead" }, { status: 429, headers });
  await env.ADS.put(rateKey, String(count + 1), { expirationTtl: 2 * 86400 });

  const at = new Date().toISOString().replace(/\.\d+Z$/, "Z");
  const id = at.replace(/[-:TZ]/g, "").slice(0, 12) + "-" + crypto.getRandomValues(new Uint32Array(1))[0].toString(36);
  const record = { id, at, ...value, country: (request.cf && request.cf.country) || "" };
  await env.ADS.put(`req:${at}:${id}`, JSON.stringify(record));

  const notify = notifyOwner(env, record).catch((err) => console.error("ads notify failed", String(err)));
  if (ctx && ctx.waitUntil) ctx.waitUntil(notify); else await notify;
  return Response.json({ ok: true, id }, { headers });
}

// Email the owner through Resend when a key is set; otherwise fall back to a GitHub issue.
async function notifyOwner(env, record) {
  if (env.RESEND_API_KEY && env.NOTIFY_EMAIL) return emailOwner(env, record);
  return issueOwner(env, record);
}

export function requestEmail(record) {
  const slot = record.slot + (record.category ? ` (${record.category})` : "");
  const lines = [
    `New placement request from the Advertise page.`,
    ``,
    `Company:  ${record.company}`,
    `Website:  ${record.website}`,
    `Name:     ${record.name || "-"}`,
    `Email:    ${record.email}`,
    `Slot:     ${slot}`,
    `Budget:   ${record.budget || "-"}`,
    `Country:  ${record.country || "-"}`,
    `Received: ${record.at}`,
    `Id:       ${record.id}`,
    ``,
    record.message ? `Message:\n${record.message}` : `No message.`,
    ``,
    `Reply to this email to answer them directly.`,
  ];
  return {
    subject: `Placement request: ${record.company} (${slot})`.replace(/[\r\n]+/g, " ").slice(0, 150),
    text: lines.join("\n"),
  };
}

async function emailOwner(env, record) {
  const { subject, text } = requestEmail(record);
  const res = await fetch("https://api.resend.com/emails", {
    method: "POST",
    headers: { authorization: `Bearer ${env.RESEND_API_KEY}`, "content-type": "application/json", "user-agent": "mcp-directory-ads" },
    body: JSON.stringify({
      from: env.MAIL_FROM || "MCP Directory <onboarding@resend.dev>",
      to: [env.NOTIFY_EMAIL],
      reply_to: record.email,
      subject,
      text,
    }),
  });
  if (!res.ok) {
    console.error("resend failed", res.status, (await res.text()).slice(0, 300));
    await issueOwner(env, record); // still leave a trace somewhere
  }
}

// The repo is public, so the issue says only that a request arrived and which slot type.
async function issueOwner(env, record) {
  if (!env.GITHUB_TOKEN || !env.REPO) return;
  const api = (path, init) => fetch(`https://api.github.com/repos/${env.REPO}${path}`, {
    ...init,
    headers: {
      authorization: `Bearer ${env.GITHUB_TOKEN}`, accept: "application/vnd.github+json",
      "user-agent": "mcp-directory-ads", "x-github-api-version": "2022-11-28", "content-type": "application/json",
    },
  });
  const res = await api("/issues", {
    method: "POST",
    body: JSON.stringify({
      title: `New placement request (${record.slot})`,
      body: `A placement request arrived from the Advertise page (request \`${record.id}\`). ` +
        "Its details are stored privately, not here. Read them with `python3 tools/adrequests.py`.",
      labels: ["advertising"],
    }),
  });
  if (!res.ok) throw new Error(`opening issue: HTTP ${res.status}`);
  const issue = await res.json();
  await api(`/issues/${issue.number}`, { method: "PATCH", body: JSON.stringify({ state: "closed", state_reason: "completed" }) });
}

async function admin(request, env, fn) {
  const given = (request.headers.get("authorization") || "").replace(/^Bearer\s+/i, "");
  if (!env.ADMIN_KEY || !safeEqual(given, env.ADMIN_KEY)) return new Response("Unauthorized\n", { status: 401 });
  return Response.json(await fn());
}

async function listAll(env, prefix) {
  const keys = [];
  let cursor;
  do {
    const page = await env.ADS.list({ prefix, cursor });
    keys.push(...page.keys.map((k) => k.name));
    cursor = page.list_complete ? undefined : page.cursor;
  } while (cursor);
  return keys;
}

async function listRequests(env) {
  const keys = (await listAll(env, "req:")).sort().reverse();
  const rows = await Promise.all(keys.map((k) => env.ADS.get(k, "json")));
  return { requests: rows.filter(Boolean) };
}

async function listClicks(env) {
  const keys = await listAll(env, "click:");
  const rows = await Promise.all(keys.map(async (k) => {
    const [, month, ...rest] = k.split(":");
    return { placement: rest.join(":"), month, clicks: Number((await env.ADS.get(k)) || 0) };
  }));
  return { clicks: rows.sort((a, b) => (b.month + a.placement).localeCompare(a.month + b.placement)) };
}

let placementsCache = { at: 0, map: null };

async function placementUrl(env, id) {
  if (!placementsCache.map || Date.now() - placementsCache.at > 5 * 60 * 1000) {
    const site = (env.SITE_URL || "https://mcp.aianytime.net").replace(/\/$/, "");
    const res = await fetch(`${site}/api/placements.json`, { cf: { cacheTtl: 300 } });
    if (res.ok) {
      const data = await res.json();
      placementsCache = { at: Date.now(), map: Object.fromEntries((data.placements || []).map((p) => [p.id, p.url])) };
    } else if (!placementsCache.map) {
      placementsCache = { at: Date.now(), map: {} };
    }
  }
  return placementsCache.map[id];
}

async function click(env, id, ctx) {
  const site = (env.SITE_URL || "https://mcp.aianytime.net").replace(/\/$/, "");
  const target = /^[a-z0-9-]{1,80}$/.test(id) ? await placementUrl(env, id) : undefined;
  if (!target || !/^https?:\/\//.test(target)) return Response.redirect(site + "/", 302);
  const key = `click:${new Date().toISOString().slice(0, 7)}:${id}`;
  // KV has no atomic increment; at sponsor-link volumes the rare lost count is acceptable.
  const bump = env.ADS.get(key).then((n) => env.ADS.put(key, String(Number(n || 0) + 1)));
  if (ctx && ctx.waitUntil) ctx.waitUntil(bump); else await bump;
  return new Response(null, { status: 302, headers: { location: target, "cache-control": "no-store", "referrer-policy": "origin" } });
}

async function hash(text) {
  const d = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));
  return [...d.slice(0, 8)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function safeEqual(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}
