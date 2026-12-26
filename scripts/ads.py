"""Paid placements sold by request, and the /advertise/ page.

Companies ask for a spot with the form on /advertise/. The request goes to the Cloudflare Worker
(worker/src/ads.js), which stores it privately. Once a sponsor has paid, add them to
data/advertising.json under "placements":

  {"id": "acme-home", "slot": "home", "name": "Acme", "url": "https://acme.example",
   "text": "One line about the product.", "start": "2027-01-01", "until": "2027-01-31"}

slot is "home" or a category slug. A placement shows from start to until (inclusive, UTC), so it
drops off by itself at the first nightly build after it ends. Links go through the Worker's
/go/<id> so clicks can be reported to the sponsor.
"""

from __future__ import annotations

import html
import json
import re
from datetime import date
from pathlib import Path

CATEGORIES: dict[str, str] = {}
CONFIG_FILE = "data/advertising.json"


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def load(root: Path) -> dict:
    path = root / CONFIG_FILE
    config = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    config.setdefault("placements", [])
    config.setdefault("prices", {"home": 99, "category": 49})
    config.setdefault("home_slots", 5)
    config.setdefault("currency", "USD")
    return config


def validate(config: dict) -> list[str]:
    errors, seen = [], set()
    for i, p in enumerate(config.get("placements", [])):
        where = f"{CONFIG_FILE} placement {i + 1}"
        for key in ("id", "slot", "name", "url", "start", "until"):
            if not str(p.get(key, "")).strip():
                errors.append(f"{where}: missing {key}")
        if not re.fullmatch(r"[a-z0-9-]{1,80}", str(p.get("id", ""))):
            errors.append(f"{where}: id must be lowercase letters, digits and hyphens")
        if p.get("id") in seen:
            errors.append(f"{where}: duplicate id {p.get('id')}")
        seen.add(p.get("id"))
        if p.get("slot") != "home" and p.get("slot") not in CATEGORIES:
            errors.append(f"{where}: slot must be home or a category slug")
        if not str(p.get("url", "")).startswith(("https://", "http://")):
            errors.append(f"{where}: url must start with https://")
        for key in ("start", "until"):
            try:
                date.fromisoformat(str(p.get(key, "")))
            except ValueError:
                errors.append(f"{where}: {key} must be YYYY-MM-DD")
        if len(str(p.get("text", ""))) > 160:
            errors.append(f"{where}: text must be at most 160 characters")
    return errors


def active(config: dict, slot: str, today: date | None = None) -> list[dict]:
    today = today or date.today()
    out = []
    for p in config.get("placements", []):
        try:
            on = date.fromisoformat(p["start"]) <= today <= date.fromisoformat(p["until"])
        except (KeyError, ValueError):
            on = False
        if on and p.get("slot") == slot:
            out.append(p)
    return out


def taken(config: dict, today: date | None = None) -> dict[str, int]:
    counts: dict[str, int] = {}
    for slot in ["home", *CATEGORIES]:
        counts[slot] = len(active(config, slot, today))
    return counts


def link(config: dict, p: dict) -> str:
    worker = str(config.get("worker", "")).rstrip("/")
    return f"{worker}/go/{p['id']}" if worker else p["url"]


def domain(url: str) -> str:
    return re.sub(r"^https?://(www\.)?", "", url).split("/")[0]


def cards(config: dict, slot: str, root: str, title: str = "Sponsored") -> str:
    """The sponsored row for the home page (slot "home") or the top of a category page."""
    rows = active(config, slot)
    limit = config["home_slots"] if slot == "home" else 1
    rows = rows[:limit]
    if not rows:
        return ""
    items = "".join(
        f'<li class="ad"><a href="{esc(link(config, p))}" rel="sponsored noopener" target="_blank">'
        f'<b>{esc(p["name"])}</b><span class="ad-d">{esc(domain(p["url"]))}</span>'
        + (f'<span class="ad-t">{esc(p["text"])}</span>' if p.get("text") else "")
        + "</a></li>"
        for p in rows
    )
    return (
        f'<section class="ads" aria-label="{esc(title)}"><div class="ads-h"><span>{esc(title)}</span>'
        f'<a href="{root}advertise/">Advertise here</a></div><ul>{items}</ul></section>'
    )


def plug(root: str) -> str:
    """A quiet line shown where a sponsored row would be when none is booked."""
    return (f'<a class="ad-plug" href="{root}advertise/">'
            '<span class="ad-plug-tag">Sponsored spot available</span>'
            '<span class="ad-plug-main"><b>Feature your product here</b>'
            '<span>Reach developers choosing MCP servers and AI tools. Placements from $49/month.</span></span>'
            '<span class="ad-plug-cta">Advertise →</span></a>')


def api(config: dict) -> dict:
    return {"placements": [{"id": p["id"], "slot": p["slot"], "name": p["name"], "url": p["url"]} for p in config["placements"]]}


