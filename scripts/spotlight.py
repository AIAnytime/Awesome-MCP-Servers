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
from urllib.parse import urlparse, urlencode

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
    band_html, script = band(rows, config, servers, site_url, "../", slots=10, full_link=False)
    body = f"""
<div class="hero">
<h1>MCP Spotlight</h1>
<p class="lede">A public leaderboard for MCP servers in this directory. Pay once, any amount from {money(minimum)}. Your rank is the total you have paid, for good: you are never removed, only pushed down when someone pays more. The top {BAND_ROWS} show above the directory on the home page and in the GitHub README, and the top one in each category leads that category.</p>
</div>
{band_html}
<section class="faq">
<h2>Rules</h2>
<details open><summary>What does a spot buy?</summary><p>Placement only: a clearly labelled Sponsored card and a place on this board. It does not change a server's status, its nightly checks, its tool list or where it sits in the directory itself.</p></details>
<details><summary>What is the starred row?</summary><p>A server built by AI Anytime, the team that runs this directory. It is shown as our own product, above the paid ranks: it is not a paid rank, has no price and does not change what any rank costs.</p></details>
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



# ---------------------------------------------------------------- Spotlight band (home + /spotlight/)

BAND_ROWS = 5


def domain(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def band(rows: list[dict], config: dict, servers: list[dict], site_url: str, root: str, slots: int = BAND_ROWS, full_link: bool = True) -> tuple[str, str]:
    """Outbid-style block: a 'Claim #1 for $X' bar with inline claim form, then ranked rows (open ranks shown too)."""
    minimum = int(config["minimum"]) * 100
    top = price_for(rows, 1, config)
    items = []
    # House spots: AI Anytime's own servers, pinned above the paid ranks and labelled as ours (never a paid rank or price).
    by_slug = {e["slug"]: e for e in servers}
    for slug in config.get("house", []):
        e = by_slug.get(slug)
        if not e:
            continue
        items.append(
            f'<li class="row house"><span class="rk" title="AI Anytime product">★</span>'
            f'<span class="av cat cat-{e["category"]}" aria-hidden="true">{esc(e["name"][:1].upper())}</span>'
            f'<div class="bd"><a class="nm" href="{root}s/{e["slug"]}/">{esc(e["name"])}</a>'
            f'<p>{esc(plain_text(e["description"]))}</p>'
            f'<p class="meta"><span class="cat cat-{e["category"]}">{esc(CATEGORIES.get(e["category"], e["category"]))}</span>'
            f'<a href="{esc(e["url"])}" rel="noopener">{esc(domain(e["url"]))}</a></p></div>'
            f'<span class="ours">From AI Anytime</span></li>'
        )
    for rank in range(1, max(slots, len(rows) if not full_link else 0) + 1):
        r = rows[rank - 1] if rank <= len(rows) else None
        cls = "row" + (" top" if rank <= 3 else "")
        if r:
            e = r["entry"]
            name = esc(e["name"])
            items.append(
                f'<li class="{cls}{" paused" if r["paused"] else ""}"><span class="rk">#{rank}</span>'
                f'<span class="av cat cat-{e["category"]}" aria-hidden="true">{esc(e["name"][:1].upper())}</span>'
                f'<div class="bd"><a class="nm" href="{root}s/{e["slug"]}/">{name}</a>'
                f'<p>{esc(plain_text(e["description"]))}</p>'
                f'<p class="meta"><span class="cat cat-{e["category"]}">{esc(CATEGORIES.get(e["category"], e["category"]))}</span>'
                f'<a href="{esc(e["url"])}" rel="sponsored noopener">{esc(domain(e["url"]))}</a>'
                f'{" · paused: down" if r["paused"] else ""}</p></div>'
                f'<span class="pr">{money(r["total"])}</span></li>'
            )
        else:
            price = price_for(rows, rank, config)
            items.append(
                f'<li class="{cls} open"><span class="rk">#{rank}</span><span class="av" aria-hidden="true">+</span>'
                f'<div class="bd"><b class="nm">Open spot</b><p>Your MCP server here. Claim #{rank} from {money(price)}.</p></div>'
                f'<a class="pr claim-at" href="#spot-q" data-claim="{price // 100}">{money(price)}</a></li>'
            )
    if config["checkout"]:
        names = "".join(f'<option value="{esc(e["name"])}" data-s="{e["slug"]}"></option>' for e in sorted(servers, key=lambda e: e["name"].lower()))
        bar = (
            f'<div class="claimbar" id="claim"><input id="spot-q" list="spot-servers" placeholder="Search your listed MCP server" aria-label="Your MCP server" autocomplete="off">'
            f'<datalist id="spot-servers">{names}</datalist>'
            f'<label class="usd"><span>$</span><input id="spot-amt" type="number" min="{minimum // 100}" step="1" value="{top // 100}" aria-label="Amount in US dollars"></label>'
            f'<a id="spot-go" class="btn" href="#" aria-disabled="true" rel="nofollow">Claim rank</a></div>'
            f'<p class="note" id="spot-where">Not listed yet? <a href="https://github.com/AIAnytime/Awesome-MCP-Servers/blob/main/CONTRIBUTING.md">Add your server</a> first.</p>'
        )
        js = f"""
