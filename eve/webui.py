"""EVE world-class desktop interface.

A rich local web UI (stdlib HTTP server, no dependencies) with the
living colony, chat, tools sidebar, and live status. Opens in the
owner's browser like modern desktop apps do; everything stays local.

v0.31: professional redesign (header status pills fed live by
/api/status, grouped tool sidebar with SVG icons, typing/progress
indicator, approval-card styling, aria/focus/reduced-motion,
responsive drawer) with every control wired to the real backend.
v0.27: every sidebar button POSTs its tool id to /api/tool and runs
that tool's real action (no canned chat prompts); a self-check
button exercises all tools and names broken ones; the version stamp
is visible in the sidebar and status bar.
"""

from __future__ import annotations

import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from eve import __version__
from eve.model_setup import ModelSetup
from eve.orchestrator import TOOLS, ollama_status, run_tool, self_check
from eve.runtime import ColonyRuntime as Runtime

PAGE = r"""<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>EVE — مساعد حسين</title><style>
:root{
 --bg:#081826;--bg2:#0b2236;--surface:#102a40;--surface2:#16354f;--card:#0e2639;
 --line:#ffffff1f;--line-strong:#e8b15c66;--text:#f2f5f7;--muted:#aec3d2;
 --accent:#e8b15c;--accent-soft:#ffd9a0;--on-accent:#142a3d;--ok:#5fd68b;
 --warn:#ffb454;--err:#ff8a7a;--s1:4px;--s2:8px;--s3:12px;--s4:16px;
 --s5:20px;--s6:24px;--s8:32px;--r-sm:10px;--r-md:14px;--r-lg:20px;
 --shadow:0 10px 30px #00000055;--font:"Segoe UI",system-ui,-apple-system,
 Tahoma,Arial,sans-serif}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;font-family:var(--font);color:var(--text);display:flex;
 flex-direction:column;height:100dvh;
 background:radial-gradient(1100px 620px at 78% -12%,#1d4e6b,var(--bg) 68%)}
:focus-visible{outline:3px solid var(--accent);outline-offset:2px;border-radius:6px}
button{font-family:inherit}
.topbar{display:flex;align-items:center;gap:var(--s4);flex-wrap:wrap;
 padding:var(--s3) var(--s5);background:#0a1f31e6;border-bottom:1px solid var(--line);
 box-shadow:0 4px 18px #00000040;z-index:5}
.brand{display:flex;align-items:center;gap:var(--s3);min-width:0}
.orb{width:46px;height:46px;flex:none;border-radius:50%;display:flex;align-items:center;
 justify-content:center;font-weight:800;letter-spacing:.5px;color:var(--on-accent);
 background:radial-gradient(circle at 35% 30%,var(--accent-soft),var(--accent));
 box-shadow:0 0 22px #e8b15c66;animation:pulse 3.2s ease-in-out infinite}
@keyframes pulse{50%{box-shadow:0 0 38px #e8b15c99}}
.brand h1{font-size:20px;margin:0;line-height:1.2}
.brand .sub{color:var(--muted);font-size:12.5px}
.pills{display:flex;gap:var(--s2);flex-wrap:wrap;margin-inline-start:auto}
.pill{display:inline-flex;align-items:center;gap:7px;background:var(--surface);
 border:1px solid var(--line);border-radius:999px;padding:6px 12px;
 font-size:12.5px;color:var(--muted);white-space:nowrap}
.pill b{color:var(--text);font-weight:700}
.pill .dot{width:8px;height:8px;border-radius:50%;background:var(--warn);flex:none}
.pill.ok .dot{background:var(--ok);box-shadow:0 0 8px var(--ok)}
.pill.err{border-color:#ff8a7a88;color:#ffc9c0}.pill.err .dot{background:var(--err)}
#tools-toggle{display:none;background:var(--surface2);color:var(--text);
 border:1px solid var(--line-strong);border-radius:999px;padding:9px 16px;
 font-size:14px;font-weight:700;cursor:pointer}
.layout{flex:1;display:flex;min-height:0}
aside{width:292px;flex:none;background:#0b2236d9;border-inline-end:1px solid var(--line);
 padding:var(--s5) var(--s4);overflow-y:auto}
aside h2{font-size:12px;letter-spacing:.4px;color:var(--accent);
 margin:var(--s5) var(--s1) var(--s2);text-transform:none}
aside h2:first-child{margin-top:0}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--r-md);
 padding:var(--s4);box-shadow:var(--shadow)}
.tool{display:flex;align-items:center;gap:10px;width:100%;text-align:start;
 background:var(--surface);color:var(--text);border:1px solid var(--line);
 border-radius:var(--r-sm);padding:10px 12px;margin:6px 0;cursor:pointer;
 font-size:14px;line-height:1.45;transition:border-color .15s,background .15s,transform .15s}
.tool:hover{border-color:var(--accent);background:var(--surface2)}
.tool:active{transform:translateY(1px)}
.tool[disabled]{opacity:.55;cursor:wait}
.tool svg{width:19px;height:19px;flex:none;color:var(--accent)}
.tool.primary{border-color:var(--line-strong);font-weight:700;
 background:linear-gradient(180deg,#1a3d59,#143049)}
.group-label{font-size:12px;color:var(--muted);margin:var(--s4) var(--s1) var(--s1);
 display:flex;align-items:center;gap:8px}
.group-label::after{content:"";flex:1;height:1px;background:var(--line)}
#modelsetup-status{color:var(--muted);font-size:13px;line-height:1.8;margin-top:var(--s2)}
.setupbar{height:8px;background:#ffffff14;border-radius:999px;overflow:hidden;
 margin-top:var(--s2)}
.setupbar i{display:block;height:100%;width:0;background:var(--accent);
 border-radius:999px;transition:width .4s}
#modelsetup-cancel{margin-top:var(--s2);background:transparent;color:var(--err);
 border:1px solid #ff8a7a66;border-radius:999px;padding:7px 14px;cursor:pointer;
 font-size:13px;font-weight:700}
.principles{color:var(--muted);font-size:13.5px;line-height:2.05}
.principles li::marker{color:var(--accent)}
.principles ul{margin:0;padding-inline-start:18px}
main{flex:1;display:flex;flex-direction:column;min-width:0;padding:var(--s4) var(--s5) 0}
#colony-card{position:relative;height:168px;flex:none;border:1px solid var(--line);
 border-radius:var(--r-lg);background:linear-gradient(180deg,#0e2a42cc,#0a1f31aa);
 box-shadow:var(--shadow);overflow:hidden}
#colony-card::before{content:"";position:absolute;inset:22px 9%;border:1px dashed #e8b15c33;
 border-radius:50%}
#core{position:absolute;top:50%;right:50%;transform:translate(50%,-50%);
 width:78px;height:78px;border-radius:50%;display:flex;align-items:center;
 justify-content:center;font-weight:800;font-size:20px;color:var(--on-accent);
 background:radial-gradient(circle at 35% 30%,var(--accent-soft),var(--accent));
 box-shadow:0 0 44px #e8b15c80;transition:box-shadow .3s}
#core.busy{box-shadow:0 0 70px #e8b15ccc}
.cell{position:absolute;background:#16354fd9;border:1px solid #e8b15c44;
 border-radius:999px;padding:4px 11px;font-size:12px;color:var(--muted);
 transform:translate(50%,-50%);transition:background .3s,color .3s;white-space:nowrap}
.cell.on{background:var(--accent);color:var(--on-accent);font-weight:700;
 box-shadow:0 0 18px #e8b15c99}
#chat{flex:1;overflow-y:auto;padding:var(--s5) var(--s2);display:flex;
 flex-direction:column;gap:var(--s3);scroll-behavior:smooth}
.msg{max-width:min(78%,760px);border-radius:var(--r-lg);padding:12px 16px;
 line-height:1.9;font-size:15.5px;white-space:pre-wrap;word-break:break-word;
 box-shadow:0 4px 14px #00000030}
.msg .who{display:block;font-size:11.5px;font-weight:700;letter-spacing:.3px;
 margin-bottom:2px;opacity:.75}
.msg.eve{background:var(--surface);border:1px solid var(--line);
 border-start-start-radius:6px;align-self:flex-end}
.msg.me{background:linear-gradient(180deg,#f0bc6e,var(--accent));color:var(--on-accent);
 border-start-end-radius:6px;align-self:flex-start;font-weight:600}
.msg.approval-card{background:linear-gradient(180deg,#2a2a1c,#1e2430);
 border:1.5px solid var(--warn);border-start-start-radius:6px;align-self:flex-end}
.approval-badge{display:inline-block;background:var(--warn);color:#2a1c05;
 font-size:12px;font-weight:800;border-radius:999px;padding:2px 11px;margin-bottom:6px}
.approval-hint{display:block;margin-top:8px;padding-top:8px;
 border-top:1px dashed #ffb45466;color:#ffd9a0;font-size:13px}
#progress{display:flex;align-items:center;gap:10px;color:var(--muted);
 font-size:14px;padding:2px var(--s2) var(--s3)}
#progress[hidden]{display:none}
.dots{display:inline-flex;gap:5px}
.dots i{width:8px;height:8px;border-radius:50%;background:var(--accent);
 animation:bounce 1.1s ease-in-out infinite}
.dots i:nth-child(2){animation-delay:.15s}.dots i:nth-child(3){animation-delay:.3s}
@keyframes bounce{30%{transform:translateY(-6px);opacity:1}60%{transform:none;opacity:.45}}
.composer{display:flex;gap:var(--s3);align-items:flex-end;padding:var(--s2) 0 var(--s3)}
.composer textarea{flex:1;resize:none;border:1px solid var(--line);border-radius:var(--r-lg);
 padding:14px 18px;font-size:16px;font-family:inherit;line-height:1.6;
 background:#f7f4ec;color:#142a3d;max-height:130px}
.composer textarea::placeholder{color:#5c7182}
#send{background:linear-gradient(180deg,#f0bc6e,var(--accent));border:0;
 border-radius:999px;padding:14px 26px;font-weight:800;color:var(--on-accent);
 cursor:pointer;font-size:15.5px;display:inline-flex;align-items:center;gap:8px;
 box-shadow:0 6px 18px #e8b15c44}
#send svg{width:17px;height:17px}
#send[disabled]{opacity:.55;cursor:wait;box-shadow:none}
.status{display:flex;align-items:center;gap:10px;color:var(--muted);font-size:12.5px;
 padding:0 var(--s1) var(--s4)}
#retry{background:transparent;color:var(--accent);border:1px solid var(--line-strong);
 border-radius:999px;padding:4px 13px;cursor:pointer;font-size:12.5px;font-weight:700}
@media(max-width:920px){
 #tools-toggle{display:inline-block}
 .pills{order:3;width:100%;margin-inline-start:0}
 aside{position:fixed;inset-block:0;inset-inline-start:0;z-index:20;width:min(320px,88vw);
  transform:translateX(105%);transition:transform .25s;box-shadow:var(--shadow)}
 aside.open{transform:none}
 main{padding:var(--s3) var(--s3) 0}
 #colony-card{height:138px}.msg{max-width:92%}
 .composer textarea{font-size:15px}#send{padding:13px 19px}}
@media(prefers-reduced-motion:reduce){
 .orb,.dots i{animation:none}#chat{scroll-behavior:auto}
 aside,.setupbar i,.tool{transition:none}}
</style></head><body>
<header class="topbar">
 <div class="brand"><div class="orb" aria-hidden="true">EVE</div>
  <div><h1>EVE</h1><div class="sub">مساعد حسين • صاحية دايمًا • على جهازك بس</div></div></div>
 <div class="pills" role="status" aria-live="polite" aria-label="حالة EVE الحالية">
  <span class="pill" id="pill-version"><span class="dot" aria-hidden="true"></span><b id="version">نسخة __EVE_VERSION__</b></span>
  <span class="pill" id="pill-tools"><span class="dot" aria-hidden="true"></span>الأدوات <b id="pill-tools-v">…</b></span>
  <span class="pill" id="pill-model"><span class="dot" aria-hidden="true"></span>المخ <b id="pill-model-v">بتحقق…</b></span>
  <span class="pill" id="pill-voice"><span class="dot" aria-hidden="true"></span>الصوت <b id="pill-voice-v">بتحقق…</b></span>
 </div>
 <button id="tools-toggle" type="button" aria-expanded="false" aria-controls="sidebar">الأدوات</button>
</header>
<div class="layout">
<aside id="sidebar" aria-label="أدوات EVE">
 <h2>فحص وإعداد</h2>
 <button class="tool primary" id="selfcheck" type="button" aria-label="افحصي كل الأدوات">
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 13l4 4L19 7"/></svg>
  <span>افحصي كل الأدوات</span></button>
 <div class="card" style="margin-top:10px">
  <button class="tool" id="modelsetup" type="button" style="margin:0" aria-label="ثبتي النموذج المحلي">
   <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="7" y="7" width="10" height="10" rx="2"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M19 5l-2 2M7 17l-2 2"/></svg>
   <span>ثبتي النموذج المحلي (حوالي ٣ جيجا)</span></button>
  <div id="modelsetup-status" role="status" aria-live="polite"></div>
  <div class="setupbar" id="setupbar" hidden role="progressbar" aria-label="تقدم إعداد النموذج" aria-valuemin="0" aria-valuemax="100"><i id="setupbar-fill"></i></div>
  <button id="modelsetup-cancel" type="button" hidden>إلغاء الإعداد</button>
 </div>
 <h2>أدواتي — كل زرار بيشغل أداته بجد</h2>
 <nav id="tools" aria-label="قائمة الأدوات"></nav>
 <h2>مبادئي</h2>
 <div class="card principles"><ul>
  <li>محاكاة قبل الكلام</li><li>موافقتك قبل الفلوس والنشر</li>
  <li>ذاكرتك على جهازك بس</li><li>صراحة من غير مجاملة</li></ul></div>
</aside>
<main>
 <section id="colony-card" role="img" aria-label="مستعمرة EVE الحية: خلايا الأدوات بتلف حوالين النواة">
  <div id="core" aria-hidden="true">EVE</div></section>
 <div id="chat" role="log" aria-live="polite" aria-label="المحادثة مع EVE"></div>
 <div id="progress" role="status" aria-live="polite" hidden>
  <span class="dots" aria-hidden="true"><i></i><i></i><i></i></span>
  <span id="progress-text">EVE بتفكر وبتشتغل…</span></div>
 <div class="composer">
  <textarea id="in" rows="1" aria-label="اكتب رسالتك لـEVE"
   placeholder="كلم EVE بالمصري… مثال: فكرني اشتري كشكول بكرة"></textarea>
  <button id="send" type="button" aria-label="ابعت الرسالة لـEVE">نفذي
   <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5M11 6l-6 6 6 6"/></svg>
  </button>
 </div>
 <div class="status"><span id="status" role="status" aria-live="polite">بتصل بـEVE…</span>
  <button id="retry" type="button" hidden>حاولي تاني</button></div>
</main>
</div>
<script>
"use strict";
const $=id=>document.getElementById(id);
const chat=$("chat"),progress=$("progress"),progressText=$("progress-text"),
 sendBtn=$("send"),input=$("in"),core=$("core");
let busy=false;

/* ---- living colony (subtle orbit, reduced-motion aware) ---- */
const cells=["محاكاة","ذاكرة","بنّاء","حماية","دخل ديجيتال","تجارة","مكتب","تطوير ذاتي"];
const colony=$("colony-card");const els=[];let angle=0;
cells.forEach(c=>{const d=document.createElement("div");d.className="cell";
 d.setAttribute("aria-hidden","true");d.textContent=c;colony.appendChild(d);els.push(d)});
function place(){const w=colony.clientWidth,h=colony.clientHeight;
 els.forEach((d,i)=>{const a=angle+i*2*Math.PI/cells.length;
  d.style.right=(w/2+Math.cos(a)*Math.min(w*0.37,360))+"px";
  d.style.top=(h/2+Math.sin(a)*(h/2-26))+"px"})}
const reduced=window.matchMedia("(prefers-reduced-motion: reduce)").matches;
if(reduced){place();window.addEventListener("resize",place)}
else{(function orbit(){if(!document.hidden){angle+=0.0035;place()}
 requestAnimationFrame(orbit)})()}

/* ---- chat rendering (textContent only: no HTML injection) ---- */
const APPROVAL=/(محتاجة موافقتك|موافقتك الصريحة|من غير موافقتك|توافق قبل|موافق\s*؟)/;
function add(t,me){
 const d=document.createElement("div");
 const approval=!me&&APPROVAL.test(t);
 d.className="msg "+(me?"me":approval?"approval-card":"eve");
 if(approval){const b=document.createElement("span");b.className="approval-badge";
  b.textContent="محتاجة موافقتك";d.appendChild(b);d.appendChild(document.createElement("br"))}
 const who=document.createElement("span");who.className="who";
 who.textContent=me?"انت":"EVE";d.appendChild(who);
 d.appendChild(document.createTextNode(t));
 if(approval){const h=document.createElement("span");h.className="approval-hint";
  h.textContent="الموافقة أو الرفض بيتموا هنا في الشات — رد عليّا قبل ما أنفذ.";
  d.appendChild(h)}
 chat.appendChild(d);chat.scrollTop=chat.scrollHeight;return d}
function setBusy(on,label){
 busy=on;progress.hidden=!on;sendBtn.disabled=on;
 chat.setAttribute("aria-busy",on?"true":"false");
 core.classList.toggle("busy",on);
 if(on){progressText.textContent=label||"EVE بتفكر وبتشتغل…";
  chat.scrollTop=chat.scrollHeight}}
const CONN_ERR="حصلت مشكلة في الاتصال المحلي. اقفل وافتح EVE تاني.";
async function postJSON(url,body){
 const r=await fetch(url,{method:"POST",
  headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
 return r.json()}
async function ask(t){
 add(t,true);
 els.forEach(d=>d.classList.toggle("on",t.includes(d.textContent.split(" ")[0])));
 setBusy(true);
 try{const j=await postJSON("/api/chat",{text:t});add(j.reply)}
 catch(e){add(CONN_ERR)}finally{setBusy(false);input.focus()}}
function send(){const v=input.value.trim();
 if(v&&!busy){input.value="";input.style.height="auto";ask(v)}}
sendBtn.addEventListener("click",send);
input.addEventListener("keydown",e=>{
 if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();send()}});
input.addEventListener("input",()=>{input.style.height="auto";
 input.style.height=Math.min(input.scrollHeight,130)+"px"});

/* ---- tools sidebar: grouped, every button runs its real tool ---- */
const ICONS={
 brain:'<circle cx="12" cy="12" r="3.2"/><circle cx="12" cy="12" r="8.5"/>',
 understand:'<path d="M4 5h16v11H9l-5 4z"/>',
 missions:'<path d="M9 6h11M9 12h11M9 18h11"/><path d="M4.5 6h.01M4.5 12h.01M4.5 18h.01"/>',
 fields:'<circle cx="12" cy="12" r="2"/><ellipse cx="12" cy="12" rx="10" ry="4.2"/><ellipse cx="12" cy="12" rx="10" ry="4.2" transform="rotate(60 12 12)"/>',
 lab:'<path d="M10 3h4M11 3v6l-5.2 9.2A2 2 0 0 0 7.5 21h9a2 2 0 0 0 1.7-2.8L13 9V3"/><path d="M8 15h8"/>',
 finance:'<rect x="3" y="7" width="18" height="12" rx="2"/><path d="M16.5 13h.01"/>',
 commerce:'<path d="M3 4h2l2.4 12h10.8L21 8H6"/><circle cx="9" cy="20" r="1.4"/><circle cx="17" cy="20" r="1.4"/>',
 marketing:'<path d="M3 11v3l4 1 11 5V5L7 10H3z"/><path d="M7 15v4a2 2 0 0 0 4 0v-3"/>',
 digital_income:'<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.8 3 2.8 15 0 18M12 3c-2.8 3-2.8 15 0 18"/>',
 builder:'<path d="M14.5 6.5a4 4 0 0 1 5.3-3.8L16.5 6l3.5 3.5 3.3-3.3a4 4 0 0 1-5.3 5.3L8.6 21a2.1 2.1 0 0 1-3-3l9.4-9.4a4 4 0 0 1-.5-2.1z"/>',
 coder:'<path d="M8 6l-6 6 6 6M16 6l6 6-6 6"/>',
 antivirus:'<path d="M12 3l7 3v5c0 5-3 8.2-7 10-4-1.8-7-5-7-10V6z"/><path d="M9 12l2 2 4-4"/>',
 office:'<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
 life_fields:'<path d="M12 20s-7-4.6-9-9a5 5 0 0 1 9-3 5 5 0 0 1 9 3c-2 4.4-9 9-9 9z"/>',
 live_data:'<path d="M3 12h4l3-8 4 16 3-8h4"/>',
 actions:'<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
 daemon:'<path d="M20 14A8 8 0 1 1 10 4a6.5 6.5 0 0 0 10 10z"/>',
 evolve:'<path d="M12 21v-8M12 13c0-4 3-7 8-7 0 5-3 8-8 7zM12 13c0-4-3-6-7-6 0 4 2 7 7 6z"/>',
 backup:'<path d="M4 4h16v5H4zM6 9v11h12V9M10 13h4"/>',
 voice:'<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
 gui:'<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M9 21h6M12 17v4"/>'};
const GROUPS=[
 ["العقل والذاكرة",["brain","understand","missions","daemon","evolve"]],
 ["الشغل والدخل",["commerce","marketing","digital_income","finance","office"]],
 ["البناء والتقنية",["builder","coder","fields","lab","live_data","gui"]],
 ["الحماية والتحكم",["antivirus","actions","backup","voice","life_fields"]]];
function icon(id){
 const s=document.createElementNS("http://www.w3.org/2000/svg","svg");
 s.setAttribute("viewBox","0 0 24 24");s.setAttribute("fill","none");
 s.setAttribute("stroke","currentColor");s.setAttribute("stroke-width","1.8");
 s.setAttribute("stroke-linecap","round");s.setAttribute("stroke-linejoin","round");
 s.setAttribute("aria-hidden","true");
 s.innerHTML=ICONS[id]||'<circle cx="12" cy="12" r="4"/>';
 return s}
async function callTool(id,label){
 if(busy)return;
 add("شغلي: "+label,true);setBusy(true,"EVE بتشغل أداة «"+label+"»…");
 try{const j=await postJSON("/api/tool",{tool:id});add(j.reply)}
 catch(e){add(CONN_ERR)}finally{setBusy(false)}}
function renderTools(list){
 const box=$("tools");box.textContent="";
 const byId={};list.forEach(t=>byId[t.id]=t);
 const seen=new Set();
 const addBtn=(parent,t)=>{seen.add(t.id);
  const b=document.createElement("button");b.type="button";b.className="tool";
  b.dataset.tool=t.id;b.setAttribute("aria-label","شغلي أداة "+t.label);
  b.appendChild(icon(t.id));
  const s=document.createElement("span");s.textContent=t.label;b.appendChild(s);
  b.addEventListener("click",()=>{callTool(t.id,t.label);
   if(window.innerWidth<=920)toggleSidebar(false)});
  parent.appendChild(b)};
 GROUPS.forEach(([name,ids])=>{
  const present=ids.filter(id=>byId[id]);if(!present.length)return;
  const h=document.createElement("div");h.className="group-label";
  h.textContent=name;box.appendChild(h);
  present.forEach(id=>addBtn(box,byId[id]))});
 const rest=list.filter(t=>!seen.has(t.id));
 if(rest.length){const h=document.createElement("div");h.className="group-label";
  h.textContent="أدوات تانية";box.appendChild(h);
  rest.forEach(t=>addBtn(box,t))}}
$("selfcheck").addEventListener("click",async()=>{
 if(busy)return;
 add("افحصي كل الأدوات",true);setBusy(true,"EVE بتفحص كل الأدوات واحدة واحدة…");
 try{const r=await fetch("/api/selfcheck");const j=await r.json();add(j.reply)}
 catch(e){add("الفحص ما وصلش. اقفل وافتح EVE تاني.")}
 finally{setBusy(false)}});

/* ---- local model setup: real progress + real cancel ---- */
let setupTimer=null;
function showSetup(st){
 const el=$("modelsetup-status"),bar=$("setupbar"),fill=$("setupbar-fill"),
  cancel=$("modelsetup-cancel");
 el.textContent=st.stage_text+
  (st.percent!=null&&st.running?" ("+Math.round(st.percent)+"%)":"");
 bar.hidden=!st.running;cancel.hidden=!st.running;
 if(st.running&&st.percent!=null){
  fill.style.width=Math.max(0,Math.min(100,st.percent))+"%";
  bar.setAttribute("aria-valuenow",String(Math.round(st.percent)))}}
async function pollSetup(){
 try{const r=await fetch("/api/model-setup/status");const j=await r.json();
  showSetup(j.setup);
  if(["done","error","cancelled"].includes(j.setup.state)){
   clearInterval(setupTimer);setupTimer=null;add(j.setup.stage_text);
   loadStatus(false)}}
 catch(e){clearInterval(setupTimer);setupTimer=null}}
$("modelsetup-cancel").addEventListener("click",async()=>{
 try{const j=await postJSON("/api/model-setup/cancel",{});
  add(j.reply);showSetup(j.setup)}
 catch(e){add(CONN_ERR)}});
$("modelsetup").addEventListener("click",async()=>{
 try{const r=await fetch("/api/model-setup/status?detect=1");const j=await r.json();
  if(j.detect&&j.detect.ready){
   add("النموذج المحلي "+j.plan.model+" موجود وشغال أصلًا، ما نزلتش حاجة.");return}
  if(j.setup.running){add("الإعداد شغال أصلًا: "+j.setup.stage_text);
   showSetup(j.setup);
   if(!setupTimer)setupTimer=setInterval(pollSetup,2000);return}
  const ok=confirm(j.plan.frank_text+"\n\nالخطوات:\n- "+
   j.plan.steps.join("\n- ")+"\n\nأوافق وأبدأ التنزيل؟");
  if(!ok){add("تمام، ما نزلتش حاجة. دوس الزرار تاني وقت ما توافق.");return}
  const j2=await postJSON("/api/model-setup/start",{approved:true});
  add(j2.reply||"بدأت الإعداد…");
  if(j2.setup)showSetup(j2.setup);
  if(!setupTimer)setupTimer=setInterval(pollSetup,2000);pollSetup()}
 catch(e){add(CONN_ERR)}});

/* ---- sidebar toggle (small screens) ---- */
function toggleSidebar(force){
 const sb=$("sidebar"),open=force!==undefined?force:!sb.classList.contains("open");
 sb.classList.toggle("open",open);
 $("tools-toggle").setAttribute("aria-expanded",open?"true":"false")}
$("tools-toggle").addEventListener("click",()=>toggleSidebar());

/* ---- live status pills from /api/status (honest on failure) ---- */
function pill(id,state){$(id).className="pill"+(state?" "+state:"")}
async function loadStatus(greet){
 try{const r=await fetch("/api/status");const j=await r.json();
  $("version").textContent="نسخة "+j.version;pill("pill-version","ok");
  $("pill-tools-v").textContent=j.tools+" أداة";pill("pill-tools","ok");
  if(j.ollama&&j.ollama.available){
   $("pill-model-v").textContent="نموذج محلي: "+j.ollama.model;
   pill("pill-model","ok")}
  else{$("pill-model-v").textContent="أوفلاين بمخها المحلي";pill("pill-model","")}
  const hasVoice=(j.tool_list||[]).some(t=>t.id==="voice");
  $("pill-voice-v").textContent=hasVoice?"أداة السمع والكلام جاهزة":"مش متاحة";
  pill("pill-voice",hasVoice?"ok":"err");
  $("status").textContent="EVE نسخة "+j.version+" • "+j.tools+
   " أداة • الذاكرة على جهازك • ميزانية صفر"+
   (j.ollama&&j.ollama.available?" • نموذج محلي: "+j.ollama.model
    :" • شغالة أوفلاين بمخها المحلي");
  $("retry").hidden=true;
  renderTools(j.tool_list||[]);
  if(greet)add("أهلًا يا حسين، أنا EVE نسخة "+j.version+
   " وسامعاك. كل زرار في قائمة الأدوات بيشغل أداته الحقيقية، وزرار «افحصي كل الأدوات» بيجربهم كلهم قدامك. عايز تبدأ بإيه؟")}
 catch(e){
  ["pill-version","pill-tools","pill-model","pill-voice"]
   .forEach(id=>pill(id,"err"));
  $("pill-model-v").textContent="الاتصال مقطوع";
  $("status").textContent="مش قادرة أوصل لمخ EVE المحلي. اقفل البرنامج وافتحه تاني، أو جرب تاني.";
  $("retry").hidden=false}}
$("retry").addEventListener("click",()=>loadStatus(false));
loadStatus(true);
input.focus();
</script></body></html>"""


