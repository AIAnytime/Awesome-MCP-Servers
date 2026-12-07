"""MCP Spotlight: a paid, clearly labelled leaderboard on top of the directory.

How it works (modelled on outbid.lol, adapted so money never touches the nightly checks):
- Anyone can pay any amount at or above the minimum to put a listed server on the board.
- Rank is the total paid for that server, all time. Paying again tops it up. Nobody is ever removed,
  only pushed down when someone pays more. Ties go to whoever reached the amount first.
- The top 3 are shown as Sponsored cards on the home page, the top one per category on that category's
  page, and the top README_SLOTS in the README through images the site redraws on every build.
- A spot never changes a server's status, checks or position in the directory itself. A server whose
  last DOWN_PAUSE checks all failed keeps its rank but is not featured until it answers again.

Data:
- data/spotlight.json  {"checkout": "https://checkout.dodopayments.com/buy/pdt_...", "minimum": 19, "currency": "USD"}
- data/sponsors.json   {"payments": [{"id", "slug", "amount" (cents), "currency", "at", "refunded"?}]}
  written by the payment webhook (worker/). It is public: no names or emails, only a short hash of the
  payment id so a buyer can find their own line.
"""

import html
import json
from pathlib import Path
from urllib.parse import urlencode

FEATURED = 3
README_SLOTS = 5
CATEGORIES: dict[str, str] = {}  # set by build.py
DOWN_PAUSE = 3


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def money(cents: int) -> str:
    return f"${cents / 100:,.0f}" if cents % 100 == 0 else f"${cents / 100:,.2f}"


def load(root: Path) -> tuple[dict, list[dict]]:
    config_path, ledger_path = root / "data" / "spotlight.json", root / "data" / "sponsors.json"
    config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    config.setdefault("minimum", 19)
    config.setdefault("currency", "USD")
    config.setdefault("checkout", "")
    ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.exists() else {"payments": []}
    return config, ledger["payments"]


def board(payments: list[dict], servers: list[dict]) -> list[dict]:
    """Ranked entries: [{"entry", "total", "since", "payments", "paused"}], highest total first."""
    by_slug = {e["slug"]: e for e in servers}
    totals: dict[str, dict] = {}
    for p in sorted(payments, key=lambda p: p["at"]):
        if p.get("refunded") or p["slug"] not in by_slug:
            continue
        row = totals.setdefault(p["slug"], {"entry": by_slug[p["slug"]], "total": 0, "since": p["at"], "payments": 0})
        row["total"] += int(p["amount"])
        row["payments"] += 1
        row["since"] = p["at"]  # when it reached its current total; earlier wins a tie
    rows = sorted(totals.values(), key=lambda r: (-r["total"], r["since"]))
    for r in rows:
        history = r["entry"]["status"].get("history", "")
        r["paused"] = len(history) >= DOWN_PAUSE and set(history[-DOWN_PAUSE:]) == {"d"}
    return rows


def featured(rows: list[dict], category: str | None = None, limit: int = FEATURED) -> list[dict]:
    return [r for r in rows if not r["paused"] and (category is None or r["entry"]["category"] == category)][:limit]


def price_for(rows: list[dict], rank: int, config: dict) -> int:
    """Cents a newcomer needs to pay to take `rank` (1-based)."""
    floor = int(config["minimum"]) * 100
    if rank <= len(rows):
        return max(floor, rows[rank - 1]["total"] + 100)
    return floor


def checkout_url(config: dict, slug: str, site_url: str, cents: int | None = None) -> str:
    if not config["checkout"]:
        return ""
    params = {"metadata_slug": slug, "redirect_url": f"{site_url}/spotlight/thanks/?s={slug}"}
    if cents:
        params["paymentAmount"] = f"{cents / 100:.2f}"
    return f"{config['checkout']}?{urlencode(params)}"


# ---------------------------------------------------------------- page pieces


