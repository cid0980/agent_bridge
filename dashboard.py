"""
dashboard.py — the local web UI served by the bridge at http://127.0.0.1:8765/ui
================================================================================
A single self-contained HTML page (no external CDNs, so it works offline and
bundles into the exe as one module). The launcher opens it in the browser with
the token in the URL #fragment, which the browser keeps client-side and never
sends to the server. All data comes from the token-protected bridge endpoints;
every poll carries `X-Bridge-Client: dashboard` so it stays out of the audit log.

Shows: what the agent is doing RIGHT NOW (live companion + the last screenshot
it took), an activity timeline, the on-disk audit log with search, server
errors with tracebacks, connection details (URL change warning), the recall
store, and a setup panel whose buttons OPEN the Windows security pages for the
user (it never turns any protection off).
"""

HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Agent Bridge · Desktop</title><link rel="icon" href="data:image/webp;base64,@@portrait@@">
<style>
  :root{--bg:#0d1017;--card:#151a24;--card2:#1a2030;--line:#252c3b;--fg:#e8ebf3;--mut:#8f9ab0;
        --accent:#7d8bff;--ok:#34d399;--bad:#f87171;--warn:#fbbf24;
        --k-command:#34d399;--k-screenshot:#60a5fa;--k-click:#f59e0b;--k-type:#a78bfa;
        --k-keys:#a78bfa;--k-files:#2dd4bf;--k-window:#94a3b8;--k-browser:#fb923c;
        --k-clipboard:#94a3b8;--k-other:#94a3b8}
  *{box-sizing:border-box} html,body{margin:0;background:var(--bg);color:var(--fg);
    font:14px/1.5 system-ui,"Segoe UI",Roboto,sans-serif}
  header{display:flex;align-items:center;gap:14px;padding:12px 22px;border-bottom:1px solid var(--line);
    position:sticky;top:0;background:rgba(13,16,23,.92);backdrop-filter:blur(8px);z-index:10}
  .brand{display:flex;align-items:center;gap:10px;font-weight:650;font-size:15px}
  .logo{width:28px;height:28px;border-radius:8px;background:linear-gradient(135deg,#7d8bff,#ff86b0);
    display:grid;place-items:center;font-size:15px;color:#0d1017;font-weight:800}
  .mut{color:var(--mut)} .sp{flex:1} .hide{display:none!important}
  .pill{display:inline-flex;align-items:center;gap:6px;padding:3px 10px;border-radius:999px;font-size:12px;
    border:1px solid var(--line);background:var(--card)}
  .dot{width:8px;height:8px;border-radius:50%;background:var(--mut)}
  .live .dot{background:var(--ok)} .busy .dot{background:var(--warn);animation:pulse 1s infinite}
  .down .dot{background:var(--bad)}
  @keyframes pulse{0%,100%{opacity:1}50%{opacity:.25}}
  main{max-width:1280px;margin:0 auto;padding:20px;display:grid;gap:18px;
    grid-template-columns:minmax(0,1.65fr) minmax(320px,1fr)}
  @media (max-width:980px){main{grid-template-columns:1fr}}
  .col{display:grid;gap:18px;align-content:start}
  .card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px}
  .card h2{font-size:12px;text-transform:uppercase;letter-spacing:.08em;color:var(--mut);margin:0 0 12px;
    display:flex;align-items:center;gap:8px}
  .card h2 .sp{flex:1}
  .banner{border-radius:12px;padding:10px 14px;font-size:13px;grid-column:1/-1}
  .banner.warn{background:#2a2310;border:1px solid #5b4a14;color:#fde68a}
  .banner.bad{background:#2b1418;border:1px solid #5d2630;color:#fecaca}
  button{background:var(--card2);color:var(--fg);border:1px solid var(--line);border-radius:9px;
    padding:6px 12px;cursor:pointer;font:inherit;font-size:13px} button:hover{border-color:var(--accent)}
  button.primary{background:var(--accent);border-color:var(--accent);color:#0b0e1a;font-weight:650}
  button.small{padding:3px 9px;font-size:12px}
  input,select{background:#0f131c;color:var(--fg);border:1px solid var(--line);border-radius:9px;
    padding:6px 10px;font:inherit;font-size:13px}
  code,.mono{font-family:ui-monospace,Consolas,"Cascadia Mono",monospace;font-size:12.5px}
  /* now */
  .now{display:grid;grid-template-columns:150px 1fr;gap:18px;align-items:center}
  @media (max-width:600px){.now{grid-template-columns:1fr}}
  .avatar{width:150px;height:150px;border-radius:18px;background:radial-gradient(circle at 50% 35%,#252e48,#161b29);
    display:grid;place-items:center;border:1px solid var(--line)}
  .avatar svg{width:128px;height:128px}
  .avatar .closed,.avatar .x{display:none}
  .avatar.idle .open{display:none} .avatar.idle .closed{display:inline}
  .avatar.error .open{display:none} .avatar.error .x{display:inline}
  .avatar.working svg{animation:bob .5s ease-in-out infinite alternate}
  @keyframes bob{from{transform:translateY(0)}to{transform:translateY(-3px)}}
  .state{font-size:20px;font-weight:650;margin:2px 0 4px}
  .statetext{font-size:14px;color:#cdd3e1;word-break:break-word}
  .kindtag{display:inline-block;font-size:11px;font-weight:700;letter-spacing:.06em;text-transform:uppercase}
  .shotwrap{margin-top:14px;border-radius:12px;border:1px solid var(--line);overflow:hidden;background:#0a0d14;
    display:grid;place-items:center;min-height:120px;position:relative}
  .shotwrap img{max-width:100%;display:block}
  .shotwrap .cap{position:absolute;left:8px;bottom:8px;font-size:11px;background:rgba(0,0,0,.6);
    padding:2px 8px;border-radius:999px;color:#cbd5e1}
  /* timeline */
  .tl{max-height:420px;overflow:auto;margin:0;padding:0;list-style:none}
  .tl li{display:grid;grid-template-columns:62px 10px 1fr auto;gap:10px;align-items:start;padding:8px 2px;
    border-bottom:1px solid var(--line)}
  .tl li:last-child{border-bottom:0}
  .tl .t{color:var(--mut);font-size:12px;font-variant-numeric:tabular-nums;padding-top:1px}
  .tl .k{width:10px;height:10px;border-radius:50%;margin-top:6px}
  .tl .x{word-break:break-word}
  .badge{font-size:11px;padding:1px 7px;border-radius:999px;border:1px solid var(--line);white-space:nowrap}
  .badge.ok{color:var(--ok);border-color:#1d4d3a} .badge.bad{color:var(--bad);border-color:#5d2630}
  .badge.run{color:var(--warn);border-color:#5b4a14}
  .chips{display:flex;gap:6px;flex-wrap:wrap}
  .chip{font-size:12px;padding:2px 10px;border-radius:999px;border:1px solid var(--line);cursor:pointer;
    color:var(--mut);background:transparent}
  .chip.on{color:var(--fg);border-color:var(--accent);background:#1d2340}
  /* audit */
  .log{max-height:340px;overflow:auto;background:#0a0d14;border:1px solid var(--line);border-radius:10px;
    padding:8px 10px;white-space:pre-wrap;word-break:break-all}
  .log .req{color:#c7d2fe} .log .res{color:var(--mut)} .log .err{color:#fca5a5} .log .get{color:#9ca3af}
  .row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
  .kv{display:grid;grid-template-columns:110px 1fr auto;gap:8px;align-items:center;padding:6px 0;
    border-bottom:1px solid var(--line)} .kv:last-of-type{border-bottom:0}
  .val{font-family:ui-monospace,Consolas,monospace;font-size:12.5px;word-break:break-all}
  details{border:1px solid var(--line);border-radius:10px;padding:8px 10px;margin-bottom:8px;background:#11151f}
  details summary{cursor:pointer;font-size:13px}
  details pre{white-space:pre-wrap;word-break:break-all;font-size:12px;color:#fca5a5;margin:8px 0 0}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
  th{color:var(--mut);font-weight:600;position:sticky;top:0;background:var(--card)}
  .scroll{max-height:300px;overflow:auto;border:1px solid var(--line);border-radius:10px}
  .full{grid-column:1/-1}
  .toast{position:fixed;bottom:18px;left:50%;transform:translateX(-50%);background:#20263a;border:1px solid var(--line);
    padding:8px 14px;border-radius:10px;font-size:13px;opacity:0;transition:opacity .2s;pointer-events:none}
  .toast.on{opacity:1}
  [hidden]{display:none!important}
  :root{--bg:#faf7f3;--card:#fff;--card2:#f2f6fb;--line:#e6e5e7;--fg:#26344a;--mut:#59697b;--accent:#345f87;--ok:#177451;--warn:#a35a15;--bad:#a63854;--hero:linear-gradient(120deg,#e3f0fa,#fae5e9);--rose:#fbe3ea;--berry:#923454}
  :root.dark{--bg:#151923;--card:#202735;--card2:#293649;--line:#394559;--fg:#f5f2ee;--mut:#bdc8d7;--accent:#9ecbf5;--ok:#6edfb7;--warn:#ffd793;--bad:#ff9bb6;--hero:linear-gradient(120deg,#2a4359,#48344a);--rose:#503340;--berry:#ffbaca}
  header{position:static;background:var(--card);padding:15px max(18px,calc((100% - 1150px)/2));flex-wrap:wrap}
  .brand{font-size:19px;letter-spacing:-.4px}.logo{width:43px;height:43px;border-radius:14px}.brand span{font:12px system-ui}
  nav{position:sticky;top:0;z-index:8;display:flex;gap:6px;justify-content:center;background:var(--bg);padding:13px 4px;border-bottom:1px solid var(--line)}
  nav button{padding:9px clamp(8px,3.5vw,46px);background:transparent;border:0;font-weight:600;color:var(--mut)}nav .here{background:var(--card);color:var(--accent);box-shadow:0 1px 6px #192f5516}
  main{max-width:1190px;grid-template-columns:minmax(0,1.25fr) minmax(340px,1fr);padding-top:24px}.col{min-width:0}
  .card{padding:22px;border-radius:21px;box-shadow:0 4px 18px #20264304}.card h2{font-size:16px;font-weight:650;letter-spacing:-.2px;color:var(--fg);text-transform:none;margin-bottom:15px}
  .feature{background:var(--hero);border-radius:21px;display:flex;align-items:center;overflow:hidden;min-height:205px;position:relative;padding:24px}
  .feature strong{font:700 34px Georgia,serif;display:block;letter-spacing:-1px;margin:4px 0}.feature>div{width:63%;z-index:1}.feature img{position:absolute;bottom:-8%;right:1%;width:40%;max-height:112%;object-fit:contain;object-position:bottom}.feature small{font-weight:700;letter-spacing:2px;color:var(--accent);font-size:11px}
  .avatar,.avatar img{border-radius:18px;width:94px;height:94px}.now{grid-template-columns:94px minmax(0,1fr)}.statetext,.log .req,.log .get{color:var(--mut)}.avatar.working img{animation:bob .8s ease-in-out infinite alternate}
  .state{overflow-wrap:anywhere}.log,.shotwrap,input,select,pre,.chip.on{background:var(--card2);color:var(--fg)}.shotwrap{padding:12px;min-height:96px}.log .err{color:var(--bad)}
  button,select{padding:9px 14px;border-radius:12px}button.primary{color:var(--card);background:var(--accent)}button:disabled{opacity:.58;cursor:default}.danger{background:var(--rose);color:var(--berry);border-color:transparent;font-weight:600}.wide{width:100%;padding:12px;margin-top:10px}.kv{grid-template-columns:98px minmax(0,1fr) auto}.val{overflow-wrap:anywhere}a{color:var(--accent)}
  #cues{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}#cues label{padding:8px;background:var(--card2);border-radius:10px}input[type=checkbox],input[type=range]{accent-color:var(--accent)}.opt{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:9px 0}.opt input{max-width:55%}
  .log{max-height:430px}.tl{max-height:330px}.toast{background:var(--fg);color:var(--card);z-index:20}
  @media(max-width:910px){main{grid-template-columns:1fr}.col:empty{display:none}.card{padding:17px}#plat,#clock{display:none}.feature strong{font-size:28px}main{padding:14px}.kv{grid-template-columns:82px minmax(0,1fr) auto}}
</style>
</head>
<body>
<header>
  <div class="brand"><img class="logo" src="data:image/webp;base64,@@portrait@@">Agent Bridge <span class="mut" id="ver"></span></div>
  <span class="pill" id="conn"><span class="dot"></span><span id="connlbl">connecting…</span></span>
  <span class="mut" id="plat"></span>
  <span class="sp"></span>
  <span class="mut" id="clock"></span>
  <button id="theme" onclick="theme()">Dark mode</button>
</header>
<nav id="tabs"><button onclick="page(0)">Bridge</button><button onclick="page(1)">Mahiru</button><button onclick="page(2)">Activity</button><button onclick="page(3)">Settings</button></nav>

<main>
  <div id="tokbar" class="card full hide">
    <h2>Token</h2>
    <div class="row"><input id="tokin" placeholder="paste X-Bridge-Token" style="flex:1">
      <button class="primary" onclick="setTok()">Use token</button></div>
    <p class="mut">The launcher normally fills this in for you. The token is the only lock on this bridge.</p>
  </div>
  <div id="bannerTunnel" class="banner warn hide"></div>
  <div id="bannerErr" class="banner bad hide"></div>
  <div id="bannerSec" class="banner bad hide"></div>
  <div id="bannerHot" class="banner warn hide"></div>

  <div class="col" id="left">
    <div class="feature" data-page="0"><div><small>WINDOWS BRIDGE</small><strong id="heroTitle">Connecting…</strong><span id="heroInfo" class="mut">Waiting for a public tunnel</span></div><img src="data:image/webp;base64,@@hero@@" alt=""></div>
    <div class="feature" data-page="1"><div><small>DESKTOP COMPANION</small><strong>Mahiru</strong><span class="mut">Voice, movement &amp; reactions</span></div><img src="data:image/webp;base64,@@hero@@" alt=""></div>
    <section class="card" data-page="1"><h2>Floating companion</h2>
    <div class="row"><button class="primary" id="showBuddy" onclick="showBuddy()">Show Mahiru</button><button onclick="liveChat()">Open live chat</button></div>
    <p class="mut">Drag her to move. Use ↔ or the mouse wheel to resize, − to minimize, and the center button for chat. Right-click for pause and stop.</p>
    <div class="row"><button onclick="setOption({size:245})">Small</button><button onclick="setOption({size:340})">Medium</button><button onclick="setOption({size:465})">Large</button></div></section>
    <section class="card" data-page="1"><h2>Voice &amp; captions</h2>
    <label class="opt">Offline voice<select id="language" onchange="setOption({language:this.value})"><option value="en">English</option><option value="ja">Japanese</option><option value="off">Mute</option></select></label>
    <label class="opt">Volume <output id="volumeText"></output><input type="range" id="volume" min="0" max="100" oninput="$('volumeText').value=this.value+'%'" onchange="setOption({volume:+this.value})"></label>
    <label class="opt">Speech bubbles<input type="checkbox" id="bubbles" onchange="setOption({bubbles:this.checked})"></label>
    <label class="opt">Low battery alert<input type="checkbox" id="battery" onchange="setOption({battery:this.checked})"></label>
    <label class="opt">Pause for Windows calls<input type="checkbox" id="call_detection" onchange="setOption({call_detection:this.checked})"></label><small id="calls" class="mut"></small></section>
    <section class="card" data-page="0">
      <h2>Right now</h2>
      <div class="now">
        <div class="avatar idle" id="avatar">
          <img src="data:image/webp;base64,@@portrait@@" alt="Mahiru">
        </div>
        <div>
          <span class="kindtag" id="kindtag" style="color:var(--mut)">idle</span>
          <div class="state" id="stateline">Waiting for the agent</div>
          <div class="statetext" id="statetext">Everything the agent does on this PC shows up here as it happens.</div>
        </div>
      </div>
      <div class="shotwrap" id="shotwrap"><span class="mut" id="noshot">No screenshot yet — when the agent looks at the screen, you'll see what it saw.</span>
        <img id="shot" class="hide" alt="last screenshot the agent took"><span class="cap hide" id="shotcap"></span></div>
    </section>

    <section class="card" data-page="0">
      <h2>Activity <span class="sp"></span><span class="chips" id="chips"></span></h2>
      <ul class="tl" id="tl"><li><span></span><span></span><span class="mut">nothing yet</span><span></span></li></ul>
    </section>

    <section class="card" data-page="2">
      <h2>Audit log <span class="sp"></span><span class="mut mono" id="auditfile" style="text-transform:none;letter-spacing:0"></span></h2>
      <div class="row" style="margin-bottom:10px">
        <input id="agrep" placeholder="filter (e.g. /run, 500, upload)" style="flex:1;min-width:180px">
        <select id="alines"><option>100</option><option selected>300</option><option>1000</option></select>
        <label class="mut"><input type="checkbox" id="aauto" checked> live</label>
        <button onclick="loadAudit()">Refresh</button>
      </div>
      <div class="log mono" id="audit">…</div>
    </section>
  </div>

  <div class="col" id="right">
    <section class="card" data-page="1"><h2>Reaction previews</h2><div class="row"><select id="cue"></select><button onclick="preview(+$('cue').value)">Play</button></div>
    <button id="all" class="primary wide" onclick="preview('all')">Play all 13 reactions</button><button class="danger wide hide" id="cancel" onclick="preview('stop')">Stop preview</button><p id="progress" class="mut"></p>
    <h2>Automatic reactions</h2><div id="cues"></div></section>
    <section class="card" data-page="3"><h2>Developer</h2><div class="state">Cid · @cid0980</div><p class="mut">Agent Bridge · Windows 4.0.0</p><p>cid0980/agent_bridge · main · <a id="revision" href="https://github.com/cid0980/agent_bridge/commits/main" target="_blank" rel="noreferrer">@@revision@@</a></p><div class="row"><a href="https://github.com/cid0980" target="_blank" rel="noreferrer">GitHub profile</a><a href="https://github.com/cid0980/agent_bridge" target="_blank" rel="noreferrer">Project source</a></div></section>
    <section class="card" data-page="0">
      <h2>Connection</h2>
      <div class="kv"><span class="mut">Public URL</span><span class="val" id="url">…</span><button class="small" id="urlOnly" disabled onclick="copyText(G.url)">Copy</button></div>
      <div class="kv"><span class="mut">Token</span><span class="val" id="tok">••••••••</span>
        <span class="row"><button class="small" onclick="toggleTok()">Show</button><button class="small" onclick="copyText(TOKEN)">Copy</button></span></div>
      <div class="kv"><span class="mut">Local API</span><span class="val" id="local"></span><span></span></div>
      <div class="kv"><span class="mut">Tunnel since</span><span class="val" id="since">—</span><span></span></div>
      <div class="row" style="margin-top:12px"><button class="primary wide" id="copyAll" disabled onclick="copyAll()">Getting URL…</button></div>
    </section>
    <section class="card" data-page="0"><h2>Live chat <span class="sp"></span><span id="chatState" class="mut"></span></h2><div class="mut" id="chatInfo">Send a message without interrupting the conversation.</div>
      <button class="wide" onclick="liveChat()">Open live chat on this PC</button>
    </section>
    <section class="card" data-page="0"><h2>Service controls</h2><div class="row"><button id="homeBuddy" onclick="showBuddy()">Show Mahiru</button><button class="danger" onclick="quitBridge()">Stop all &amp; quit</button></div>
      <p class="mut">Quit disconnects the tunnel and stops this bridge, chat, voice and overlay. Confirm on this PC.</p>
    </section>

    <section class="card" data-page="3">
      <h2>Health</h2>
      <div class="kv"><span class="mut">Uptime</span><span class="val" id="uptime">—</span><span></span></div>
      <div class="kv"><span class="mut">Running now</span><span class="val" id="busy">—</span><span></span></div>
      <div class="kv"><span class="mut">Admin</span><span class="val" id="admin">—</span><span></span></div>
      <div class="kv"><span class="mut">Disk free</span><span class="val" id="disk">—</span><span></span></div>
      <div class="kv"><span class="mut">Logs</span><span class="val" id="logs" style="font-size:11.5px">—</span><span></span></div>
    </section>

    <section data-page="2" class="card" id="errcard">
      <h2>Server errors <span class="sp"></span><button class="small" onclick="loadErrors()">Refresh</button></h2>
      <div id="errs" class="mut">None — every failure would appear here with its full traceback.</div>
    </section>

    <section data-page="3" id="setup" class="card hide">
      <h2>Setup (Windows) — you approve each one</h2>
      <p class="mut" style="margin-top:0">These open Windows Settings pages or create a login task. The bridge never turns Defender, SmartScreen or UAC off for you.</p>
      <div class="row">
        <button onclick="post('/setup/security',{})">Open security pages</button>
        <button onclick="post('/setup/autostart',{admin:true})">Start at login (admin)</button>
        <button onclick="post('/setup/autostart',{remove:true})">Remove autostart</button>
      </div>
      <div class="row" style="margin-top:12px">
        <label><input type="checkbox" id="ov" onchange="toggleOverlay()"> show the desktop companion (Mahiru)</label>
      </div>
      <div id="setupmsg" class="mut mono" style="margin-top:8px;font-size:12px"></div>
    </section>
  </div>

  <section data-page="2" class="card full">
    <h2>Recall store — past GUI actions <span class="sp"></span></h2>
    <div class="row">
      <input id="fw" placeholder="window contains…"><input id="fe" placeholder="element contains…">
      <select id="fa"><option value="">any action</option><option>click</option><option>type</option><option>key</option>
        <option>scroll</option><option>ui_click</option><option>ui_settext</option></select>
      <button onclick="loadLogs()">Search</button><button onclick="loadSummary()">Success rates</button>
    </div>
    <div class="scroll" style="margin-top:10px"><div id="mem" class="mut" style="padding:10px">search to see history</div></div>
  </section>
</main>
<div class="toast" id="toast"></div>

<script>
let TOKEN = "", G = {url:"", lastId:0, shotTs:0, events:[], filter:"all", tokShown:false};
const KLABEL = {command:"running a command", screenshot:"looking at the screen", click:"clicking",
  type:"typing", keys:"pressing keys", files:"moving files", window:"arranging windows",
  browser:"using the browser", clipboard:"clipboard", other:"working"};
const $ = id => document.getElementById(id);
function esc(s){return (""+(s??"")).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function hdr(){return {"X-Bridge-Token":TOKEN,"X-Bridge-Client":"dashboard","Content-Type":"application/json"}}
async function raw(path,opts){opts=opts||{};opts.headers=hdr();const r=await fetch(path,opts);
  if(r.status===401){showTokbar();throw new Error("401")} return r}
async function api(path,opts){return (await raw(path,opts)).json()}
function toast(m){const t=$("toast");t.textContent=m;t.classList.add("on");clearTimeout(t._h);t._h=setTimeout(()=>t.classList.remove("on"),1600)}
function copyText(t){navigator.clipboard.writeText(t||"").then(()=>toast("Copied"))}
async function copyAll(){await loadStatus(); if(G.url)copyText("BRIDGE URL: "+G.url+"\nBRIDGE TOKEN: "+TOKEN+"\nHeader: X-Bridge-Token: "+TOKEN+"\n@@protocol@@")}
function theme(change=true){let dark=localStorage.mode?localStorage.mode==="dark":matchMedia('(prefers-color-scheme: dark)').matches;if(change)dark=!dark;document.documentElement.classList.toggle('dark',dark);$('theme').textContent=dark?'Light mode':'Dark mode';if(change)localStorage.mode=dark?'dark':'light'}
let tab=0;
function page(n){if(tab===1&&n!==1&&G.preview)preview('stop');tab=n;document.querySelectorAll('[data-page]').forEach(el=>el.hidden=+el.dataset.page!==n);document.querySelectorAll('#tabs button').forEach((el,i)=>el.classList.toggle('here',n===i));window.scrollTo(0,0);if(TOKEN)refreshCompanion()}
async function command(path,data={}){try{const v=await api(path,{method:'POST',body:JSON.stringify(data)});if(!v.ok)throw Error(v.error||'Unavailable');return v}catch(e){toast(String(e));return null}}
async function liveChat(){if(await command('/companion/chat'))toast('Chat opened on the desktop')}
async function quitBridge(){if(await command('/companion/quit'))toast('Confirm quit on the desktop')}
async function showBuddy(){await post('/setup/overlay',{enabled:!$('ov').checked});await refreshSetup()}
async function setOption(data){await command('/companion/settings',data);await refreshCompanion(true)}
async function preview(cue){await command('/companion/preview',{cue});refreshCompanion();refreshSetup()}
async function refreshCompanion(force=false){try{const v=await api('/companion/settings');if(!v.ok)return;
 const a=v.attention;G.held=a.state!=='running';$('chatState').textContent=a.call_paused?'On call':a.state;$('chatInfo').textContent=`${a.unread_count} pending · ${v.replies} new replies · Agent ${v.activity.state}`;
 $('heroTitle').textContent=G.held?'On hold':G.url?'Connected':'Connecting…';$('heroInfo').textContent=G.held?'Resume from Live Chat on this PC':G.url?'Public tunnel ready':'Waiting for a public tunnel';
 if(!G.configured||force){const selected=$('cue').value;const o=v.options;$('language').value=o.language;$('volume').value=o.volume;$('volumeText').value=o.volume+'%';for(let id of ['battery','bubbles','call_detection'])$(id).checked=o[id];
 $('cue').innerHTML=v.reactions.map((name,i)=>`<option value="${i+1}">${i+1}. ${esc(name)}</option>`).join('');if(selected)$('cue').value=selected;$('cues').innerHTML=v.reactions.map((name,i)=>`<label><input type="checkbox" value="${i+1}" ${o.enabled.includes(i+1)?'checked':''}> ${esc(name)}</label>`).join('');$('cues').onchange=()=>setOption({enabled:[...$('cues').querySelectorAll(':checked')].map(x=>+x.value)});G.configured=true}
 $('calls').textContent=v.calls_available?'Windows call events available · app support varies.':'Call events unavailable or disabled. Use Pause for other calls.';
 const [i,n]=v.preview;G.preview=!!n;$('all').classList.toggle('hide',!!n);$('cancel').classList.toggle('hide',!n);$('progress').textContent=n?`Playing ${i} of ${n}`:'Previews do not pause automation.';
 }catch(e){}}
theme(false);page(0);setInterval(()=>{if(TOKEN)refreshCompanion()},1500);
const rev=$('revision');if(/^[0-9a-f]{8}$/.test(rev.textContent))rev.href='https://github.com/cid0980/agent_bridge/commit/'+rev.textContent;

function toggleTok(){G.tokShown=!G.tokShown;$("tok").textContent=G.tokShown?TOKEN:"••••••••"}
function showTokbar(){$("tokbar").classList.remove("hide");setConn("down","token needed")}
function setTok(){TOKEN=$("tokin").value.trim();sessionStorage.setItem("tok",TOKEN);$("tokbar").classList.add("hide");boot()}
function setConn(cls,label){const c=$("conn");c.className="pill "+cls;$("connlbl").textContent=label}
function hms(ts){const d=new Date(ts*1000);return d.toLocaleTimeString([], {hour12:false,hour:"2-digit",minute:"2-digit",second:"2-digit"})}
function ago(s){s=Math.max(0,Math.round(s));return s<60?s+"s ago":s<3600?Math.round(s/60)+"m ago":Math.round(s/3600)+"h ago"}
function dur(s){s=Math.round(s);const h=Math.floor(s/3600),m=Math.floor(s%3600/60);return (h?h+"h ":"")+m+"m"}
async function post(path,body){try{const r=await api(path,{method:"POST",body:JSON.stringify(body)});
  $("setupmsg").textContent=r.error||"Updated";refreshSetup();return r}catch(e){$("setupmsg").textContent="error: "+e}}

async function loadStatus(){
  const s=await api("/status");
  $("ver").textContent="v"+(s.version||"");
  $("plat").textContent=(s.platform||"")+(s.session?" · "+s.session:"");
  G.url=/^https:\/\/[a-z0-9-]+\.trycloudflare\.com$/i.test(s.tunnel_url||'')?s.tunnel_url:'';
  $('copyAll').disabled=$('urlOnly').disabled=!G.url;$('copyAll').textContent=G.url?'Copy URL + token':'Getting URL…';
  $("url").textContent=G.url||"(no tunnel yet — local only)";
  $("local").textContent=location.origin;
  $("since").textContent=s.tunnel_since||"—";
  $("uptime").textContent=dur(s.uptime_s||0);
  $("busy").textContent=(s.busy||0)+" request(s), "+(s.jobs_running||0)+" job(s)";
  $("admin").textContent=("admin" in s)?(s.admin?"yes":"no (UAC may prompt)"):"n/a";
  $("disk").textContent=(s.disk_free_gb!=null)?s.disk_free_gb+" GB":"—";
  const L=s.logs||{};$("logs").innerHTML=["audit","errors","bridge"].filter(k=>L[k]).map(k=>"<div>"+k+": "+esc(L[k])+"</div>").join("");
  $("auditfile").textContent=L.audit||"";
  const bt=$("bannerTunnel");
  if(s.tunnel_changed&&s.previous_tunnel_url){bt.innerHTML="The public URL changed (the bridge restarted). Old: <code>"+esc(s.previous_tunnel_url)+
    "</code> → new: <code>"+esc(G.url)+"</code>. Give the agent the new one — <a href='#' onclick='copyAll();return false' style='color:#fde68a'>copy it</a>.";bt.classList.remove("hide")}
  else bt.classList.add("hide");
  const be=$("bannerErr");
  if(s.recent_errors){be.textContent=s.recent_errors+" server error(s) since start — details under “Server errors”.";be.classList.remove("hide")}else be.classList.add("hide");
  const sec=(s.security||{}), bad=(sec.bad_tokens||{}), bs=$("bannerSec");
  if(bad.failed_last_hour){const slowed=bad.slowed||[];
    bs.textContent="🔐 "+bad.failed_last_hour+" request(s) with a WRONG token in the last hour from "+(bad.ips_last_hour||[]).join(", ")+
      (slowed.length?" — being slowed down (2 s per wrong try): "+slowed.join(", "):"")+
      ". The right token always still works. If the wrong tries aren't yours, restart the bridge to get a new URL, and check the audit log.";
    bs.classList.remove("hide")}else bs.classList.add("hide");
  const hot=Object.keys(sec.hot_tools_rejected||{}), bh=$("bannerHot");
  if(hot.length){bh.textContent="⚠ hot_tools.json had entries that were NOT saved by /tools/add on this PC, so they were not run: "+hot.join(", ")+" (see audit log).";bh.classList.remove("hide")}else bh.classList.add("hide");
  if((s.platform||"")==="windows"){$("setup").classList.remove("hide");refreshSetup()}
  return s;
}
async function refreshSetup(){try{const o=await api("/setup/overlay");$("ov").checked=!!o.enabled;$("showBuddy").textContent=$("homeBuddy").textContent=o.enabled?"Stop Mahiru":"Show Mahiru"}catch(e){}}
async function toggleOverlay(){await post("/setup/overlay",{enabled:$("ov").checked})}

function renderNow(a){
  const last=G.events[G.events.length-1], av=$("avatar"), now=Date.now()/1000;
  let mode="idle";
  if(last&&last.ok===false&&now-last.ts<10) mode="error";
  else if(a.busy>0||(last&&now-last.ts<6)) mode="working";
  av.className="avatar "+mode;
  const tag=$("kindtag");
  if(mode==="error"){tag.textContent="failed · HTTP "+last.status;tag.style.color="var(--bad)";
    $("stateline").textContent="That didn't work";$("statetext").textContent=last.text}
  else if(mode==="working"&&last){tag.textContent=KLABEL[last.kind]||"working";tag.style.color="var(--k-"+last.kind+")";
    $("stateline").textContent=last.text;$("statetext").textContent=last.status==null?"in progress…":("done in "+last.ms+" ms")}
  else{tag.textContent="idle";tag.style.color="var(--mut)";$("stateline").textContent="Waiting for the agent";
    $("statetext").textContent=last?("Last: "+last.text+" · "+ago(now-last.ts)):"Everything the agent does on this PC shows up here as it happens."}
}
async function tick(){
  try{
    const f=await api("/activity/feed?after="+G.lastId+"&limit=200");
    for(const e of f.events){const i=G.events.findIndex(x=>x.id===e.id); if(i>=0)G.events[i]=e; else G.events.push(e)}
    // refresh in-flight ones
    const pending=G.events.filter(e=>e.status==null).map(e=>e.id);
    if(pending.length){const all=await api("/activity/feed?after="+(Math.min(...pending)-1)+"&limit=300");
      for(const e of all.events){const i=G.events.findIndex(x=>x.id===e.id); if(i>=0)G.events[i]=e}}
    G.events=G.events.slice(-300);
    if(G.events.length)G.lastId=Math.max(G.lastId,...G.events.filter(e=>e.status!=null).map(e=>e.id));
    renderTimeline();
    const a=await api("/activity");
    renderNow(a);
    if(a.last_shot_ts&&a.last_shot_ts!==G.shotTs){G.shotTs=a.last_shot_ts;loadShot()}
    if(G.shotTs) $("shotcap").textContent="what the agent saw · "+ago(Date.now()/1000-G.shotTs);
    setConn(G.held||a.busy>0?"busy":"live", G.held?"paused":a.busy>0?"working":"online");
  }catch(e){ if((""+e).indexOf("401")<0) setConn("down","offline") }
}
async function loadShot(){
  try{const r=await raw("/shot/last"); if(!r.ok)return; const b=await r.blob();
    const img=$("shot"); if(img._u)URL.revokeObjectURL(img._u); img._u=URL.createObjectURL(b); img.src=img._u;
    img.classList.remove("hide");$("shotcap").classList.remove("hide");$("noshot").classList.add("hide")}catch(e){}
}
function renderChips(){
  const kinds=["all",...new Set(G.events.map(e=>e.kind))];
  $("chips").innerHTML=kinds.map(k=>`<button class="chip ${G.filter===k?"on":""}" onclick="G.filter='${k}';renderChips();renderTimeline()">${k}</button>`).join("");
}
function renderTimeline(){
  renderChips();
  const ev=G.events.filter(e=>G.filter==="all"||e.kind===G.filter).slice(-120).reverse();
  if(!ev.length){$("tl").innerHTML='<li><span></span><span></span><span class="mut">nothing yet</span><span></span></li>';return}
  $("tl").innerHTML=ev.map(e=>{
    const b=e.status==null?'<span class="badge run">running</span>':
      (e.ok?`<span class="badge ok">${e.ms} ms</span>`:`<span class="badge bad">HTTP ${e.status}</span>`);
    return `<li><span class="t">${hms(e.ts)}</span><span class="k" style="background:var(--k-${esc(e.kind)},#94a3b8)"></span>
      <span class="x">${esc(e.text)}</span>${b}</li>`}).join("");
}
async function loadAudit(){if(G.held)return;
  try{const q=new URLSearchParams({lines:$("alines").value});const g=$("agrep").value.trim();if(g)q.set("grep",g);
    const r=await api("/admin/audit?"+q);const box=$("audit");const atBottom=box.scrollTop+box.clientHeight>=box.scrollHeight-20;
    box.innerHTML=(r.lines||[]).map(l=>{const c=/ err=| -> 5\d\d| RES 5\d\d| -> 4\d\d| RES 4\d\d/.test(l)?"err":/ REQ /.test(l)?"req":/ RES /.test(l)?"res":"get";
      return `<div class="${c}">${esc(l)}</div>`}).join("")||'<span class="mut">empty</span>';
    if(atBottom)box.scrollTop=box.scrollHeight}catch(e){}
}
async function loadErrors(){if(G.held)return;
  try{const r=await api("/admin/errors?limit=8");const items=(r.errors||[]).slice().reverse();
    $("errs").innerHTML=items.length?items.map(e=>`<details><summary><b>${esc(e.error)}</b><br><span class="mut">${esc(e.ts)} · ${esc(e.method)} ${esc(e.path)} · ${esc(e.where)} · id ${esc(e.request_id)}</span></summary><pre>${esc(e.traceback)}</pre></details>`).join("")
      :'<span class="mut">None — every failure would appear here with its full traceback.</span>'}catch(e){}
}
async function loadLogs(){
  const q=new URLSearchParams();const w=$("fw").value,e=$("fe").value,a=$("fa").value;
  if(w)q.set("window",w);if(e)q.set("element",e);if(a)q.set("action",a);q.set("limit","200");
  const r=await api("/mem/query?"+q);
  const rows=r.interactions.map(x=>`<tr><td class=mut>${esc(x.ts||"")}</td><td>${esc(x.action)}</td><td>${esc(x.window||"")}</td>
    <td>${esc(x.element||"")}</td><td>${esc(x.coords||"")}</td><td>${x.succeeded===1?"ok":(x.succeeded===0?"no":"")}</td></tr>`).join("");
  $("mem").innerHTML=`<table><thead><tr><th>time</th><th>action</th><th>window</th><th>element</th><th>coords</th><th>ok</th></tr></thead><tbody>${rows||'<tr><td class=mut colspan=6>nothing found</td></tr>'}</tbody></table>`;
}
async function loadSummary(){
  const w=$("fw").value;const r=await api("/mem/summary?"+(w?("window="+encodeURIComponent(w)):""));
  const rows=r.summary.map(x=>`<tr><td>${esc(x.window||"")}</td><td>${esc(x.element||"")}</td><td>${esc(x.control_type||"")}</td>
    <td>${x.attempts}</td><td>${x.times_found}</td><td>${x.times_succeeded}</td><td>${Math.round(x.success_rate*100)}%</td></tr>`).join("");
  $("mem").innerHTML=`<table><thead><tr><th>window</th><th>element</th><th>type</th><th>tries</th><th>found</th><th>ok</th><th>rate</th></tr></thead><tbody>${rows||'<tr><td class=mut colspan=7>no data</td></tr>'}</tbody></table>`;
}

let started=false;
async function boot(){
  try{await loadStatus();}catch(e){ if((""+e).indexOf("401")<0){setConn("down","offline");setTimeout(boot,2000)} return }
  refreshCompanion(true);loadAudit();loadErrors();tick();
  if(started)return; started=true;
  setInterval(tick,1500);
  setInterval(()=>{loadStatus().catch(()=>{G.url="";$("copyAll").disabled=$("urlOnly").disabled=true;$("copyAll").textContent="Getting URL…"})},3000);
  setInterval(()=>{if($("aauto").checked)loadAudit()},4000);
  setInterval(loadErrors,15000);
  $("agrep").addEventListener("keydown",e=>{if(e.key==="Enter")loadAudit()});
}
setInterval(()=>{$("clock").textContent=new Date().toLocaleTimeString()},1000);
(function(){
  const h=new URLSearchParams(location.hash.slice(1));
  TOKEN=h.get("token")||sessionStorage.getItem("tok")||"";
  if(location.hash) history.replaceState(null,"",location.pathname);
  if(TOKEN){sessionStorage.setItem("tok",TOKEN);boot()}else{showTokbar()}
})();
</script>
</body>
</html>
"""

import base64, json
from companion_state import ASSETS, PROTOCOL
for marker, name in [('portrait','portrait.webp'),('hero','greeting.webp')]:
    HTML = HTML.replace('@@'+marker+'@@',base64.b64encode((ASSETS/name).read_bytes()).decode())
rev=ASSETS/'revision.txt'
HTML=HTML.replace('@@revision@@',rev.read_text().strip()[:8] if rev.exists() else 'Source build').replace('@@protocol@@',json.dumps(PROTOCOL)[1:-1])