def page_body(config: dict, servers_count: int, remote_count: int, live_count: int) -> tuple[str, str]:
    prices, cur = config["prices"], config["currency"]
    left = taken(config)
    home_free = max(0, config["home_slots"] - left["home"])
    cat_rows = "".join(
        f'<tr><td><a href="../c/{esc(slug)}/">{esc(name)}</a></td><td>{"Booked" if left[slug] else "Open"}</td></tr>'
        for slug, name in CATEGORIES.items()
    )
    cat_options = "".join(f'<option value="{esc(slug)}">{esc(name)}</option>' for slug, name in CATEGORIES.items())
    worker = str(config.get("worker", "")).rstrip("/")
    contact = config.get("contact_email", "")
    contact_html = f', or email <a href="mailto:{esc(contact)}">{esc(contact)}</a>' if contact else ""
    pay = str(config.get("payment", "")).strip()
    pay_text = f"a {esc(pay)} invoice" if pay else "a payment link"
    pay_badge = ('<p class="paybadge"><span>Billed monthly with</span>'
                 '<img src="https://www.paypalobjects.com/paypal-ui/logos/svg/paypal-color.svg" alt="PayPal" width="96" height="26" loading="lazy" referrerpolicy="no-referrer"></p>'
                 if pay.lower() == "paypal" else "")
    traffic = config.get("traffic", "")
    traffic_html = f"<p>{esc(traffic)}</p>" if traffic else "<p>Monthly visitors, top countries and per-page numbers are available on request, measured with privacy-friendly analytics that leave out bots.</p>"
    body = f"""
<p class="crumbs"><a href="../">Directory</a> / Advertise</p>
<h1>Advertise on Awesome MCP Servers</h1>
<p class="lede">Put your product in front of developers who are choosing MCP servers and AI tools right now. Placements are open to any company, listed in the directory or not: MCP servers, hosting, APIs, model providers and developer tools.</p>

<div class="stats">
<div class="stat"><b>{servers_count:,}</b><span>servers listed</span></div>
<div class="stat"><b>{remote_count:,}</b><span>hosted endpoints checked nightly</span></div>
<div class="stat"><b>{live_count:,}</b><span>answered last night without credentials</span></div>
</div>

<section>
<h2>Audience</h2>
{traffic_html}
<p>The directory is maintained by <a href="https://www.youtube.com/@AIAnytime">AI Anytime</a>, an AI education channel on YouTube, and the list is also on GitHub.</p>
</section>

<section>
<h2>Placements</h2>
<table class="adtable">
<thead><tr><th>Placement</th><th>Where it shows</th><th>Price</th><th>Availability</th></tr></thead>
<tbody>
<tr><td><b>Home page</b></td><td>A sponsored row above the directory on the home page. {config["home_slots"]} spots.</td><td>${prices["home"]}/month</td><td>{home_free} of {config["home_slots"]} open</td></tr>
<tr><td><b>Category</b></td><td>The top of one category page, one sponsor per category.</td><td>${prices["category"]}/month</td><td>{sum(1 for s in CATEGORIES if not left[s])} of {len(CATEGORIES)} open</td></tr>
<tr><td><b>Home page + YouTube</b></td><td>A home page spot plus a mention on the AI Anytime YouTube channel.</td><td>On request</td><td>Ask</td></tr>
</tbody>
</table>
<p class="note">Prices are in {esc(cur)}, billed monthly{" through " + esc(pay) if pay else ""}, no long contract. Sponsored spots are marked "Sponsored" and never change a server's checks, status or its place in the directory. We review every request and may decline products that are not relevant to developers.</p>
{pay_badge}
<details class="adcats"><summary>Category availability</summary><table class="adtable"><tbody>{cat_rows}</tbody></table></details>
</section>

<section id="request">
<h2>Request a placement</h2>
<p>Tell us what you want to promote. We reply within two working days with available dates and {pay_text}{contact_html}.</p>
<form id="adform" class="adform" action="{esc(worker)}/ads/request" method="post">
<label>Company or product<input name="company" required maxlength="120" autocomplete="organization"></label>
<label>Website<input name="website" type="url" required maxlength="300" placeholder="https://"></label>
<label>Your name<input name="name" maxlength="120" autocomplete="name"></label>
<label>Work email<input name="email" type="email" required maxlength="200" autocomplete="email"></label>
<label>Placement<select name="slot" id="adslot" required>
<option value="home">Home page (${prices["home"]}/month)</option>
<option value="category">Category (${prices["category"]}/month)</option>
<option value="youtube">Home page + YouTube</option>
<option value="other">Something else</option>
</select></label>
<label id="adcat" hidden>Category<select name="category">{cat_options}</select></label>
<label>Budget or months<input name="budget" maxlength="60" placeholder="e.g. 3 months"></label>
<label class="wide">Anything else<textarea name="message" rows="4" maxlength="2000"></textarea></label>
<label class="hp" aria-hidden="true">Fax<input name="fax" tabindex="-1" autocomplete="off"></label>
<button type="submit">Send request</button>
{pay_badge.replace('class="paybadge"', 'class="paybadge inform"')}
<p id="admsg" class="note" role="status"></p>
</form>
<p class="note">We use your details only to reply to this request. They are not published.</p>
</section>
"""
    js = """
(function(){var f=document.getElementById('adform');if(!f)return;var s=document.getElementById('adslot'),c=document.getElementById('adcat'),m=document.getElementById('admsg');
function sync(){c.hidden=s.value!=='category'}s.addEventListener('change',sync);sync();
f.addEventListener('submit',function(e){e.preventDefault();var b=f.querySelector('button');b.disabled=true;m.textContent='Sending…';
var d={};new FormData(f).forEach(function(v,k){d[k]=v});
fetch(f.action,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(d)}).then(function(r){return r.json().then(function(j){return[r.ok,j]})})
.then(function(x){if(x[0]&&x[1].ok){f.reset();sync();m.textContent='Thanks, your request is in. We will reply by email within two working days.'}else{m.textContent='Could not send: '+(x[1].error||'please try again')}})
.catch(function(){m.textContent='Could not send. Please try again in a minute.'}).finally(function(){b.disabled=false})})})();
"""
    return body, js