(()=>{{const B={json.dumps([[r["entry"]["slug"], r["total"]] for r in rows])},base={json.dumps(config["checkout"])},min={minimum},site={json.dumps(site_url)};
const q=document.getElementById('spot-q'),amt=document.getElementById('spot-amt'),go=document.getElementById('spot-go'),w=document.getElementById('spot-where');if(!q)return;
const opts=[...document.getElementById('spot-servers').options],byName=new Map(opts.map(o=>[o.value.toLowerCase(),o.dataset.s]));
const slug=()=>byName.get(q.value.trim().toLowerCase())||'';
function upd(){{const s=slug(),c=Math.round((+amt.value||0)*100),ok=s&&c>=min,have=(B.find(b=>b[0]===s)||[0,0])[1],tot=have+c,r=B.filter(b=>b[0]!==s&&b[1]>=tot).length+1,nm=s?q.value.trim():'your server';
w.textContent=c<min?'The minimum is $'+min/100+'.':q.value&&!s?'Pick a server from the list: only servers in the directory can claim a spot.':have?'Adds to '+nm+"'s $"+have/100+': $'+tot/100+' in total, #'+r+' on the board.':'$'+(c/100)+' puts '+nm+' at #'+r+'.';
go.setAttribute('aria-disabled',ok?'false':'true');
go.href=ok?base+'?'+new URLSearchParams({{metadata_slug:s,paymentAmount:(c/100).toFixed(2),redirect_url:site+'/spotlight/thanks/?s='+s}}):'#';}}
q.addEventListener('input',upd);amt.addEventListener('input',upd);
document.querySelectorAll('[data-claim]').forEach(b=>b.addEventListener('click',e=>{{e.preventDefault();amt.value=b.dataset.claim;upd();q.focus();}}));
const pre=new URLSearchParams(location.search).get('s'),o=pre&&opts.find(o=>o.dataset.s===pre);if(o)q.value=o.value;upd();}})();"""
    else:
        bar, js = '<p class="note">Payments open soon.</p>', ""
    more = f'<a href="{root}spotlight/">Full board and rules →</a>' if full_link else ""
    html = (
        f'<section class="band" aria-labelledby="band-h"><div class="band-top">'
        f'<div><span class="sponsored">Spotlight · Sponsored</span>'
        f'<h2 id="band-h">Claim #1 for <span class="amt">{money(top)}</span></h2>'
        f'<p class="sub">Pay once, from {money(minimum)}. Rank is the total paid: outbid and you move down, never out.</p></div>{more}</div>'
        f'{bar}<ol class="rows">{"".join(items)}</ol></section>'
    )
    return html, js


# ---------------------------------------------------------------- floating card (every page)


def floater(rows: list[dict], config: dict, house: list[dict], root: str) -> str:
    """Small dismissible card: the paid #1 if there is one, else the first house spot (labelled as ours)."""
    top = next((r for r in rows if not r["paused"]), None)
    if top:
        e, tag = top["entry"], '<span class="sponsored">#1 · Sponsored</span>'
    elif house:
        e, tag = house[0], '<span class="ours">From AI Anytime</span>'
    else:
        return ""
    claim = money(price_for(rows, 1, config))
    return (
        f'<aside class="floater" id="floater" hidden aria-label="Spotlight">'
        f'<button class="fx" type="button" aria-label="Dismiss">×</button>'
        f'<div class="fl-top">{tag}<span class="fl-k">MCP Spotlight</span></div>'
        f'<a class="fl-main" href="{root}s/{e["slug"]}/"><span class="av cat cat-{e["category"]}" aria-hidden="true">{esc(e["name"][:1].upper())}</span>'
        f'<span><b>{esc(e["name"])}</b><small>{esc(plain_text(e["description"]))}</small></span></a>'
        f'<a class="fl-claim" href="{root}spotlight/">Claim #1 for {claim} →</a></aside>'
        "<script>(()=>{const f=document.getElementById('floater');if(!f)return;const k='floaterHiddenUntil';"
        "try{if(+localStorage.getItem(k)>Date.now())return}catch(e){}"
        "if(/\\/spotlight\\//.test(location.pathname))return;"
        "setTimeout(()=>{f.hidden=false;requestAnimationFrame(()=>f.classList.add('on'))},1200);"
        "f.querySelector('.fx').addEventListener('click',()=>{f.classList.remove('on');setTimeout(()=>f.hidden=true,200);"
        "try{localStorage.setItem(k,Date.now()+7*864e5)}catch(e){}})})();</script>"
    )