def sponsored_cards(rows: list[dict], root: str, title: str = "Spotlight") -> str:
    if not rows:
        return ""
    cards = "".join(
        f'<li class="spot"><span class="spot-rank">#{i}</span>'
        f'<div><h3><a href="{root}s/{r["entry"]["slug"]}/">{esc(r["entry"]["name"])}</a>'
        f'<span class="cat cat-{r["entry"]["category"]}">{esc(CATEGORIES.get(r["entry"]["category"], r["entry"]["category"]))}</span></h3>'
        f'<p>{esc(plain_text(r["entry"]["description"]))}</p></div>'
        f'<span class="spot-paid">{money(r["total"])}</span></li>'
        for i, r in enumerate(rows, 1)
    )
    return (
        f'<section class="spotlight"><div class="spot-head"><h2>{esc(title)} <span class="sponsored">Sponsored</span></h2>'
        f'<a href="{root}spotlight/">How it works · claim a spot</a></div><ul class="spots">{cards}</ul></section>'
    )


def plain_text(text: str) -> str:
    import re

    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = text.replace("`", "")
    return text if len(text) <= 160 else text[:157].rsplit(" ", 1)[0] + "…"


def boost_box(entry: dict, rows: list[dict], config: dict, site_url: str) -> str:
    slug = entry["slug"]
    mine = next((i for i, r in enumerate(rows, 1) if r["entry"]["slug"] == slug), None)
    top = price_for(rows, 1, config)
    if mine:
        r = rows[mine - 1]
        state = f"<p>Rank <b>#{mine}</b> on the Spotlight board with {money(r['total'])} paid.</p>"
        if mine > 1:
            state += f"<p class=\"note\">Add {money(rows[0]['total'] + 100 - r['total'])} to take #1.</p>"
    else:
        state = f"<p>Not on the Spotlight board yet. {money(price_for(rows, 1, config))} takes #1 today; anything from {money(int(config['minimum']) * 100)} gets a spot.</p>"
    link = checkout_url(config, slug, site_url, top if not mine else None)
    button = f'<a class="btn" href="{esc(link)}" rel="nofollow">Boost this server</a>' if link else '<p class="note">Payments open soon.</p>'
    return f'<section class="boost"><h2>Spotlight</h2>{state}{button} <a href="../../spotlight/">How the board works</a></section>'


