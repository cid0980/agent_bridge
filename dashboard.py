"""
dashboard.py — the local web UI served by the bridge at http://127.0.0.1:8765/ui
================================================================================
A single self-contained HTML page (no external CDNs, so it works offline and
bundles into the exe as one module). The launcher opens it in the browser with
the token in the URL #fragment, which the browser keeps client-side and never
sends to the server. All data comes from the token-protected bridge endpoints.

Shows: connection status + URL/token with copy buttons; a live feed of what the
agent is doing; a searchable log browser over the SQLite recall store; and a
setup panel whose buttons OPEN the Windows security pages for the user (it never
turns any protection off). It also toggles the floating desktop indicator.
"""

HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>agent-bridge</title>
<style>
  :root{--bg:#0f1115;--card:#171a21;--line:#262b36;--fg:#e6e9ef;--mut:#9aa4b2;
        --accent:#4aa3ff;--ok:#39d98a;--bad:#ff6b6b;--warn:#ffcf5c;}
  *{box-sizing:border-box} body{margin:0;background:var(--bg);color:var(--fg);
    font:14px/1.5 system-ui,Segoe UI,Roboto,sans-serif}
  header{display:flex;align-items:center;gap:12px;padding:14px 20px;
    border-bottom:1px solid var(--line);position:sticky;top:0;background:var(--bg);z-index:5}
  h1{font-size:16px;margin:0;font-weight:600} .mut{color:var(--mut)}
  .dot{width:12px;height:12px;border-radius:50%;background:var(--mut);flex:none}
  .dot.on{background:var(--ok)} .dot.busy{background:var(--warn);animation:pulse 1s infinite}
  @keyframes pulse{0%,100%{opacity:1}50%{opacity:.3}}
  main{padding:20px;max-width:1000px;margin:0 auto;display:grid;gap:18px}
  .card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px}
  .card h2{font-size:13px;text-transform:uppercase;letter-spacing:.04em;color:var(--mut);margin:0 0 12px}
  .row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
  .kv{display:grid;grid-template-columns:120px 1fr auto;gap:8px;align-items:center;margin:6px 0}
  code,.val{font-family:ui-monospace,Consolas,monospace;word-break:break-all}
  button{background:#222733;color:var(--fg);border:1px solid var(--line);border-radius:8px;
    padding:7px 12px;cursor:pointer;font-size:13px} button:hover{border-color:var(--accent)}
  button.primary{background:var(--accent);color:#06101f;border-color:var(--accent);font-weight:600}
  input,select{background:#0f1319;color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:7px 10px;font-size:13px}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:top}
  th{color:var(--mut);font-weight:600;position:sticky;top:0;background:var(--card)}
  .scroll{max-height:320px;overflow:auto;border:1px solid var(--line);border-radius:8px}
  .pill{padding:1px 8px;border-radius:999px;font-size:12px;border:1px solid var(--line)}
  .pill.ok{color:var(--ok);border-color:#1f5d42} .pill.bad{color:var(--bad);border-color:#5d2626}
  .banner{background:#2a2410;border:1px solid #5a4a16;color:var(--warn);padding:10px 14px;border-radius:10px;display:none}
  .hide{display:none!important} .sp{flex:1}
  a{color:var(--accent)}
</style>
</head>
<body>
<header>
  <span id="dot" class="dot"></span>
  <h1>agent-bridge <span class="mut" id="ver"></span></h1>
  <span class="mut" id="plat"></span>
  <span class="sp"></span>
  <span class="mut" id="activity">idle</span>
</header>
<main>
  <div id="tokbar" class="card hide">
    <h2>Token</h2>
    <div class="row">
      <input id="tokin" placeholder="paste X-Bridge-Token" style="flex:1">
      <button class="primary" onclick="setTok()">Use token</button>
    </div>
    <p class="mut">The launcher normally fills this in for you. The token is the only lock on this bridge.</p>
  </div>

  <div id="needclick" class="banner"></div>

  <div class="card">
    <h2>Connection</h2>
    <div class="kv"><span class="mut">Status</span><span class="val" id="st">…</span><span></span></div>
    <div class="kv"><span class="mut">Public URL</span><span class="val" id="url">…</span>
      <button onclick="copy('url')">Copy</button></div>
    <div class="kv"><span class="mut">Token</span><span class="val" id="tok">…</span>
      <button onclick="copy('tok')">Copy</button></div>
    <div class="kv"><span class="mut">Local API</span><span class="val">http://127.0.0.1:8765</span><span></span></div>
    <div class="row"><button class="primary" onclick="copyAll()">Copy URL + token for the agent</button></div>
  </div>

  <div class="card">
    <h2>Live — what the agent is doing</h2>
    <div class="row"><label><input type="checkbox" id="auto" checked> auto-refresh (2s)</label><span class="sp"></span>
      <button onclick="loadFeed()">Refresh</button></div>
    <div class="scroll" style="margin-top:10px">
      <table><thead><tr><th>time</th><th>action</th><th>window</th><th>element</th><th>ok</th></tr></thead>
      <tbody id="feed"><tr><td colspan="5" class="mut">…</td></tr></tbody></table>
    </div>
  </div>

  <div class="card">
    <h2>Logs — history</h2>
    <div class="row">
      <input id="fw" placeholder="window contains…">
      <input id="fe" placeholder="element contains…">
      <select id="fa"><option value="">any action</option>
        <option>click</option><option>type</option><option>key</option>
        <option>scroll</option><option>ui_click</option><option>ui_settext</option></select>
      <button onclick="loadLogs()">Search</button>
      <button onclick="loadSummary()">Success rates</button>
    </div>
    <div class="scroll" style="margin-top:10px"><div id="logs" class="mut" style="padding:8px">search to see history</div></div>
  </div>

  <div id="setup" class="card hide">
    <h2>Setup (Windows) — you approve each one</h2>
    <p class="mut">These open Windows Settings pages or create a login task. The bridge never turns Defender, SmartScreen or UAC off for you.</p>
    <div class="kv"><span class="mut">Folder to allow</span><span class="val" id="folder">…</span><button onclick="copy('folder')">Copy</button></div>
    <div class="kv"><span class="mut">Running as admin</span><span class="val" id="admin">…</span><span></span></div>
    <div class="row" style="margin-top:8px">
      <button onclick="post('/setup/security',{})">Open security pages</button>
      <button onclick="post('/setup/autostart',{admin:true})">Start at login (admin)</button>
      <button onclick="post('/setup/autostart',{remove:true})">Remove autostart</button>
    </div>
    <div class="row" style="margin-top:12px">
      <label><input type="checkbox" id="ov" onchange="toggleOverlay()"> show floating "agent working" indicator</label>
    </div>
    <div id="setupmsg" class="mut" style="margin-top:8px"></div>
  </div>
</main>
<script>
let TOKEN = "";
function hdr(){return {"X-Bridge-Token":TOKEN,"Content-Type":"application/json"}}
async function api(path,opts){opts=opts||{};opts.headers=hdr();
  const r=await fetch(path,opts); if(r.status===401){showTokbar();throw new Error("401")}
  return r.json()}
async function post(path,body){try{const r=await api(path,{method:"POST",body:JSON.stringify(body)});
  setupMsg(JSON.stringify(r)); refreshSetup(); return r}catch(e){setupMsg("error: "+e)}}
function showTokbar(){document.getElementById("tokbar").classList.remove("hide")}
function setTok(){TOKEN=document.getElementById("tokin").value.trim();
  sessionStorage.setItem("tok",TOKEN);document.getElementById("tokbar").classList.add("hide");boot()}
function copy(id){const t=document.getElementById(id).textContent;navigator.clipboard.writeText(t)}
function copyAll(){const u=document.getElementById("url").textContent,t=document.getElementById("tok").textContent;
  navigator.clipboard.writeText("BRIDGE URL: "+u+"\nBRIDGE TOKEN: "+t+"\nHeader: X-Bridge-Token: "+t)}
function setupMsg(m){document.getElementById("setupmsg").textContent=m}

async function boot(){
  try{
    const s=await api("/status");
    document.getElementById("ver").textContent="v"+(s.version||"");
    document.getElementById("plat").textContent=s.platform||"";
    document.getElementById("st").textContent="running · uptime "+s.uptime_s+"s";
    document.getElementById("url").textContent=s.tunnel_url||"(no tunnel — local only)";
    document.getElementById("tok").textContent=TOKEN;
    document.getElementById("dot").classList.add("on");
    if((s.platform||"")==="windows"){
      document.getElementById("setup").classList.remove("hide");
      if("admin" in s) document.getElementById("admin").textContent=s.admin?"yes":"no (per-action UAC may appear)";
      refreshSetup();
    }
    loadFeed();
  }catch(e){ if((""+e).indexOf("401")<0) setTimeout(boot,1500) }
}
async function refreshSetup(){
  try{const o=await api("/setup/overlay"); document.getElementById("ov").checked=!!o.enabled;}catch(e){}
  try{const el=await api("/ui-folder").catch(()=>null);}catch(e){}
}
async function toggleOverlay(){const on=document.getElementById("ov").checked;
  await post("/setup/overlay",{enabled:on})}

async function tickActivity(){
  try{const a=await api("/activity");
    const d=document.getElementById("dot"), lab=document.getElementById("activity");
    if(a.active){d.classList.add("busy");lab.textContent="working: "+(a.last_action||"")+(a.last_target?(" · "+a.last_target):"");}
    else{d.classList.remove("busy");lab.textContent="idle";}
  }catch(e){}
}
async function loadFeed(){
  try{const r=await api("/mem/query?limit=25");
    const b=document.getElementById("feed");b.innerHTML="";
    if(!r.interactions.length){b.innerHTML='<tr><td colspan=5 class=mut>no actions yet</td></tr>';return}
    for(const x of r.interactions){const tr=document.createElement("tr");
      const ok=x.succeeded===1?'<span class="pill ok">ok</span>':(x.succeeded===0?'<span class="pill bad">no</span>':'');
      tr.innerHTML=`<td class=mut>${(x.ts||"").slice(11)}</td><td>${esc(x.action)}</td>
        <td>${esc(x.window||"")}</td><td>${esc(x.element||(x.coords||""))}</td><td>${ok}</td>`;
      b.appendChild(tr)}
  }catch(e){}
}
async function loadLogs(){
  const q=new URLSearchParams();const w=fw.value,e=fe.value,a=fa.value;
  if(w)q.set("window",w);if(e)q.set("element",e);if(a)q.set("action",a);q.set("limit","200");
  const r=await api("/mem/query?"+q.toString());
  const rows=r.interactions.map(x=>`<tr><td class=mut>${esc(x.ts||"")}</td><td>${esc(x.action)}</td>
    <td>${esc(x.window||"")}</td><td>${esc(x.element||"")}</td><td>${esc(x.coords||"")}</td>
    <td>${x.succeeded===1?"ok":(x.succeeded===0?"no":"")}</td></tr>`).join("");
  document.getElementById("logs").innerHTML=`<table><thead><tr><th>time</th><th>action</th><th>window</th>
    <th>element</th><th>coords</th><th>ok</th></tr></thead><tbody>${rows||'<tr><td class=mut colspan=6>nothing found</td></tr>'}</tbody></table>`;
}
async function loadSummary(){
  const w=fw.value;const r=await api("/mem/summary?"+(w?("window="+encodeURIComponent(w)):""));
  const rows=r.summary.map(x=>`<tr><td>${esc(x.window||"")}</td><td>${esc(x.element||"")}</td>
    <td>${esc(x.control_type||"")}</td><td>${x.attempts}</td><td>${x.times_found}</td>
    <td>${x.times_succeeded}</td><td>${Math.round(x.success_rate*100)}%</td></tr>`).join("");
  document.getElementById("logs").innerHTML=`<table><thead><tr><th>window</th><th>element</th><th>type</th>
    <th>tries</th><th>found</th><th>ok</th><th>rate</th></tr></thead><tbody>${rows||'<tr><td class=mut colspan=7>no data</td></tr>'}</tbody></table>`;
}
function esc(s){return (""+s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))}

// token from URL #fragment (launcher provides it) or sessionStorage
(function(){
  const h=new URLSearchParams(location.hash.slice(1));
  TOKEN=h.get("token")||sessionStorage.getItem("tok")||"";
  if(location.hash) history.replaceState(null,"",location.pathname);
  if(TOKEN){sessionStorage.setItem("tok",TOKEN);boot();}else{showTokbar();}
  setInterval(()=>{tickActivity(); if(document.getElementById("auto").checked) loadFeed();},2000);
})();
</script>
</body>
</html>
"""
