"""The context budget calculator: how many tokens a set of MCP servers adds to every prompt.

Every number comes from the nightly check. A server's total is `tool_tokens` from status.json
(its tools/list answer, about four characters per token). The per-tool split comes from the saved
tool definitions in data/tools/, scaled so the parts add up to the same total the server page shows.
"""

import html
import json
from pathlib import Path


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def fmt(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def tool_split(total: int, detail: dict | None) -> list[list]:
    """[[tool name, tokens], ...] heaviest first, summing to `total` (or [] when no definitions are saved)."""
    tools = (detail or {}).get("tools") or []
    sizes = [(t.get("name", "?"), len(json.dumps({k: t.get(k) for k in ("name", "description", "inputSchema")}, separators=(",", ":")))) for t in tools]
    whole = sum(size for _, size in sizes)
    if not whole:
        return []
    split = [[name, max(1, round(total * size / whole))] for name, size in sizes]
    split[0][1] += total - sum(tokens for _, tokens in split)  # keep the sum exact after rounding
    return sorted(split, key=lambda t: -t[1])


def data(servers: list[dict], tools_dir: Path, generated: str) -> dict:
    rows = []
    for e in servers:
        s = e["status"]
        row = {"slug": e["slug"], "name": e["name"], "category": e["category"], "status": s["status"], "transport": e["transport"]}
        if "tool_tokens" in s:
            path = tools_dir / f"{e['slug']}.json"
            detail = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
            row |= {"tokens": s["tool_tokens"], "tools": s.get("tools", 0), "split": tool_split(s["tool_tokens"], detail)}
            if not row["split"] and s.get("tool_names"):  # names only: share the total out evenly
                each = s["tool_tokens"] // len(s["tool_names"])
                row["split"] = [[n, each] for n in s["tool_names"]]
        rows.append(row)
    return {"generated": generated, "servers": rows}


def summary(servers: list[dict]) -> dict:
    measured = sorted((e for e in servers if "tool_tokens" in e["status"]), key=lambda e: -e["status"]["tool_tokens"])
    tokens = sorted(e["status"]["tool_tokens"] for e in measured)
    return {
        "measured": measured,
        "median": tokens[len(tokens) // 2] if tokens else 0,
        "mean": round(sum(tokens) / len(tokens)) if tokens else 0,
        "over_10k": sum(t > 10_000 for t in tokens),
    }


def body(servers: list[dict], generated: str) -> str:
    st = summary(servers)
    heavy = "".join(
        f'<tr><td><a href="../s/{e["slug"]}/">{esc(e["name"])}</a></td><td>{e["status"].get("tools", 0)}</td>'
        f'<td><b>{fmt(e["status"]["tool_tokens"])}</b></td><td><a href="?s={e["slug"]}">Try it</a></td></tr>'
        for e in st["measured"][:12]
    )
    light = [e for e in reversed(st["measured"]) if e["status"].get("tools", 0) >= 3][:8]
    light_chips = "".join(f'<li><a href="?s={e["slug"]}">{esc(e["name"])} <span>{fmt(e["status"]["tool_tokens"])}</span></a></li>' for e in light)
    return f"""
<style>{CSS}</style>
<div class="hero">
<h1>How much context do your <em>MCP servers</em> eat?</h1>
<p class="lede">Every MCP server you connect sends its tool definitions with every prompt, before you type a word. Pick the servers you use and see what they cost, which tools are the heaviest, and which tool names clash.</p>
<div class="stats">
<div class="stat"><b>{len(st["measured"])}</b><span>servers measured last night</span></div>
<div class="stat"><b>{fmt(st["median"])}</b><span>tokens for the median server</span></div>
<div class="stat"><b>{fmt(st["mean"])}</b><span>tokens on average</span></div>
<div class="stat"><b>{st["over_10k"]}</b><span>servers over 10k tokens</span></div>
</div>
</div>

<div id="calc" class="calc" hidden>
<div class="pick">
<input id="q" type="search" placeholder="Add a server: search by name, e.g. GitHub, Notion, search…" autocomplete="off" aria-label="Add a server">
<ul id="suggest" class="suggest" hidden></ul>
<label class="win">Context window
<select id="win"><option value="128000">128k</option><option value="200000" selected>200k</option><option value="400000">400k</option><option value="1000000">1M</option></select></label>
</div>

<div class="total" aria-live="polite">
<div class="nums"><b id="tot">0</b> <span>tokens of tool definitions</span> <span class="share" id="pct"></span></div>
<div class="bar" id="bar" role="img" aria-label="Share of the context window"></div>
<p class="note" id="left"></p>
</div>

<div id="warn"></div>
<ul id="rows" class="rows"></ul>
<p id="empty" class="note">Nothing picked yet. Search above, or start from a heavy server in the table below.</p>
<p class="actions"><button class="copy" id="share" type="button">Copy link to this setup</button> <button class="copy" id="clear" type="button">Clear</button></p>
</div>
<noscript><p class="note">The calculator needs JavaScript. The table below works without it.</p></noscript>

<section>
<h2>The heaviest servers</h2>
<p class="note">Measured from each server's <code>tools/list</code> answer last night, about four characters per token.</p>
<div class="scroll"><table><thead><tr><th>Server</th><th>Tools</th><th>Tokens</th><th></th></tr></thead><tbody>{heavy}</tbody></table></div>
</section>
<section>
<h2>Light servers with real tool sets</h2>
<ul class="chips">{light_chips}</ul>
</section>
<section class="faq">
<h2>How this is counted</h2>
<details><summary>Where do the numbers come from?</summary><p>Each night we connect to every hosted server and ask for its tools without credentials. The size of the tool names, descriptions and input schemas it returns, divided by four, is the estimate. Your client's tokenizer and its own wrapping will move the real number a little either way.</p></details>
<details><summary>Why are some servers not measured?</summary><p>Servers that ask for a login before listing tools, and local servers that run on your machine, cannot be measured from outside. You can still add them and type in your own estimate.</p></details>
<details><summary>Does turning a tool off really save tokens?</summary><p>Yes, if your client lets you disable individual tools (Claude Code, Cursor and VS Code all do). A disabled tool's definition is not sent to the model.</p></details>
<details><summary>Why do clashing tool names matter?</summary><p>When two servers both offer a tool called <code>search</code>, the model has to tell them apart from the descriptions alone, and some clients rename or drop one. Rename, disable, or pick one server.</p></details>
</section>
<p class="note">Data as of {esc(generated.replace("T", " ").replace("Z", " UTC"))}.</p>
"""


CSS = """
.calc{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin:10px 0 0}
.pick{display:flex;gap:10px;flex-wrap:wrap;position:relative}
.pick input{flex:1 1 280px;min-width:0;font:inherit;color:var(--ink);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:9px 11px}
.pick input:focus,.win select:focus{outline:2px solid var(--accent);outline-offset:1px}
.win{display:flex;align-items:center;gap:8px;color:var(--mute);font-size:.9rem}
.win select{font:inherit;color:var(--ink);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:8px 10px}
.suggest{position:absolute;top:44px;left:0;right:0;z-index:3;list-style:none;margin:0;padding:4px;background:var(--card);border:1px solid var(--line);border-radius:10px;max-height:320px;overflow-y:auto;box-shadow:0 8px 24px rgba(0,0,0,.12)}
.suggest li{display:flex;gap:10px;justify-content:space-between;padding:8px 10px;border-radius:6px;cursor:pointer}
.suggest li span{color:var(--mute);font-size:.85rem;white-space:nowrap}
.suggest li.on,.suggest li:hover{background:var(--accent-soft)}
.total{margin:18px 0 6px}
.nums b{font-size:2.2rem;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.nums span{color:var(--mute)}
.nums .share{color:var(--ink);font-weight:600;margin-left:6px}
.bar{display:flex;height:14px;border-radius:999px;overflow:hidden;background:var(--code);margin-top:8px}
.bar i{display:block;height:100%;min-width:2px;border-right:1px solid var(--card)}
.bar i.over{background:var(--down)!important}
.rows{list-style:none;padding:0;margin:14px 0 0;display:grid;gap:8px}
.row{border:1px solid var(--line);border-radius:10px;padding:10px 12px;background:var(--bg)}
.row .head{display:flex;flex-wrap:wrap;gap:6px 12px;align-items:center}
.row .head a{font-weight:600;color:var(--ink)}
.row .sw{width:10px;height:10px;border-radius:3px;display:inline-block}
.row .t{margin-left:auto;font-variant-numeric:tabular-nums;font-weight:600}
.row .t small{color:var(--mute);font-weight:400}
.row button.x{font:inherit;cursor:pointer;background:none;border:0;color:var(--mute);padding:0 4px;font-size:1.1rem}
.row button.x:hover{color:var(--down)}
.row details{margin-top:6px;font-size:.9rem}
.row summary{cursor:pointer;color:var(--mute)}
.row input.est{width:110px;font:inherit;color:var(--ink);background:var(--card);border:1px solid var(--line);border-radius:6px;padding:4px 8px}
.tl{list-style:none;padding:0;margin:8px 0 0;columns:260px}
.tl li{break-inside:avoid;display:flex;gap:8px;align-items:center;padding:2px 0}
.tl label{display:flex;gap:6px;align-items:center;min-width:0;flex:1;cursor:pointer}
.tl code{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tl .n{color:var(--mute);font-variant-numeric:tabular-nums;font-size:.85rem}
.tl li.off code{text-decoration:line-through;opacity:.6}
.clash{border:1px solid var(--down);color:var(--ink);border-radius:10px;padding:10px 12px;margin-top:10px;font-size:.92rem}
.clash b{color:var(--down)}
.actions{margin:14px 0 0;display:flex;gap:8px;flex-wrap:wrap}
.actions .copy{padding:7px 14px}
"""


JS = r"""
(()=>{
const calc=document.getElementById('calc');calc.hidden=false;
const COLORS=['#5b3df5','#1a7f37','#d97706','#0891b2','#c026d3','#65a30d','#dc2626','#2563eb','#9333ea','#0d9488'];
const $=id=>document.getElementById(id);
const fmt=n=>n>=1000?(n/1000).toFixed(n>=10000?0:1)+'k':String(n);
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let all=[],by={},picked=[],off={},est={};
function readURL(){const p=new URLSearchParams(location.search);
  picked=(p.get('s')||'').split(',').filter(s=>by[s]);
  (p.get('x')||'').split(',').filter(Boolean).forEach(k=>{const i=k.indexOf('.');if(i>0)(off[k.slice(0,i)]=off[k.slice(0,i)]||new Set()).add(k.slice(i+1))});
  (p.get('e')||'').split(',').filter(Boolean).forEach(k=>{const [s,n]=k.split(':');if(by[s]&&+n>0)est[s]=+n});
  if(p.get('w'))$('win').value=p.get('w');}
function writeURL(){const p=new URLSearchParams();
  if(picked.length)p.set('s',picked.join(','));
  const x=[];picked.forEach(s=>(off[s]||[]).forEach(t=>x.push(s+'.'+t)));if(x.length)p.set('x',x.join(','));
  const e=picked.filter(s=>est[s]).map(s=>s+':'+est[s]);if(e.length)p.set('e',e.join(','));
  if($('win').value!=='200000')p.set('w',$('win').value);
  history.replaceState(null,'',p.toString()?'?'+p:location.pathname);}
function cost(s){const r=by[s];if(r.tokens==null)return est[s]||0;
  if(!off[s]||!off[s].size)return r.tokens;return r.split.reduce((a,[n,t])=>a+(off[s].has(n)?0:t),0);}
function render(){
  const win=+$('win').value,total=picked.reduce((a,s)=>a+cost(s),0);
  $('tot').textContent=total.toLocaleString();
  const pct=total/win*100;$('pct').textContent=picked.length?(pct<0.1&&total?'<0.1':pct.toFixed(pct<10?1:0))+'% of '+fmt(win):'';
  $('left').textContent=picked.length?(total>win?'More than the whole window. The model would have no room left for your conversation.':fmt(win-total)+' tokens left for your conversation, files and answers, before any system prompt.'):'';
  $('bar').innerHTML=picked.map((s,i)=>{const w=Math.min(100,cost(s)/win*100);return w>0?`<i style="width:${w}%;background:${COLORS[i%COLORS.length]}" title="${esc(by[s].name)}: ${cost(s).toLocaleString()}"></i>`:''}).join('');
  $('empty').hidden=picked.length>0;
  $('rows').innerHTML=picked.map((s,i)=>{const r=by[s],c=cost(s);
    const head=`<div class="head"><span class="sw" style="background:${COLORS[i%COLORS.length]}"></span><a href="../s/${s}/">${esc(r.name)}</a><span class="pill ${r.status}">${r.status==='unprobed'&&r.transport==='stdio'?'Local':r.status==='auth'?'Needs auth':r.status==='live'?'Live':r.status==='down'?'Down':'Not checked'}</span><span class="t">${c.toLocaleString()} <small>tokens</small></span><button class="x" data-rm="${s}" aria-label="Remove ${esc(r.name)}">×</button></div>`;
    if(r.tokens==null)return `<li class="row">${head}<details open><summary>Not measured</summary><p class="note">${r.status==='auth'?'It asks for a login before it lists tools.':'It runs locally or was not reachable, so its tools could not be listed.'} Your estimate: <input class="est" type="number" min="0" step="100" data-est="${s}" value="${est[s]||''}" placeholder="tokens"></p></details></li>`;
    const o=off[s]||new Set(),on=r.split.length-o.size;
    const tools=r.split.map(([n,t])=>`<li class="${o.has(n)?'off':''}"><label><input type="checkbox" data-s="${s}" data-t="${esc(n)}" ${o.has(n)?'':'checked'}><code>${esc(n)}</code></label><span class="n">${fmt(t)}</span></li>`).join('');
    return `<li class="row">${head}<details><summary>${on} of ${r.split.length||r.tools} tools on${o.size?' · '+(r.tokens-c).toLocaleString()+' tokens saved':''}. Heaviest first; untick the ones you don't need.</summary><ul class="tl">${tools}</ul></details></li>`}).join('');
  const seen={};picked.forEach(s=>{const r=by[s];(r.split||[]).forEach(([n])=>{if(off[s]&&off[s].has(n))return;(seen[n]=seen[n]||[]).push(r.name)})});
  const clashes=Object.entries(seen).filter(([,v])=>v.length>1);
  $('warn').innerHTML=clashes.length?`<div class="clash"><b>${clashes.length} tool name${clashes.length>1?'s clash':' clashes'}.</b> ${clashes.slice(0,8).map(([n,v])=>`<code>${esc(n)}</code> (${v.map(esc).join(', ')})`).join(' · ')}${clashes.length>8?' · …':''}</div>`:'';
  writeURL();}
const openRows=()=>[...document.querySelectorAll('#rows details[open]')].map(d=>d.closest('.row').querySelector('[data-rm]').dataset.rm);
function rerender(){const keep=openRows();render();document.querySelectorAll('#rows .row').forEach(li=>{if(keep.includes(li.querySelector('[data-rm]').dataset.rm))li.querySelector('details').open=true})}
function add(s){if(!picked.includes(s))picked.push(s);$('q').value='';$('suggest').hidden=true;render();}
let hits=[],at=0;
function suggest(){const q=$('q').value.trim().toLowerCase();if(!q){$('suggest').hidden=true;return}
  hits=all.filter(r=>!picked.includes(r.slug)&&(r.name.toLowerCase().includes(q)||r.slug.includes(q))).sort((a,b)=>(a.name.toLowerCase().startsWith(q)?0:1)-(b.name.toLowerCase().startsWith(q)?0:1)||(a.tokens==null)-(b.tokens==null)).slice(0,12);at=0;
  $('suggest').innerHTML=hits.length?hits.map((r,i)=>`<li data-add="${r.slug}" class="${i===0?'on':''}">${esc(r.name)}<span>${r.tokens!=null?fmt(r.tokens)+' tokens · '+r.tools+' tools':'not measured'}</span></li>`).join(''):'<li><span>No server by that name in the directory.</span></li>';
  $('suggest').hidden=false;}
$('q').addEventListener('input',suggest);
$('q').addEventListener('keydown',e=>{const li=[...$('suggest').querySelectorAll('li[data-add]')];if(!li.length)return;
  if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();li[at].classList.remove('on');at=(at+(e.key==='ArrowDown'?1:li.length-1))%li.length;li[at].classList.add('on');li[at].scrollIntoView({block:'nearest'})}
  else if(e.key==='Enter'){e.preventDefault();add(li[at].dataset.add)}else if(e.key==='Escape')$('suggest').hidden=true;});
document.addEventListener('click',e=>{const a=e.target.closest('[data-add]');if(a)return add(a.dataset.add);
  const r=e.target.closest('[data-rm]');if(r){picked=picked.filter(s=>s!==r.dataset.rm);delete off[r.dataset.rm];delete est[r.dataset.rm];return render()}
  if(!e.target.closest('.pick'))$('suggest').hidden=true;});
document.addEventListener('change',e=>{const c=e.target.closest('input[data-t]');if(c){const s=c.dataset.s;(off[s]=off[s]||new Set())[c.checked?'delete':'add'](c.dataset.t);return rerender()}
  const n=e.target.closest('input[data-est]');if(n){est[n.dataset.est]=Math.max(0,Math.round(+n.value||0));rerender()}});
$('win').addEventListener('change',render);
$('clear').addEventListener('click',()=>{picked=[];off={};est={};render()});
$('share').addEventListener('click',e=>{navigator.clipboard.writeText(location.href).then(()=>{const b=e.target,t=b.textContent;b.textContent='Link copied';setTimeout(()=>b.textContent=t,1400)})});
document.querySelectorAll('a[href^="?s="]').forEach(a=>a.addEventListener('click',e=>{e.preventDefault();add(new URLSearchParams(a.getAttribute('href').slice(1)).get('s'));calc.scrollIntoView({behavior:'smooth'})}));
fetch('../api/budget.json').then(r=>r.json()).then(d=>{all=d.servers;all.forEach(r=>by[r.slug]=r);readURL();render();
  if(!picked.length)$('q').focus({preventScroll:true});}).catch(()=>{$('empty').textContent='Could not load the measurements. Reload to try again.'});
})();
"""