def make_handler(runtime: Runtime, setup_flow=None):
    # One setup state machine per UI; injectable for tests (mocked).
    model_setup = setup_flow if setup_flow is not None else ModelSetup()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # quiet
            pass

        def _send(self, body: bytes, content_type: str,
                  status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, payload: dict, status: int = 200) -> None:
            self._send(json.dumps(payload, ensure_ascii=False).encode(),
                       "application/json; charset=utf-8", status)

        def do_GET(self) -> None:
            if self.path.startswith("/api/model-setup/status"):
                payload = {"setup": model_setup.status(),
                           "plan": model_setup.plan(),
                           "version": __version__}
                if "detect=1" in self.path:
                    payload["detect"] = model_setup.detect()
                self._json(payload)
            elif self.path == "/api/status":
                self._json({
                    "version": __version__,
                    "tools": len(TOOLS),
                    "tool_names": list(TOOLS.values()),
                    "tool_list": [{"id": tool, "label": label}
                                  for tool, label in TOOLS.items()],
                    "ollama": ollama_status(timeout=0.3),
                    "runtime": runtime.status(),
                })
            elif self.path == "/api/selfcheck":
                from eve.orchestrator import render_self_check
                report = self_check(runtime=runtime)
                self._json({
                    "version": __version__,
                    "tools": report["tools"],
                    "healthy": report["healthy"],
                    "broken": report["broken"],
                    "reply": render_self_check(report),
                })
            else:
                page = PAGE.replace("__EVE_VERSION__", __version__)
                self._send(page.encode(), "text/html; charset=utf-8")

        def do_POST(self) -> None:
            # Localhost CSRF defense: only our own page may POST.
            origin = self.headers.get("Origin", "")
            host = self.headers.get("Host", "")
            if origin and not origin.startswith(
                    ("http://127.0.0.1", "http://localhost")):
                self._json({"reply": "طلب مرفوض."}, 403)
                return
            if host and not host.startswith(("127.0.0.1", "localhost")):
                self._json({"reply": "طلب مرفوض."}, 403)
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                self._json({"reply": "طلب مش مفهوم."}, 400)
                return
            if length < 0 or length > 65536:
                self._json({"reply": "الطلب كبير زيادة."}, 413)
                return
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, UnicodeDecodeError):
                self._json({"reply": "الطلب وصل مش مفهوم، جرب تاني."}, 400)
                return
            if self.path == "/api/model-setup/start":
                # Approval gate: no explicit approved:true, no download.
                if data.get("approved") is not True:
                    self._json({
                        "reply": "مستنية موافقتك الصريحة قبل ما أنزل "
                                 "أي حاجة.",
                        "setup": model_setup.run(approved=False),
                        "plan": model_setup.plan(),
                        "version": __version__}, 403)
                    return
                started = model_setup.start_in_thread(approved=True)
                self._json({
                    "reply": "بدأت إعداد النموذج المحلي بموافقتك. "
                             "هوريك التقدم خطوة بخطوة هنا.",
                    "setup": started, "version": __version__})
                return
            if self.path == "/api/model-setup/cancel":
                self._json({"reply": "طلبت إلغاء الإعداد.",
                            "setup": model_setup.cancel(),
                            "version": __version__})
                return
            if self.path == "/api/tool":
                tool = str(data.get("tool", ""))
                result = run_tool(tool, runtime=runtime,
                                  argument=str(data.get("argument", "")))
                reply = result["output"] if result["ok"] else (
                    f"أداة {result['label']} عطلانة بصراحة: {result['error']}")
                self._json({"reply": reply, "tool": tool,
                            "ok": result["ok"], "version": __version__})
                return
            reply = runtime.handle(str(data.get("text", "")))
            self._json({"reply": reply, "version": __version__})

    return Handler


def launch_webui(db_path: str = "data/eve.db", port: int = 8766,
                 open_browser: bool = True) -> ThreadingHTTPServer:
    if db_path != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    runtime = Runtime(db_path=db_path)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(runtime))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    if open_browser:
        webbrowser.open(f"http://127.0.0.1:{port}/")
    return server
