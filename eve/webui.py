"""EVE world-class desktop interface.

A rich local web UI (stdlib HTTP server, no dependencies) with the
living colony, chat, tools sidebar, and live status. Opens in the
owner's browser like modern desktop apps do; everything stays local.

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
*{box-sizing:border-box}body{margin:0;font-family:'Segoe UI',Tahoma,sans-serif;
background:radial-gradient(1200px 700px at 70% -10%,#1d4e6b,#081c2c 70%);color:#f4f1ea;height:100vh;display:flex}
aside{width:270px;background:#0b2438cc;border-left:1px solid #e0a45833;padding:20px;overflow:auto}
.logo{display:flex;align-items:center;gap:12px}.orb{width:52px;height:52px;border-radius:50%;
background:radial-gradient(circle,#ffd9a0,#e0a458);color:#0f2a3d;display:flex;align-items:center;
justify-content:center;font-weight:800;box-shadow:0 0 30px #e0a45888;animation:pulse 2.6s infinite}
@keyframes pulse{50%{box-shadow:0 0 55px #e0a458cc}}
h1{font-size:20px;margin:0}.sub{color:#9db4c4;font-size:12px}
h2{font-size:13px;color:#e0a458;margin:22px 0 8px}
.tool{display:block;width:100%;text-align:right;background:#173d57;color:#f4f1ea;border:1px solid #ffffff14;
border-radius:10px;padding:9px 12px;margin:6px 0;cursor:pointer;font-size:14px}
.tool:hover{border-color:#e0a458}
main{flex:1;display:flex;flex-direction:column;min-width:0}
#colony{position:relative;height:210px;flex:none}
.cell{position:absolute;background:#173d57;border:1px solid #e0a45855;border-radius:999px;
padding:6px 13px;font-size:13px;transition:all .4s;transform:translate(50%,-50%)}
.cell.on{background:#e0a458;color:#0f2a3d;font-weight:700;box-shadow:0 0 25px #e0a458aa}
#core{position:absolute;top:50%;right:50%;transform:translate(50%,-50%);width:96px;height:96px;border-radius:50%;
background:radial-gradient(circle,#ffd9a0,#e0a458);color:#0f2a3d;display:flex;align-items:center;
justify-content:center;font-weight:800;font-size:24px;box-shadow:0 0 60px #e0a45899}
#chat{flex:1;overflow:auto;padding:10px 26px;display:flex;flex-direction:column;gap:10px}
.msg{background:#173d57;border-radius:16px;padding:13px 16px;line-height:1.85;max-width:78%;white-space:pre-wrap}
.me{background:#e0a458;color:#0f2a3d;align-self:flex-start}
.bar{display:flex;gap:10px;padding:16px 26px}
.bar input{flex:1;border:0;border-radius:999px;padding:15px 20px;font-size:16px}
.bar button{background:#e0a458;border:0;border-radius:999px;padding:15px 26px;font-weight:800;color:#0f2a3d;cursor:pointer;font-size:15px}
.status{color:#9db4c4;font-size:12px;padding:0 26px 12px}
@media(max-width:800px){aside{display:none}}
</style></head><body>
<aside><div class="logo"><div class="orb">EVE</div><div><h1>EVE</h1>
<div class="sub">مساعد حسين • صاحية دايمًا<br><span id="version">نسخة __EVE_VERSION__</span></div></div></div>
<h2>أدواتي — كل زرار بيشغل أداته بجد</h2><button class="tool" id="selfcheck" style="border-color:#e0a458;font-weight:700">✅ افحصي كل الأدوات</button>
<button class="tool" id="modelsetup" style="border-color:#e0a458">🧠 ثبتي النموذج المحلي (حوالي ٣ جيجا)</button>
<div class="sub" id="modelsetup-status" style="line-height:1.7"></div><div id="tools"></div>
<h2>مبادئي</h2><div class="sub" style="line-height:2">محاكاة قبل الكلام<br>
موافقتك قبل الفلوس والنشر<br>ذاكرتك على جهازك بس<br>صراحة من غير مجاملة</div></aside>
<main><div id="colony"><div id="core">EVE</div></div>
<div id="chat"></div>
<div class="bar"><input id="in" placeholder="كلم EVE بالمصري… مثال: فكرني اشتري كشكول بكرة">
<button onclick="send()">نفذي</button></div>
<div class="status" id="status">بتصل بـEVE…</div></main>
<script>
const cells=['محاكاة','ذاكرة','بنّاء','حماية','دخل ديجيتال','تجارة','مكتب','تطوير ذاتي'];
const colony=document.getElementById('colony');let angle=0;const els=[];
cells.forEach((c,i)=>{const d=document.createElement('div');d.className='cell';d.textContent=c;colony.appendChild(d);els.push(d)});
function orbit(){angle+=0.004;const w=colony.clientWidth,h=colony.clientHeight;
els.forEach((d,i)=>{const a=angle+i*2*Math.PI/cells.length;
d.style.right=(w/2+Math.cos(a)*Math.min(w*0.36,330))+'px';
d.style.top=(h/2+Math.sin(a)*78)+'px'});requestAnimationFrame(orbit)}orbit();
const chat=document.getElementById('chat');
function add(t,me){const d=document.createElement('div');d.className='msg'+(me?' me':'');d.textContent=t;chat.appendChild(d);chat.scrollTop=chat.scrollHeight}
async function ask(t){add(t,true);
 els.forEach(d=>d.classList.toggle('on',t.includes(d.textContent.split(' ')[0])));
 try{const r=await fetch('/api/chat',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:t})});
 const j=await r.json();add(j.reply)}catch(e){add('حصلت مشكلة في الاتصال المحلي. اقفل وافتح EVE تاني.')}}
function send(){const i=document.getElementById('in');if(i.value.trim()){ask(i.value.trim());i.value=''}}
document.getElementById('in').addEventListener('keydown',e=>{if(e.key==='Enter')send()});
async function callTool(id,label){add('شغلي: '+label,true);
 try{const r=await fetch('/api/tool',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({tool:id})});
 const j=await r.json();add(j.reply)}catch(e){add('حصلت مشكلة في الاتصال المحلي. اقفل وافتح EVE تاني.')}}
document.getElementById('selfcheck').onclick=async()=>{add('افحصي كل الأدوات',true);
 try{const r=await fetch('/api/selfcheck');const j=await r.json();add(j.reply)}catch(e){add('الفحص ما وصلش. اقفل وافتح EVE تاني.')}};

let setupTimer=null;
async function pollSetup(){
 try{const r=await fetch('/api/model-setup/status');const j=await r.json();
  const st=j.setup;const el=document.getElementById('modelsetup-status');
  el.textContent=st.stage_text+(st.percent!=null&&st.running?' ('+Math.round(st.percent)+'%)':'');
  if(st.state==='done'||st.state==='error'||st.state==='cancelled'){
   clearInterval(setupTimer);setupTimer=null;add(st.stage_text);}}
 catch(e){clearInterval(setupTimer);setupTimer=null}}
document.getElementById('modelsetup').onclick=async()=>{
 try{const r=await fetch('/api/model-setup/status?detect=1');const j=await r.json();
  if(j.detect&&j.detect.ready){add('النموذج المحلي '+j.plan.model+' موجود وشغال أصلًا، ما نزلتش حاجة.');return}
  if(j.setup.running){add('الإعداد شغال أصلًا: '+j.setup.stage_text);return}
  const ok=confirm(j.plan.frank_text+'\n\nالخطوات:\n- '+j.plan.steps.join('\n- ')+'\n\nأوافق وأبدأ التنزيل؟');
  if(!ok){add('تمام، ما نزلتش حاجة. دوس الزرار تاني وقت ما توافق.');return}
  const r2=await fetch('/api/model-setup/start',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({approved:true})});
  const j2=await r2.json();add(j2.reply||'بدأت الإعداد…');
  if(!setupTimer)setupTimer=setInterval(pollSetup,2000);pollSetup();
 }catch(e){add('حصلت مشكلة في الاتصال المحلي. اقفل وافتح EVE تاني.')}};
fetch('/api/status').then(r=>r.json()).then(j=>{
 document.getElementById('version').textContent='نسخة '+j.version;
 document.getElementById('status').textContent='EVE نسخة '+j.version+' • '+j.tools+' أداة • الذاكرة على جهازك • ميزانية صفر'+(j.ollama.available?' • نموذج محلي: '+j.ollama.model:' • شغالة أوفلاين بمخها المحلي');
 const box=document.getElementById('tools');
 j.tool_list.forEach(t=>{const b=document.createElement('button');b.className='tool';b.textContent=t.label;b.dataset.tool=t.id;
  b.onclick=()=>callTool(t.id,t.label);box.appendChild(b)});
 add('أهلًا يا حسين، أنا EVE نسخة '+j.version+' وسامعاك. كل زرار على الشمال بيشغل أداته الحقيقية، وزرار «افحصي كل الأدوات» بيجربهم كلهم قدامك. عايز تبدأ بإيه؟');
});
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