def spotlight_page(rows: list[dict], config: dict, servers: list[dict], site_url: str, generated: str) -> str:
    minimum = int(config["minimum"]) * 100
    table = "".join(
        f'<tr class="{"paused" if r["paused"] else ""}"><td>#{i}</td><td><a href="../s/{r["entry"]["slug"]}/">{esc(r["entry"]["name"])}</a>'
        f'{" <span class=\"pill down\">paused: down</span>" if r["paused"] else ""}</td>'
        f'<td><span class="cat cat-{r["entry"]["category"]}">{esc(CATEGORIES.get(r["entry"]["category"], r["entry"]["category"]))}</span></td>'
        f'<td><b>{money(r["total"])}</b></td><td>{r["payments"]}</td><td>{esc(r["since"][:10])}</td></tr>'
        for i, r in enumerate(rows, 1)
    ) or '<tr><td colspan="6">Nobody yet. The first spot is #1.</td></tr>'
    options = "".join(f'<option value="{e["slug"]}">{esc(e["name"])}</option>' for e in sorted(servers, key=lambda e: e["name"].lower()))
    open_ = bool(config["checkout"])
    claim = (
        f"""<div class="claim">
<label for="pick">Your server</label>
<select id="pick"><option value="">Choose a listed server…</option>{options}</select>
<label for="amt">Amount (USD)</label>
<input id="amt" type="number" min="{minimum // 100}" step="1" value="{price_for(rows, 1, config) // 100}">
<a id="go" class="btn" href="#" aria-disabled="true">Claim the spot</a>
<p class="note" id="where"></p>
</div>"""
        if open_
        else '<p class="note">Payments open soon.</p>'
    )
    script = (
        f"""
(()=>{{const rows={json.dumps([r["total"] for r in rows])},base={json.dumps(config["checkout"])},min={minimum},site={json.dumps(site_url)};
const pick=document.getElementById('pick'),amt=document.getElementById('amt'),go=document.getElementById('go'),where=document.getElementById('where');
const p=new URLSearchParams(location.search);if(p.get('s'))pick.value=p.get('s');
function upd(){{const c=Math.round((+amt.value||0)*100),ok=pick.value&&c>=min;let r=rows.filter(t=>t>=c).length+1;
where.textContent=c<min?'The minimum is $'+(min/100)+'.':'That is #'+r+' on the board today'+(pick.value?'':' — pick your server first')+'.';
go.setAttribute('aria-disabled',ok?'false':'true');
go.href=ok?base+'?'+new URLSearchParams({{metadata_slug:pick.value,paymentAmount:(c/100).toFixed(2),redirect_url:site+'/spotlight/thanks/?s='+pick.value}}):'#';}}
pick.addEventListener('change',upd);amt.addEventListener('input',upd);upd();}})();"""
        if open_
        else ""
    )
    body = f"""
<div class="hero">
<h1>MCP Spotlight: <em>claim #1 for {money(price_for(rows, 1, config))}.</em></h1>
<p class="lede">A public leaderboard for MCP servers in this directory. Pay once, any amount from {money(minimum)}. Your rank is the total you have paid, for good: you are never removed, only pushed down when someone pays more. The top 3 sit above the directory on the home page, the top one in each category leads that category, and the top {README_SLOTS} show in the GitHub README.</p>
</div>
{claim}
<section>
<h2>The board</h2>
<div class="scroll"><table><thead><tr><th>Rank</th><th>Server</th><th>Category</th><th>Paid</th><th>Payments</th><th>Since</th></tr></thead><tbody>{table}</tbody></table></div>
</section>
<section class="faq">
<h2>Rules</h2>
<details open><summary>What does a spot buy?</summary><p>Placement only: a clearly labelled Sponsored card and a place on this board. It does not change a server's status, its nightly checks, its tool list or where it sits in the directory itself.</p></details>
<details><summary>Which servers can take a spot?</summary><p>Any server already listed in the directory. Not listed yet? Add it with a pull request first; listings are reviewed before they appear.</p></details>
<details><summary>What if my server goes down?</summary><p>It keeps its rank and its total. If its last {DOWN_PAUSE} nightly checks all failed, it is left out of the featured cards until it answers again.</p></details>
<details><summary>Can I top up?</summary><p>Yes. Pay again for the same server and the amounts add up.</p></details>
<details><summary>Refunds?</summary><p>Payments are for placement and are not refunded, except when we take a listing down for breaking the directory's rules. Payments are handled by Dodo Payments, the merchant of record, which also handles sales tax and VAT.</p></details>
<details><summary>Where is the record?</summary><p>Every payment is a line in <a href="https://github.com/AIAnytime/Awesome-MCP-Servers/blob/main/data/sponsors.json"><code>data/sponsors.json</code></a> in the public repository: server, amount and date, never names or emails.</p></details>
</section>
<p class="note">Board as of {esc(generated.replace("T", " ").replace("Z", " UTC"))}.</p>
"""
    return body, script


def thanks_page() -> str:
    return """
<div class="hero"><h1>Thank you. <em>Your spot is on its way.</em></h1>
<p class="lede">Your payment is being recorded. The board and the home page update within a few minutes, once the site rebuilds.</p>
<p><a class="btn" href="../">See the board</a></p></div>
"""


# ---------------------------------------------------------------- README slots

SLOT_W, SLOT_H = 420, 64