def analytics(config: dict) -> str:
    token = str(config.get("analytics_token", "")).strip()
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        return ""
    return ('<script defer src="https://static.cloudflareinsights.com/beacon.min.js" '
            f'data-cf-beacon=\'{{"token": "{token}"}}\'></script>')


CSS = """
.ads{margin:6px 0 22px}
.ads-h{display:flex;justify-content:space-between;align-items:baseline;font-size:.78rem;color:var(--mute);margin:0 0 8px}
.ads-h a{color:var(--mute)}
.ads ul{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px}
.ad a{display:flex;flex-direction:column;gap:3px;height:100%;box-sizing:border-box;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px;color:var(--ink);text-decoration:none}
.ad a:hover{border-color:var(--accent)}
.ad-d{color:var(--mute);font-size:.8rem}
.ad-t{color:var(--mute);font-size:.88rem}
.ad-plug{display:flex;align-items:center;gap:14px 18px;flex-wrap:wrap;margin:6px 0 22px;padding:14px 18px;border:1.5px dashed var(--accent);border-radius:12px;background:color-mix(in srgb,var(--accent) 8%,var(--card));color:var(--ink);text-decoration:none}
.ad-plug:hover{border-style:solid;background:color-mix(in srgb,var(--accent) 13%,var(--card))}
.ad-plug-tag{font-size:.72rem;font-weight:600;color:var(--accent);border:1px solid var(--accent);border-radius:999px;padding:3px 9px;white-space:nowrap}
.ad-plug-main{display:flex;flex-direction:column;gap:2px;flex:1 1 260px;min-width:0}
.ad-plug-main b{font-size:1.02rem}
.ad-plug-main span{color:var(--mute);font-size:.88rem}
.ad-plug-cta{font-weight:600;font-size:.92rem;background:var(--accent);color:var(--bg);border-radius:8px;padding:8px 14px;white-space:nowrap}
.adtable{width:100%;border-collapse:collapse;font-size:.92rem;margin:6px 0 10px}
.adtable th,.adtable td{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line);vertical-align:top}
.adtable th{color:var(--mute);font-weight:500;font-size:.82rem}
.adcats{margin-top:8px}.adcats summary{cursor:pointer;color:var(--mute);font-size:.9rem}
.adform{display:grid;grid-template-columns:1fr 1fr;gap:12px 16px;max-width:720px;margin-top:12px}
.adform label{display:flex;flex-direction:column;gap:5px;font-size:.88rem;color:var(--mute)}
.adform .wide,.adform button,.adform .note{grid-column:1/-1}
.adform input,.adform select,.adform textarea{font:inherit;color:var(--ink);background:var(--card);border:1px solid var(--line);border-radius:8px;padding:9px 10px}
.adform input:focus,.adform select:focus,.adform textarea:focus{outline:2px solid var(--accent);outline-offset:1px}
.adform button{justify-self:start;font:inherit;font-weight:600;background:var(--accent);color:#fff;border:0;border-radius:8px;padding:10px 18px;cursor:pointer}
.adform button[disabled]{opacity:.6}
.paybadge{display:inline-flex;align-items:center;gap:10px;background:#fff;border:1px solid var(--line);border-radius:10px;padding:7px 12px;margin:4px 0 8px;font-size:.84rem;color:#4a4f5a}
.paybadge img{display:block;height:22px;width:auto}
.adform .paybadge.inform{grid-column:1/-1;justify-self:start;margin:0}
.adform .hp{position:absolute;left:-9999px;width:1px;height:1px;overflow:hidden}
@media (max-width:640px){.adform{grid-template-columns:1fr}.adtable th:nth-child(2),.adtable td:nth-child(2){display:none}}
"""
