# MCP Spotlight payment webhook

A Cloudflare Worker that turns Dodo Payments webhooks into lines in [`data/sponsors.json`](../data/sponsors.json),
then starts the site workflow so the Spotlight board on https://mcp.aianytime.net/spotlight/ updates in a few minutes.

It verifies every request's Standard Webhooks signature, records each payment once (retries are ignored),
marks refunds, and opens a GitHub issue labelled `spotlight` for anything it cannot match to a listed server
(no slug, unknown server, wrong currency, below the minimum). The ledger is public, so it stores only a short
hash of Dodo's payment id, never names or emails.

## One-time setup

1. **Dodo product** (start in Test mode). Create a one-time product, *Pay What You Want*, currency USD,
   minimum $19, name it "MCP Spotlight". Copy its product id (`pdt_…`).
2. **GitHub token**: a fine-grained token for `AIAnytime/Awesome-MCP-Servers` only, with
   Contents: read and write, Issues: read and write, Actions: read and write.
3. **Deploy the worker** (needs a free Cloudflare account):
   ```bash
   cd worker
   npx wrangler login
   npx wrangler deploy
   npx wrangler secret put GITHUB_TOKEN
   ```
   Note the URL it prints, e.g. `https://mcp-spotlight-webhook.<you>.workers.dev`.
4. **Dodo webhook**: in Dodo, add a webhook endpoint `https://…workers.dev/webhook/dodo` for the events
   `payment.succeeded` and `refund.succeeded`. Copy its signing secret (`whsec_…`), then:
   ```bash
   npx wrangler secret put DODO_WEBHOOK_KEY
   ```
5. **Turn on the buttons**: put the checkout link in [`data/spotlight.json`](../data/spotlight.json):
   ```json
   { "checkout": "https://checkout.dodopayments.com/buy/pdt_…", "minimum": 19, "currency": "USD" }
   ```
   and push. Until `checkout` is set, the site says "Payments open soon".
6. **Test**: make a test-mode payment from a server page's *Boost this server* button and watch
   `npx wrangler tail`. A new line should appear in `data/sponsors.json` and the board should update.
   Then switch the product, webhook and link to Live mode.

## Tests

```bash
node worker/test.mjs
```

Signs events the way Dodo does and fakes the GitHub API: bad signatures, stale timestamps, duplicates,
unmatched payments, refunds and concurrent writes are all covered.