def slot_svg(row: dict | None, rank: int, price: int) -> str:
    def t(s: str, n: int) -> str:
        return esc(s if len(s) <= n else s[: n - 1] + "…")

    if row:
        title, sub, right = t(row["entry"]["name"], 34), t(plain_text(row["entry"]["description"]), 58), "Sponsored"
        bg, ink, mute = "#ffffff", "#121118", "#5f6470"
    else:
        title, sub, right = "Your MCP server here", f"Claim #{rank} from {money(price)} at mcp.aianytime.net/spotlight", "Open"
        bg, ink, mute = "#FBFDFE", "#4b2a9a", "#5f6470"
    font = "-apple-system,BlinkMacSystemFont,'SF Pro Text','Segoe UI',Roboto,Helvetica,Arial,sans-serif"
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{SLOT_W}" height="{SLOT_H}" viewBox="0 0 {SLOT_W} {SLOT_H}" role="img" aria-label="Spotlight #{rank}: {title}">
<rect x="0.5" y="0.5" width="{SLOT_W - 1}" height="{SLOT_H - 1}" rx="12" fill="{bg}" stroke="#e1e6ec"/>
<text x="16" y="38" font-family="{font}" font-size="20" font-weight="700" fill="#5b3df5">#{rank}</text>
<text x="56" y="28" font-family="{font}" font-size="15" font-weight="600" fill="{ink}">{title}</text>
<text x="56" y="47" font-family="{font}" font-size="12" fill="{mute}">{sub}</text>
<rect x="{SLOT_W - 86}" y="10" width="74" height="20" rx="10" fill="#ede2fe"/>
<text x="{SLOT_W - 49}" y="24" text-anchor="middle" font-family="{font}" font-size="11" font-weight="500" fill="#4b2a9a">{right}</text>
</svg>"""


def redirect_page(target: str) -> str:
    return f"""<!doctype html><meta charset="utf-8"><meta name="robots" content="noindex"><title>Redirecting…</title>
<meta http-equiv="refresh" content="0; url={esc(target)}"><link rel="canonical" href="{esc(target)}">
<p><a href="{esc(target)}">Continue</a></p>"""


def write_slots(out: Path, rows: list[dict], config: dict, site_url: str) -> None:
    shown = featured(rows, limit=README_SLOTS)
    for rank in range(1, README_SLOTS + 1):
        row = shown[rank - 1] if rank <= len(shown) else None
        folder = out / "spotlight" / "go" / str(rank)
        folder.mkdir(parents=True, exist_ok=True)
        (out / "spotlight" / f"slot-{rank}.svg").write_text(slot_svg(row, rank, price_for(rows, rank, config)), encoding="utf-8")
        target = row["entry"]["url"] if row else f"{site_url}/spotlight/"
        (folder / "index.html").write_text(redirect_page(target), encoding="utf-8")


def readme_block(site_url: str) -> str:
    cells = "\n".join(
        f'<a href="{site_url}/spotlight/go/{i}/"><img src="{site_url}/spotlight/slot-{i}.svg" alt="Spotlight #{i}" width="{SLOT_W}"></a>'
        for i in range(1, README_SLOTS + 1)
    )
    return cells


CSS = """
.spotlight{margin:6px 0 22px}
.spot-head{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
.spot-head h2{margin:0;display:flex;gap:8px;align-items:center}
.spot-head a{font-size:.9rem}
.sponsored{font:500 .72rem/1.35 var(--sans);border-radius:999px;padding:2px 9px;background:var(--purple-bg);color:var(--purple-fg)}
.spots{list-style:none;margin:10px 0 0;padding:0;display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(min(100%,280px),1fr))}
.spot{display:grid;grid-template-columns:auto 1fr auto;gap:12px;align-items:start;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.spot:hover{border-color:var(--accent)}
.spot-rank{font-weight:700;font-size:1.3rem;color:var(--accent);font-variant-numeric:tabular-nums}
.spot h3{margin:0;font-size:1rem;display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.spot h3 a{color:var(--ink);text-decoration:none}
.spot p{margin:6px 0 0;color:var(--mute);font-size:.9rem}
.spot-paid{font-weight:600;font-variant-numeric:tabular-nums;color:var(--mute);font-size:.88rem}
.boost{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin-top:22px}
.boost h2{margin-top:0}
.boost p{margin:4px 0 10px}
.claim{display:grid;grid-template-columns:auto 1fr;gap:10px 14px;align-items:center;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;max-width:640px;margin:8px 0 0}
.claim select,.claim input{font:inherit;color:var(--ink);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:8px 10px;min-width:0}
.claim .btn,.claim .note{grid-column:1/-1;justify-self:start}
.btn[aria-disabled=true]{opacity:.45;pointer-events:none}
tr.paused td{opacity:.6}
"""