# ---------------------------------------------------------------- top bar (every page)


def topbar(rows: list[dict], config: dict, house: list[dict], root: str) -> str:
    """Thin highlighted bar above the header: the paid #1, or the house spot (labelled as ours) until #1 is claimed."""
    top = next((r for r in rows if not r["paused"]), None)
    if top:
        e, tag, who = top["entry"], "#1 on MCP Spotlight", "Sponsored"
    elif house:
        e, tag, who = house[0], "Featured MCP server", "From AI Anytime"
    else:
        return ""
    desc = plain_text(e["description"])
    desc = desc if len(desc) <= 90 else desc[:89].rstrip() + "…"
    return (
        f'<div class="topbar" role="note"><div class="wrap">'
        f'<span class="tb-tag">{tag}</span>'
        f'<a class="tb-name" href="{root}s/{e["slug"]}/">{esc(e["name"])}</a>'
        f'<span class="tb-desc">{esc(desc)}</span><span class="tb-who">{who}</span>'
        f'<a class="tb-claim" href="{root}spotlight/">Claim #1 for {money(price_for(rows, 1, config))} →</a>'
        f'</div></div>'
    )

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
.band{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:20px;margin:8px 0 26px}
.band-top{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap}
.band-top>a{font-size:.9rem;white-space:nowrap}
.band h2{margin:8px 0 2px;font-size:1.55rem;letter-spacing:-.01em}
.band h2 .amt{font-variant-numeric:tabular-nums}
.band .sub{margin:0;color:var(--mute);font-size:.92rem}
.claimbar{display:flex;gap:8px;margin:16px 0 4px;flex-wrap:wrap}
.claimbar input{font:inherit;color:var(--ink);background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:9px 12px;min-width:0}
.claimbar>input{flex:1 1 260px}
.claimbar .usd{display:flex;align-items:center;border:1px solid var(--line);border-radius:10px;background:var(--bg);padding-left:12px;flex:0 0 120px}
.claimbar .usd span{color:var(--mute)}
.claimbar .usd input{border:0;background:transparent;width:100%;padding-left:4px}
.claimbar .btn{white-space:nowrap}
.band #spot-where{margin:4px 0 12px}
.rows{list-style:none;margin:0;padding:0;display:grid;gap:6px}
.row{display:grid;grid-template-columns:40px 40px 1fr auto;gap:12px;align-items:center;padding:10px 12px;border-radius:12px;border:1px solid transparent}
.row+.row:not(.top){border-top-color:var(--line);border-radius:0}
.row.top{background:color-mix(in srgb,var(--accent) 6%,var(--card));border-color:color-mix(in srgb,var(--accent) 14%,var(--line))}
.row .rk{font-weight:700;font-variant-numeric:tabular-nums;color:var(--mute);font-size:1.05rem}
.row.top .rk{color:var(--accent)}
.row .av{width:40px;height:40px;border-radius:10px;display:grid;place-items:center;font-weight:700;font-size:1.05rem;padding:0}
.row.open .av{border:1px dashed var(--line);color:var(--mute);background:transparent}
.row .bd{min-width:0}
.row .nm{font-weight:600;color:var(--ink);text-decoration:none}
.row .bd p{margin:2px 0 0;color:var(--mute);font-size:.88rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.row .meta{display:flex;gap:8px;align-items:center;font-size:.8rem}
.row .meta a{color:var(--mute)}
.row .pr{font-weight:700;font-variant-numeric:tabular-nums;color:var(--ink);text-decoration:none}
.row.open .nm{color:var(--mute);font-weight:500}
.row.open .pr{color:var(--accent);font-weight:600}
.row.paused{opacity:.6}
.topbar{background:#5b3df5;color:#fff;font-size:.84rem}
.topbar .wrap{display:flex;gap:10px;align-items:center;padding-top:7px;padding-bottom:7px;white-space:nowrap;overflow:hidden}
.topbar a{color:#fff}
.tb-tag{font-weight:600;font-size:.72rem;letter-spacing:.02em;background:rgba(255,255,255,.18);border-radius:999px;padding:2px 9px}
.tb-name{font-weight:600;text-decoration:none}
.tb-name:hover{text-decoration:underline}
.tb-desc{opacity:.85;overflow:hidden;text-overflow:ellipsis;min-width:0}
.tb-who{opacity:.7;font-size:.74rem}
.tb-claim{margin-left:auto;font-weight:500;text-underline-offset:2px}
@media (max-width:700px){.tb-desc,.tb-who{display:none}}
@media (max-width:420px){.tb-tag{display:none}}
.floater{position:fixed;right:18px;bottom:18px;z-index:50;width:min(340px,calc(100vw - 36px));background:var(--card);border:1px solid var(--line);border-radius:14px;padding:12px 14px;box-shadow:0 10px 30px rgba(15,20,35,.12);opacity:0;transform:translateY(10px);transition:opacity .2s,transform .2s}
.floater.on{opacity:1;transform:none}
.floater .fx{position:absolute;top:6px;right:8px;border:0;background:none;color:var(--mute);font-size:1.15rem;line-height:1;cursor:pointer;padding:4px}
.fl-top{display:flex;gap:8px;align-items:center;margin-bottom:8px}
.fl-k{font-size:.74rem;color:var(--mute)}
.fl-main{display:flex;gap:10px;align-items:center;text-decoration:none;color:var(--ink)}
.fl-main .av{width:36px;height:36px;border-radius:9px;display:grid;place-items:center;font-weight:700;padding:0;flex:none}
.fl-main b{display:block;font-size:.95rem}
.fl-main small{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;color:var(--mute);font-size:.8rem;line-height:1.35}
.fl-claim{display:block;margin-top:8px;font-size:.82rem}
.floater .ours{font:500 .72rem/1.35 var(--sans);border-radius:999px;padding:2px 9px;background:var(--gray-bg);color:var(--gray-fg)}
@media (max-width:560px){.floater{right:10px;left:10px;bottom:10px;width:auto}}
@media print{.floater{display:none}}
.row.house{background:var(--card);border-color:var(--line)}
.row.house .rk{color:var(--mute);font-size:1.1rem;text-align:center}
.row .ours{font:500 .74rem/1.35 var(--sans);border-radius:999px;padding:3px 10px;background:var(--gray-bg);color:var(--gray-fg);white-space:nowrap}
@media (max-width:560px){.row{grid-template-columns:32px 1fr auto}.row .av{display:none}.claimbar .usd{flex:1 1 100px}}
tr.paused td{opacity:.6}
"""
