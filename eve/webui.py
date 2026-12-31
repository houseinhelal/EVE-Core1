"""EVE world-class desktop interface.

A rich local web UI (stdlib HTTP server, no dependencies) with the
living colony, chat, tools sidebar, and live status. Opens in the
owner's browser like modern desktop apps do; everything stays local.
"""

from __future__ import annotations

import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from eve.orchestrator import TOOLS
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
<div class="sub">مساعد حسين • صاحية دايمًا</div></div></div>
<h2>أدواتي</h2><div id="tools"></div>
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
fetch('/api/status').then(r=>r.json()).then(j=>{
 document.getElementById('status').textContent=j.tools+' أداة سليمة • الذاكرة محفوظة على جهازك • ميزانية صفر';
 const box=document.getElementById('tools');
 j.tool_names.forEach(n=>{const b=document.createElement('button');b.className='tool';b.textContent=n;
  const prompts={'محاكاة القرارات':'اختار بين الشغل ولا الدراسة','فهم المصري':'ساعدني',
'مهام وعادات ودفتر تعلم':'ايه مهامي','أمن سيبراني وفيزياء وهندسة':'افحص جهازي',
'مختبر اختبار مصرح لأجهزتك':'افحص جهازي','فلوس وقروض وادخار':'هدف ادخار 100000 أوفر 3000 في 36 شهر',
'تجارة إلكترونية ومنتجات':'اعملي خطة متجر','تسويق وحملات ومحتوى':'اعملي حملة تسويق',
'قنوات وعمولات وخدمات عن بعد':'عايز أعمل قناة عن المونتاج','بناء مشاريع بلغات متعددة':'ابني لي موقع اسمه متجري',
'هياكل برمجية ومراجعة كود':'ابني لي موقع اسمه متجري','فحص ملفات مشبوهة':'افحص الفيروسات',
'ملفات وأبحاث ومحاسبة':'هيكل بحث عن الذكاء الاصطناعي','صحة وقانون وتعليم':'وزني 70 وطولي 175',
'بيانات حية مجانية':'طقس القاهرة','تنفيذ محكوم بموافقتك':'ساعدني',
'صاحية دايمًا وتنبيهات':'تقرير أسبوعي','تطوير ذاتي مقترح':'افحصي نفسك',
'نسخ احتياطي للذاكرة':'اعملي نسخة احتياطية','سمع وكلام':'ابدئي مكالمة','واجهة الكمبيوتر':'ايه أدواتك؟'};
  b.onclick=()=>ask(prompts[n]||n);box.appendChild(b)});
 add('أهلًا يا حسين، أنا EVE وسامعاك. خلاياي بتدور حواليّا واللي بتشتغل بتنور. عايز تبدأ بإيه؟');
});
</script></body></html>"""


def make_handler(runtime: Runtime):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # quiet
            pass

        def _send(self, body: bytes, content_type: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/api/status":
                payload = {
                    "tools": len(TOOLS),
                    "tool_names": list(TOOLS.values()),
                }
                self._send(
                    json.dumps(payload, ensure_ascii=False).encode(),
                    "application/json; charset=utf-8",
                )
            else:
                self._send(PAGE.encode(), "text/html; charset=utf-8")

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(length) or b"{}")
            reply = runtime.handle(str(data.get("text", "")))
            self._send(
                json.dumps({"reply": reply}, ensure_ascii=False).encode(),
                "application/json; charset=utf-8",
            )

    return Handler


def launch_webui(db_path: str = "data/eve.db", port: int = 8766,
                 open_browser: bool = True) -> ThreadingHTTPServer:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    runtime = Runtime(db_path=db_path)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(runtime))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    if open_browser:
        webbrowser.open(f"http://127.0.0.1:{port}/")
    return server
